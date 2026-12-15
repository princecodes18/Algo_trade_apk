"""Reference ICT strategy: HTF key-level tap -> LTF entry model -> managed position.

State machine (docs/ICT_Algorithm_Concepts.md pseudocode, fixed per the audit):

    SCANNING_HTF --tap of a fresh HTF key level--> AWAITING_LTF_CONFIRMATION
    AWAITING_LTF_CONFIRMATION --entry model + RRR >= min_rrr--> POSITION_ACTIVE
    AWAITING_LTF_CONFIRMATION --expiry / HTF close through level / target hit--> SCANNING_HTF
    POSITION_ACTIVE --hard stop / target / close below protected low--> SCANNING_HTF

Short trades run the identical long logic on the mirrored series (ict_primitives.mirror),
and prices are mapped back in the report.

Usage:
    python example_strategy.py           # synthetic demo (15min key levels, 1min entries)
    python example_strategy.py data.csv --htf 1D --ltf 1h --side long --session nse

The CSV needs a datetime first column and open, high, low, close[, volume] columns.

Not financial advice. Results from this loop are not evidence of an edge: test
out of sample with realistic fees and slippage before trading anything.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ict_primitives import (  # noqa: E402
    DEFAULT_PARAMS,
    NSE,
    TIMEFRAME_MATRIX,
    ICTParams,
    Session,
    Side,
    Signal,
    compute_rrr,
    detect_cisd,
    detect_ifvg,
    detect_mss_fvg_entry,
    find_fractal_highs,
    find_fractal_lows,
    find_fvgs,
    htf_bin_of,
    identify_failed_swing_target,
    mirror,
    position_size,
    resample_htf,
    resample_htf_to_ltf,
    track_fvg_mitigation,
)

DISCLAIMER = (
    "Educational reference only, not financial advice. Validate out of sample with "
    "realistic fees and slippage."
)


class State(StrEnum):
    SCANNING_HTF = "SCANNING_HTF"
    AWAITING_LTF_CONFIRMATION = "AWAITING_LTF_CONFIRMATION"
    POSITION_ACTIVE = "POSITION_ACTIVE"


@dataclass(frozen=True)
class BacktestConfig:
    htf_rule: str = "1D"
    side: Side = "long"
    session: Session | None = NSE
    equity: float = 1_000_000.0
    fee_per_trade: float = 0.0  # currency per round trip (EXTENSION)
    slippage: float = 0.0  # price units per side (EXTENSION)
    models: tuple[str, ...] = ("iFVG", "CISD", "MSS_FVG")  # priority order
    mss_entry_mode: Literal["close", "limit"] = "close"


@dataclass
class POI:
    kind: Literal["erl", "fvg"]
    level: float  # price that counts as a tap (ERL price / FVG top), long orientation
    floor: float  # an HTF close below this invalidates (ERL price / FVG bottom)
    htf_idx: int
    known_at: int  # LTF position at which the level is knowable
    tap_pos: int  # first LTF position after known_at with low <= level (-1 = never)


@dataclass
class Setup:
    poi: POI
    tap_pos: int
    tap_bin: int
    target: float
    target_htf_idx: int
    eligible_from: int
    extreme: float
    fired: set[str] = field(default_factory=set)


@dataclass
class Position:
    model: str
    entry_pos: int
    entry: float
    initial_stop: float
    hard_stop: float
    trail: float
    target: float
    qty: int


class ICTStrategy:
    """Bar-by-bar ICT strategy. Works in long orientation; shorts use the mirror."""

    def __init__(
        self,
        ltf: pd.DataFrame,
        config: BacktestConfig = BacktestConfig(),  # noqa: B008 - frozen dataclass
        params: ICTParams = DEFAULT_PARAMS,
    ) -> None:
        self.cfg = config
        self.p = params
        self.sign = 1.0 if config.side == "long" else -1.0
        self.df = ltf if config.side == "long" else mirror(ltf)
        d = self.df
        self.o, self.h, self.l, self.c = (
            d[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close")
        )
        self.n = len(d)

        full_htf = resample_htf(d, config.htf_rule, config.session)
        # Structure (levels, closes) only from CLOSED HTF bars: a frame that ends
        # mid-bar (live use) must not treat the forming bar as final.
        self.htf = full_htf[full_htf["complete"]]
        self.htf_done = resample_htf_to_ltf(full_htf, self.n)
        self.htf_bin = htf_bin_of(full_htf, self.n)
        last_pos = self.htf["last_pos"].to_numpy()
        self.htf_close_at = {int(lp): k for k, lp in enumerate(last_pos)}
        self.htf_highs = find_fractal_highs(self.htf, params.fractal_n)
        self.pois = self._build_pois(last_pos)

        fvgs = find_fvgs(d, params.min_fvg_size, config.session, params.drop_cross_session_fvgs)
        self.ltf_fvgs = track_fvg_mitigation(d, fvgs, params.mitigation_mode)
        lows = find_fractal_lows(d, params.fractal_n)
        self.lows_known_at: dict[int, list[tuple[int, float]]] = {}
        for row in lows.itertuples(index=False):
            self.lows_known_at.setdefault(int(row.known_at), []).append((int(row.idx), row.price))

        self.state = State.SCANNING_HTF
        self.setup: Setup | None = None
        self.pos: Position | None = None
        self.trades: list[dict] = []
        self.log: dict[str, int] = {}

    # ------------------------------------------------------------ key levels
    def _build_pois(self, last_pos: np.ndarray) -> list[POI]:
        """HTF ERL lows + bullish HTF FVGs (long orientation), with their first tap."""
        pois: list[POI] = []
        for row in find_fractal_lows(self.htf, self.p.fractal_n).itertuples(index=False):
            pois.append(
                POI("erl", row.price, row.price, int(row.idx), int(last_pos[int(row.known_at)]), -1)
            )
        for row in find_fvgs(self.htf, self.p.min_fvg_size).itertuples(index=False):
            if row.side == "bull":
                pois.append(
                    POI(
                        "fvg",
                        row.top,
                        row.bottom,
                        int(row.idx),
                        int(last_pos[int(row.known_at)]),
                        -1,
                    )
                )
        for poi in pois:
            hits = np.flatnonzero(self.l[poi.known_at + 1 :] <= poi.level)
            poi.tap_pos = poi.known_at + 1 + int(hits[0]) if hits.size else -1
        return pois

    # ------------------------------------------------------------------ loop
    def run(self) -> dict:
        for t in range(self.n):
            self.step(t)
        if self.pos is not None:
            self._exit(self.n - 1, self.c[-1], "end of data")
        return self.report()

    def step(self, t: int) -> None:
        if self.state == State.POSITION_ACTIVE:
            self._manage(t)
            return
        if self.state == State.SCANNING_HTF:
            self._scan(t)
        if self.state == State.AWAITING_LTF_CONFIRMATION:
            self._await(t)

    def _count(self, key: str) -> None:
        self.log[key] = self.log.get(key, 0) + 1

    # --------------------------------------------------------------- states
    def _scan(self, t: int) -> None:
        done = int(self.htf_done[t])
        tapped = [
            p
            for p in self.pois
            if p.tap_pos == t and done - p.htf_idx <= self.p.poi_lookback_htf_bars
        ]
        if not tapped:
            return
        poi = max(tapped, key=lambda p: p.level)  # nearest level from above
        self._count("key level taps")
        tap_bin = int(self.htf_bin[t])
        tgt = identify_failed_swing_target(self.htf_highs, before_idx=tap_bin, as_of=done)
        if tgt is None or tgt["price"] <= self.c[t]:
            self._count("dropped: no failed swing target above price")
            return
        self.setup = Setup(
            poi=poi,
            tap_pos=t,
            tap_bin=tap_bin,
            target=float(tgt["price"]),
            target_htf_idx=int(tgt["idx"]),
            eligible_from=int(self.htf["first_pos"].iloc[int(tgt["idx"])]),
            extreme=float(self.l[t]),
        )
        self.state = State.AWAITING_LTF_CONFIRMATION

    def _await(self, t: int) -> None:
        s = self.setup
        s.extreme = min(s.extreme, float(self.l[t]))
        k = self.htf_close_at.get(t)
        if k is not None and self.htf["close"].iloc[k] < s.poi.floor:
            return self._drop("invalidated: HTF close through key level")
        if self.h[t] >= s.target:
            return self._drop("invalidated: target reached before entry")

        for model in self.cfg.models:
            if model in s.fired:
                continue
            sig = self._signal(model, t)
            if sig is None:
                continue
            s.fired.add(model)
            stop = s.extreme - self.p.stop_buffer
            entry = sig.price + self.cfg.slippage
            rrr = compute_rrr(entry, stop, s.target, "long")
            if rrr < self.p.min_rrr:
                self._count(f"rejected: {model} RRR below {self.p.min_rrr}")
                continue
            qty = position_size(self.cfg.equity, self.p.risk_pct, entry, stop, self.p.lot_size)
            if qty <= 0:
                self._count("rejected: position size 0")
                continue
            self.pos = Position(sig.model, t, entry, stop, stop, stop, s.target, qty)
            self._count(f"entries: {sig.model}")
            self.state = State.POSITION_ACTIVE
            return None

        if self.htf_done[t] >= s.tap_bin + self.p.setup_ttl_htf_bars - 1 and t in self.htf_close_at:
            return self._drop("expired")
        return None

    def _signal(self, model: str, t: int) -> Signal | None:
        s = self.setup
        if model == "iFVG":
            return detect_ifvg(
                self.df, t, "long", s.tap_pos, s.eligible_from, self.ltf_fvgs, self.p
            )
        if model == "CISD":
            return detect_cisd(self.df, t, "long", s.tap_pos, s.eligible_from, self.p)
        if model == "MSS_FVG":
            sweep = (s.tap_pos, s.poi.level) if s.poi.kind == "erl" else None
            return detect_mss_fvg_entry(
                self.df, t, "long", s.tap_pos, self.p, self.cfg.mss_entry_mode, sweep=sweep
            )
        raise ValueError(f"unknown model {model}")

    def _drop(self, reason: str) -> None:
        self._count(reason)
        self.setup = None
        self.state = State.SCANNING_HTF

    def _manage(self, t: int) -> None:
        pos = self.pos
        if t <= pos.entry_pos:
            return
        slip = self.cfg.slippage
        if self.l[t] <= pos.hard_stop:  # stop first when stop and target share a bar
            return self._exit(t, min(self.o[t], pos.hard_stop) - slip, "hard stop")
        if self.h[t] >= pos.target:
            return self._exit(t, max(self.o[t], pos.target) - slip, "target")
        if self.c[t] < pos.trail:  # close-based: a wick below a protected low is manipulation
            return self._exit(t, self.c[t] - slip, "close below protected low")
        for idx, price in self.lows_known_at.get(t, []):
            level = price - self.p.trail_buffer
            if idx > pos.entry_pos and level > pos.trail:
                pos.trail = level
        return None

    def _exit(self, t: int, price: float, reason: str) -> None:
        pos = self.pos
        if self.cfg.side == "short":  # the engine runs mirrored; report in short terms
            reason = reason.replace("close below protected low", "close above protected high")
        risk = pos.entry - pos.initial_stop
        r = (price - pos.entry) / risk if risk > 0 else 0.0
        sg = self.sign
        self.trades.append(
            {
                "side": self.cfg.side,
                "model": pos.model,
                "entry_time": self.df.index[pos.entry_pos],
                "exit_time": self.df.index[t],
                "entry": sg * pos.entry,
                "stop": sg * pos.initial_stop,
                "target": sg * pos.target,
                "exit": sg * price,
                "exit_reason": reason,
                "qty": pos.qty,
                "r": round(r, 3),
                "pnl": (price - pos.entry) * pos.qty - self.cfg.fee_per_trade,
            }
        )
        self.pos = None
        self.setup = None
        self.state = State.SCANNING_HTF

    # --------------------------------------------------------------- report
    def report(self) -> dict:
        tr = pd.DataFrame(self.trades)
        stats = summarize(tr)
        return {"stats": stats, "trades": tr, "log": dict(sorted(self.log.items()))}


def summarize(trades: pd.DataFrame) -> dict:
    if trades.empty:
        return {
            "trades": 0,
            "win_rate": None,
            "avg_r": None,
            "total_r": 0.0,
            "max_drawdown_r": 0.0,
            "net_pnl": 0.0,
        }
    r = trades["r"].to_numpy()
    eq = np.cumsum(r)
    dd = np.max(np.maximum.accumulate(np.r_[0.0, eq])[1:] - eq) if len(eq) else 0.0
    return {
        "trades": len(r),
        "win_rate": round(float(np.mean(r > 0)) * 100, 1),
        "avg_r": round(float(np.mean(r)), 3),
        "total_r": round(float(eq[-1]), 3),
        "max_drawdown_r": round(float(max(dd, 0.0)), 3),
        "net_pnl": round(float(trades["pnl"].sum()), 2),
    }


def backtest(
    ltf: pd.DataFrame,
    config: BacktestConfig = BacktestConfig(),  # noqa: B008 - frozen dataclass
    params: ICTParams = DEFAULT_PARAMS,
) -> dict:
    """Run one side of the strategy over an LTF frame. See module docstring."""
    return ICTStrategy(ltf, config, params).run()


# =================================================================== CLI / demo
def synthetic_ltf(days: int = 30, seed: int = 7) -> pd.DataFrame:
    """Random-walk 1-minute NSE-hours data with volatility bursts (demo only)."""
    rng = np.random.default_rng(seed)
    frames = []
    day = pd.Timestamp("2026-01-05")
    price = 25_000.0
    while len(frames) < days:
        if day.day_of_week < 5:
            idx = pd.date_range(day + pd.Timedelta("9h15min"), periods=375, freq="1min")
            vol = np.where(rng.random(375) < 0.05, 12.0, 3.0)
            steps = rng.normal(0, vol)
            close = price + np.cumsum(steps)
            open_ = np.r_[price, close[:-1]]
            wick = np.abs(rng.normal(0, 2.0, (2, 375)))
            frames.append(
                pd.DataFrame(
                    {
                        "open": open_,
                        "high": np.maximum(open_, close) + wick[0],
                        "low": np.minimum(open_, close) - wick[1],
                        "close": close,
                        "volume": 0.0,
                    },
                    index=idx,
                )
            )
            price = close[-1] + rng.normal(0, 20)
        day += pd.Timedelta("1D")
    return pd.concat(frames)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("csv", nargs="?", help="LTF OHLCV CSV (omit for the synthetic demo)")
    ap.add_argument("--htf", default=None, help="key-level timeframe, e.g. 1D, 4h, 15min")
    ap.add_argument("--ltf", default=None, help="resample the CSV to this LTF first (e.g. 1h)")
    ap.add_argument("--side", choices=["long", "short", "both"], default="both")
    ap.add_argument("--session", choices=["nse", "none"], default="nse")
    ap.add_argument("--slippage", type=float, default=0.0)
    ap.add_argument("--fee", type=float, default=0.0)
    args = ap.parse_args(argv)

    session = NSE if args.session == "nse" else None
    if args.csv:
        df = pd.read_csv(args.csv, index_col=0, parse_dates=True).sort_index()
        df.columns = [c.lower() for c in df.columns]
        if args.ltf:
            df = resample_htf(df, args.ltf, session)[["open", "high", "low", "close", "volume"]]
        htf = args.htf or "1D"
    else:
        print("No CSV given: running the synthetic demo (15min key levels, 1min entries).")
        df, htf = synthetic_ltf(), "15min"
    if args.ltf and args.htf and TIMEFRAME_MATRIX.get(args.htf) != args.ltf:
        print(f"Note: the doc's matrix pairs {args.htf} with {TIMEFRAME_MATRIX.get(args.htf)}.")

    sides = ["long", "short"] if args.side == "both" else [args.side]
    for side in sides:
        cfg = BacktestConfig(
            htf_rule=htf, side=side, session=session, slippage=args.slippage, fee_per_trade=args.fee
        )
        res = backtest(df, cfg)
        print(f"\n[{side}] {res['stats']}")
        for k, v in res["log"].items():
            print(f"    {k}: {v}")
        if not res["trades"].empty:
            cols = ["model", "entry_time", "entry", "stop", "target", "exit", "exit_reason", "r"]
            print(res["trades"][cols].to_string(index=False))
    print(f"\n{DISCLAIMER}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
