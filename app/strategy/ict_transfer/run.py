"""Replay collected days and write one rule trace per day to ``data/ict_transfer/``.

    python -m app.strategy.ict_transfer.run --underlying NIFTY --equity 1500000

Simulation only. Version A is not validated: read the counts, not the profit.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

from app.config import Config
from app.dhan.contracts import UNDERLYINGS, Contract, near_month
from app.ict_skill import ict
from app.market.calendar import TradingCalendar, session_rules
from app.market.events import FILE as EVENTS_FILE
from app.strategy.ict_transfer.collect import read_rows
from app.strategy.ict_transfer.config import STRATEGY, VERSION, Params
from app.strategy.ict_transfer.levels import OR_END, basis, build_levels, gift_log, sigma
from app.strategy.ict_transfer.setup import EXEC_MIN, ORIGIN_MIN, find_setup, session_bars
from app.strategy.ict_transfer.trade import build_order, order_gate, simulate


@dataclass(frozen=True)
class DayInput:
    d: date
    fut: pd.DataFrame  # today's one-minute bars of the traded contract
    spot: pd.DataFrame
    fut_prev: pd.DataFrame  # the same contract, previous session
    spot_prev: pd.DataFrame
    pdh: float  # official previous-day spot high and low
    pdl: float
    vix_prev: float | None
    lot: int
    tick: float
    expiry: date
    mpc_day: bool = False
    gift_move: float | None = None


def _missing_minutes(minutes: pd.DataFrame, d: date, until: datetime, allowed: int) -> bool:
    """A hole longer than ``allowed`` minutes between 09:15 and ``until`` (parent G2)."""
    want = pd.date_range(datetime.combine(d, time(9, 15)), until - timedelta(minutes=1), freq="min")
    run = 0
    for present in want.isin(minutes.index):
        run = 0 if present else run + 1
        if run > allowed:
            return True
    return False


def replay_day(day: DayInput, p: Params) -> dict:
    """Run one session. Returns the explainability record (parent spec §8)."""
    rec: dict = {
        "strategy": STRATEGY,
        "version": VERSION,
        "date": day.d.isoformat(),
        "expiry": day.expiry.isoformat(),
        "status": "NO_SETUP",
        "sides": {},
    }
    special = rec["special"] = session_rules(day.d)["special"]  # N-R19: budget days are tagged
    if special == "muhurat":
        return {**rec, "status": "SPECIAL_SESSION"}
    sig = sigma(day.vix_prev)
    if sig is None:
        return {**rec, "status": "NO_VIX"}  # NT-08: fail closed
    after_cas1 = (
        session_rules(day.spot_prev.index[-1].date())["name"] == "CAS1"
        if len(day.spot_prev)
        else False
    )
    base = basis(day.fut_prev, day.spot_prev, p.cas1_basis_time if after_cas1 else p.basis_time)
    if base is None:
        return {**rec, "status": "NO_BASIS"}
    if _missing_minutes(day.spot, day.d, datetime.combine(day.d, OR_END), p.max_gap_minutes):
        return {**rec, "status": "DATA_GAP"}  # a crossed level could be hiding in the hole
    fut = day.fut[day.fut.index.date == day.d]
    bsl, ssl, crossed = build_levels(day.pdh, day.pdl, base, day.spot, fut, day.tick)
    if not bsl and not ssl:
        return {**rec, "status": "NO_LEVELS"}
    prev_close = float(day.spot_prev["close"].iloc[-1])
    early = fut[fut.index.time < OR_END]
    on_future = {
        "PDH": early["high"].max() > day.pdh + base,
        "PDL": early["low"].min() < day.pdl + base,
    }
    rec |= {
        "basis": round(base, 2),
        "levels": {**bsl, **ssl},
        "crossed_before_0930": crossed,  # judged on spot, as the spec says
        "spot_future_disagree": [n for n, hit in on_future.items() if hit != (n in crossed)],
        "gift": gift_log(day.gift_move, prev_close, day.pdh, day.pdl),
    }

    orders = []
    for side in ("short", "long"):
        flip = side == "long"
        frame = ict.mirror(fut) if flip else fut
        own, other = (ssl, bsl) if flip else (bsl, ssl)
        if flip:
            own, other = ({k: -v for k, v in d.items()} for d in (own, other))
        cand, log = find_setup(
            session_bars(frame, day.d, EXEC_MIN),
            session_bars(frame, day.d, ORIGIN_MIN),
            own,
            day.tick,
            p,
        )
        info: dict = {"rejects": log}
        rec["sides"][side] = info
        if cand is None:
            continue
        sign = -1 if flip else 1
        info |= {
            "swept": cand.swept,
            "sweep_time": cand.sweep_time.isoformat(),
            "extreme": sign * cand.extreme,
            "mss_level": sign * cand.mss_level,
            "mss_time": cand.mss_time.isoformat(),
            "gap": sorted(sign * v for v in cand.gap),
            "eq": round(sign * cand.eq, 2),
            "signal_time": cand.signal_time.isoformat(),
        }
        why = order_gate(cand.signal_time, day.expiry, day.mpc_day, p)
        if not why and _missing_minutes(fut, day.d, cand.signal_time, p.max_gap_minutes):
            why = "DATA_GAP"
        if not why:
            seen = frame[frame.index < cand.signal_time]
            order, why = build_order(
                cand,
                other,
                session_bars(seen, day.d, EXEC_MIN),
                session_bars(seen, day.d, ORIGIN_MIN),
                sig,
                day.tick,
                day.lot,
                p,
            )
        if why:
            log.append(why)
            continue
        info["order"] = {
            "entry": sign * order.entry,
            "stop": sign * order.stop,
            "tp1": None if order.tp1 is None else sign * order.tp1,
            "tp2": sign * order.tp2,
            "cost_pts": round(order.cost, 2),
        }
        res = simulate(order, frame, day.tick, day.expiry, day.mpc_day, p)
        orders.append((order, res, info, sign))

    # R18: one trade a day; the first fill wins and anything still pending is cancelled
    filled = sorted((o for o in orders if o[1].fill_time), key=lambda o: (o[1].fill_time, o[1].r))
    for order, res, info, sign in orders:
        out = asdict(res)
        if filled and res is not filled[0][1]:
            first = filled[0][1].fill_time
            if res.fill_time or order.time >= first or res.end_time is None or res.end_time > first:
                out = {"status": "CANCELLED:MAX_TRADES", "r": None}
        out["exits"] = [(t.isoformat(), n, sign * v) for t, n, v in out.get("exits", [])]
        for key in ("fill_time", "end_time"):
            out[key] = out[key].isoformat() if out.get(key) else None
        info["result"] = out
        rec["status"] = "SIGNAL"
    if filled:
        rec["status"], rec["r"] = "TRADE", filled[0][1].r
    return rec


# ------------------------------------------------------------------ collected data
def _frame(path: Path) -> pd.DataFrame:
    rows = read_rows(path)
    cols = ["open", "high", "low", "close", "oi"]
    width = len(rows[0]) - 1 if rows else 4
    return pd.DataFrame(
        [[float(v) for v in r[1:]] for r in rows],
        index=pd.DatetimeIndex([r[0] for r in rows]),
        columns=cols[:width],
    )


def _on(df: pd.DataFrame, d: date) -> pd.DataFrame:
    return df[df.index.date == d]


def mpc_days() -> tuple[set[str], str]:
    data = json.loads(EVENTS_FILE.read_text("utf-8"))
    days = {e["date"] for e in data["events"] if e["title"].startswith("RBI MPC")}
    return days, data.get("mpc_covered_from", "9999")


def replay(folder: Path, underlying: str, p: Params, calendar: TradingCalendar) -> list[dict]:
    """Every day with futures bars in the collected store; days with holes say why."""
    known = json.loads((folder / "contracts.json").read_text("utf-8"))
    contracts = [
        Contract(**{**v, "expiry": date.fromisoformat(v["expiry"])})
        for v in known.values()
        if v["underlying"] == underlying
    ]
    bars = {c.expiry: _frame(folder / "bars" / f"{c.key}.csv") for c in contracts}
    spot = _frame(folder / "bars" / f"{underlying}_SPOT.csv")
    daily = _frame(folder / "daily" / f"{underlying}.csv")
    vix = _frame(folder / "daily" / "INDIAVIX.csv")
    policy, covered = mpc_days()
    sessions = [ts.date() for ts in daily.index]
    days = sorted({d for df in bars.values() for d in df.index.date})
    out = []
    for d in days:
        prev = max((s for s in sessions if s < d), default=None)
        # a spot session between them means the daily file is stale
        if prev is None or any(prev < s < d for s in set(spot.index.date)):
            out.append({"date": d.isoformat(), "status": "NO_PREVIOUS_DAY"})
            continue
        oi = {
            e: float(_on(df, prev)["oi"].iloc[-1])
            for e, df in bars.items()
            if "oi" in df and not _on(df, prev).empty
        }
        # an expired contract stays in the store, so only those listed on d compete
        c = near_month(contracts, d, oi, calendar.is_trading_day)
        if c is None or _on(bars[c.expiry], d).empty:
            out.append({"date": d.isoformat(), "status": "NO_CONTRACT_DATA"})
            continue
        close_vix = _on(vix, prev)
        row = _on(daily, prev).iloc[-1]
        day = DayInput(
            d,
            _on(bars[c.expiry], d),
            _on(spot, d),
            _on(bars[c.expiry], prev),
            _on(spot, prev),
            float(row["high"]),
            float(row["low"]),
            None if close_vix.empty else float(close_vix["close"].iloc[-1]),
            c.lot,
            c.tick,
            c.expiry,
            d.isoformat() in policy,
        )
        rec = replay_day(day, p)
        if d.isoformat() < covered:
            rec["note"] = "RBI policy dates not recorded for this period"
        out.append(rec)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--underlying", choices=UNDERLYINGS, default="NIFTY")
    ap.add_argument("--equity", type=float, required=True, help="account size in rupees (N-R20)")
    args = ap.parse_args(argv)
    folder = Config.DATA_DIR / "ict_transfer"
    if not (folder / "contracts.json").exists():
        print("Nothing collected yet: run python -m app.strategy.ict_transfer.collect")
        return 1
    calendar = TradingCalendar(Config.DATA_DIR, enabled=False)
    recs = replay(folder, args.underlying, Params(equity=args.equity), calendar)
    out = folder / f"signals_{args.underlying}.jsonl"
    out.write_text("".join(json.dumps(r) + "\n" for r in recs), "utf-8")
    trades = [r["r"] for r in recs if r["status"] == "TRADE"]
    rejects = Counter(x for r in recs for s in r.get("sides", {}).values() for x in s["rejects"])
    print(f"{len(recs)} days {dict(Counter(r['status'] for r in recs))}")
    print(f"rejections {dict(rejects)}")
    print(f"{len(trades)} trades, {sum(trades):+.2f} R after estimated costs. Not validated.")
    print(f"Trace: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
