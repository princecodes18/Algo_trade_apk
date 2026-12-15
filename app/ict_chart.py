"""ICT chart: Dhan candles plus every concept from the trading-intelligence skill (preferred)
and the ict-smc-algo skill. Detection rules live in ``app.ict_engine`` (see its docstring for the
rule table and which skill each rule comes from); the Market Maker Buy/Sell models come from the
ict-smc-algo state machine with its sweep / displacement rules aligned to trading-intelligence.

Times are sent as epoch seconds of the IST wall clock (naive IST treated as UTC) so the
chart's axis reads in IST. Overlays are computed on CLOSED bars only; a forming bar is
drawn but never used for a signal. No zone outlives the end of the session after the one it
formed in.
"""

from __future__ import annotations

import calendar
import threading
import time as _time
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from app.dhan.auth import IST
from app.dhan.client import DhanAPIError, DhanClient
from app.dhan.feed import merge_minutes
from app.ict_engine import build as build_engine
from app.ict_engine import skill_params
from app.ict_skill import BacktestConfig, ICTStrategy, ict
from app.strategy.bars import Bar
from app.strategy.data import MarketData, clean_session_bars, parse_candles

INSTRUMENTS: dict[str, tuple[str, str, str]] = {
    "NIFTY": ("13", "IDX_I", "INDEX"),
    "BANKNIFTY": ("25", "IDX_I", "INDEX"),
    "FINNIFTY": ("27", "IDX_I", "INDEX"),
    "MIDCPNIFTY": ("442", "IDX_I", "INDEX"),
    "SENSEX": ("51", "IDX_I", "INDEX"),
}

# chart timeframe -> (resample rule, HTF per the skill's matrix, default sessions, max sessions)
TIMEFRAMES: dict[str, tuple[str, str, int, int]] = {
    "1m": ("1min", "15min", 2, 5),
    "3m": ("3min", "1h", 4, 12),  # not in the skill's matrix: paired like 5m
    "5m": ("5min", "1h", 6, 20),
    "15m": ("15min", "4h", 15, 60),
    "1h": ("1h", "1D", 60, 180),
    "4h": ("4h", "1W", 180, 260),
    "1D": ("1D", "1W", 120, 250),
    # shortcut: the skill's resampler has no monthly bins, so a weekly chart takes its key
    # levels from weekly bars too; add "1M" to resample_htf if monthly levels are wanted
    "1W": ("1W", "1W", 250, 500),
}

SESSION_LAYERS = ("levels", "org", "cpr")  # drawn once per session

LAYER_GROUPS: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "Sessions & levels",
        [
            ("sessions", "Session breaks"),
            ("killzones", "Killzones (IST)"),
            ("levels", "PDH / PDL, opening range"),
            ("org", "Opening range gap / NWOG"),
            ("cpr", "CPR & previous week high / low"),
            ("zones", "Support / resistance zones"),
            ("pd", "Premium / discount"),
        ],
    ),
    (
        "Liquidity",
        [
            ("liquidity", "Liquidity: BSL / SSL, EQH / EQL"),
            ("sweeps", "Sweeps (Turtle Soup)"),
        ],
    ),
    (
        "Structure",
        [
            ("bos", "Break of structure (BOS)"),
            ("mss", "Market structure shift (MSS)"),
            ("disp", "Displacement candles"),
        ],
    ),
    (
        "PD arrays",
        [
            ("fvg", "FVG (BISI / SIBI)"),
            ("fpfvg", "1st presented FVG reflections"),
            ("ifvg", "Inversion FVG"),
            ("ob", "Order blocks"),
            ("breaker", "Breaker / mitigation blocks"),
            ("rejection", "Rejection blocks"),
            ("bpr", "Balanced price range"),
            ("vi", "Volume imbalance"),
        ],
    ),
    (
        "Higher timeframe & models",
        [
            ("htf", "HTF key levels"),
            ("obsidian", "Obsidian setups"),
            ("mmm", "Market maker models"),
            ("po3", "Power of 3"),
        ],
    ),
]
LAYERS = tuple(k for _, items in LAYER_GROUPS for k, _ in items)
LAYER_NAMES = {k: v for _, items in LAYER_GROUPS for k, v in items}
SESSION_OPEN, SESSION_CLOSE = time(9, 15), time(15, 30)
TODAY_TTL = 10.0  # seconds between refreshes of today's candles


def ist_now() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


def epoch(ts) -> int:
    return int(calendar.timegm(pd.Timestamp(ts).timetuple()))


def bars_to_frame(bars: list[Bar]) -> pd.DataFrame:
    idx = pd.DatetimeIndex([b.t for b in bars])
    return pd.DataFrame(
        {
            "open": [b.o for b in bars],
            "high": [b.h for b in bars],
            "low": [b.l for b in bars],
            "close": [b.c for b in bars],
            "volume": 0.0,
        },
        index=idx,
    )


# =============================================================================
# Data: cached history + today's candles (intraday API + live feed ticks, LTP fallback)
# =============================================================================
class ChartData:
    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.lock = threading.Lock()
        self._hist: dict[tuple, list[Bar]] = {}
        self._today: dict[str, tuple[float, list[Bar], str]] = {}
        self._ltp_bars: dict[str, list[Bar]] = {}
        self.feed = None  # app.dhan.feed.FeedHub, set by the app factory
        self.stocks = None  # app.dhan.instruments.StockMaster: NSE stocks by symbol

    def instrument(self, symbol: str) -> tuple[str, str, str]:
        """Dhan instrument for an index in INSTRUMENTS or any NSE stock symbol."""
        inst = INSTRUMENTS.get(symbol)
        if inst is None and self.stocks is not None:
            inst = self.stocks.resolve(symbol)
        if inst is None:
            raise ValueError(f"Unknown symbol {symbol}: not an index here or an NSE stock")
        return inst

    def minutes(
        self, client: DhanClient, symbol: str, sessions: int, end: date | None
    ) -> tuple[list[Bar], dict]:
        """1-min bars for the last ``sessions`` sessions ending ``end`` (None = live)."""
        inst = self.instrument(symbol)
        now = ist_now()
        live = end is None or end >= now.date()
        last_day = now.date() if live else end
        hist_end = last_day - timedelta(days=1) if live else last_day
        start = hist_end - timedelta(days=int(sessions * 1.6) + 10)
        key = (symbol, start, hist_end)
        with self.lock:
            hist = self._hist.get(key)
        if hist is None:
            hist = MarketData(client, self.cache_dir).minutes(inst, start, hist_end)
            with self.lock:
                self._hist[key] = hist
        meta = {"live": live, "source": "history", "market_open": False, "today_bars": 0}
        today: list[Bar] = []
        if live:
            today, src, is_open = self._today_bars(client, symbol, now)
            meta.update(source=src, market_open=is_open, today_bars=len(today))
        bars = hist + [b for b in today if not hist or b.t > hist[-1].t]
        days = sorted({b.t.date() for b in bars})[-sessions:]
        keep = set(days)
        return [b for b in bars if b.t.date() in keep], meta

    def _today_bars(self, client: DhanClient, symbol: str, now: datetime):
        is_open = now.weekday() < 5 and SESSION_OPEN <= now.time() <= SESSION_CLOSE
        live = self.feed.minute_bars(symbol, now.date()) if self.feed is not None else []
        # the LTP fallback is only needed when the live feed has nothing either
        bars, src = self._rest_today(client, symbol, now, is_open and not live)
        if live:
            src = f"{src} + Dhan live feed" if bars else "Dhan live feed (ticks since it connected)"
        return merge_minutes(bars, live, Bar, now), src, is_open

    def _rest_today(self, client: DhanClient, symbol: str, now: datetime, is_open: bool):
        with self.lock:
            cached = self._today.get(symbol)
        if cached and _time.monotonic() - cached[0] < TODAY_TTL:
            return cached[1], cached[2]
        sid, seg, inst = self.instrument(symbol)
        day = now.date()
        try:
            payload = client.intraday(sid, seg, inst, f"{day} 09:00:00", f"{day} 16:00:00")
            bars = clean_session_bars(parse_candles(payload), 0)
        except DhanAPIError:
            bars = []
        src = "intraday API"
        if not bars and is_open:  # fallback: build 1-min bars from the LTP while the page polls
            bars, src = (
                self._ltp_fallback(client, symbol, now),
                "LTP (built while this page is open)",
            )
        with self.lock:
            self._today[symbol] = (_time.monotonic(), bars, src)
        return bars, src

    def _ltp_fallback(self, client: DhanClient, symbol: str, now: datetime) -> list[Bar]:
        sid_s, seg, _ = self.instrument(symbol)
        sid = int(sid_s)
        try:
            body = client.ltp({seg: [sid]})
            px = (((body.get("data") or {}).get(seg) or {}).get(str(sid)) or {}).get("last_price")
        except DhanAPIError:
            px = None
        bars = [b for b in self._ltp_bars.get(symbol, []) if b.t.date() == now.date()]
        if px:
            px = float(px)
            minute = now.replace(second=0, microsecond=0)
            if bars and bars[-1].t == minute:
                b = bars[-1]
                b.h, b.l, b.c = max(b.h, px), min(b.l, px), px
            else:
                bars.append(Bar(minute, px, px, px, px))
        self._ltp_bars[symbol] = bars
        return list(bars)


# =============================================================================
# Overlays
# =============================================================================
def _first(mask: np.ndarray, offset: int) -> int | None:
    hits = np.flatnonzero(mask)
    return int(hits[0] + offset) if hits.size else None


class TracingStrategy(ICTStrategy):
    """The skill's state machine, recording each Market Maker setup for drawing."""

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self.records: list[dict] = []
        self._open: dict | None = None

    def step(self, t: int) -> None:
        before_log, had_setup, had_pos = dict(self.log), self.setup, self.pos
        super().step(t)
        sg = self.sign
        if self.setup is not None and self.setup is not had_setup:
            s = self.setup
            self._open = {
                "tap": t,
                "poi_kind": s.poi.kind,
                "poi_level": sg * s.poi.level,
                "poi_floor": sg * s.poi.floor,
                "target": sg * s.target,
                "target_from": int(self.htf["first_pos"].iloc[s.target_htf_idx]),
                "status": "awaiting confirmation",
            }
            self.records.append(self._open)
        if self.pos is not None and had_pos is None and self._open is not None:
            p = self.pos
            self._open.update(
                status="in trade",
                entry_pos=t,
                entry=sg * p.entry,
                stop=sg * p.initial_stop,
                model=p.model,
            )
        if had_pos is not None and self.pos is None and self._open is not None:
            tr = self.trades[-1]
            self._open.update(
                status="closed",
                exit_pos=t,
                exit=tr["exit"],
                exit_reason=tr["exit_reason"],
                r=tr["r"],
            )
            self._open = None
        elif had_setup is not None and self.setup is None and had_pos is None and self._open:
            diff = [k for k, v in self.log.items() if v != before_log.get(k, 0)]
            reason = next((k for k in diff if k.startswith(("invalidated", "expired"))), "dropped")
            self._open.update(status=reason, end_pos=t)
            self._open = None

    def run(self) -> dict:
        for t in range(self.n):
            self.step(t)
        # a position still open at the last bar is live, not "closed at end of data"
        return self.report()


def build_overlays(df: pd.DataFrame, htf_rule: str, tf: str = "1m", models: bool = True) -> dict:
    """All ICT layers for a CLOSED-bar OHLC frame (session-anchored, naive IST index).

    ``models``: also run the Market Maker state machine (the slow part, ~1-2 s).
    """
    out = build_engine(df, htf_rule, tf)
    if tf in ("1D", "1W") and len(df):
        # a candle is a whole session here: per-session marks (breaks, PDH / PDL, opening gaps,
        # daily CPR) would repeat on every candle, so keep only those still running at the last bar
        last = epoch(df.index[-1])
        out["breaks"] = []
        for key in ("lines", "boxes"):
            out[key] = [
                x
                for x in out[key]
                if (x["layer"] not in SESSION_LAYERS or x["t2"] >= last)
                and not (tf == "1W" and x["layer"] == "levels")  # "PDH" would be last week's
            ]
        if tf == "1W":  # the "previous session" a weekly candle sweeps is last week
            for m in out["markers"]:
                if m["text"] in ("PDH sweep", "PDL sweep"):
                    m["text"] = m["text"].replace("PD", "PW")
        for layer in SESSION_LAYERS:
            if layer in out["counts"]:
                out["counts"][layer] = sum(
                    x["layer"] == layer for key in ("lines", "boxes") for x in out[key]
                )
    out["counts"]["sessions"] = len(out["breaks"])
    if len(df) < 5 or not models:
        return out
    times = [epoch(t) for t in df.index]
    n = len(df)

    def T(i: int) -> int:  # noqa: N802
        return times[min(max(int(i), 0), n - 1)]

    # Market Maker Buy / Sell models: the ict-smc-algo state machine (TI-aligned params)
    found = []
    p = skill_params()
    for side, name in (("long", "MMBM"), ("short", "MMSM")):
        strat = TracingStrategy(
            df, BacktestConfig(htf_rule=htf_rule, side=side, session=ict.NSE), p
        )
        strat.run()
        for rec in strat.records:
            end = rec.get("exit_pos", rec.get("end_pos", n - 1))
            found.append(
                {
                    "model": name,
                    "side": "bull" if side == "long" else "bear",
                    "tap_time": T(rec["tap"]),
                    "poi_kind": "HTF FVG" if rec["poi_kind"] == "fvg" else "HTF swing (ERL)",
                    "poi_level": round(rec["poi_level"], 2),
                    "poi_floor": round(rec["poi_floor"], 2),
                    "target": round(rec["target"], 2),
                    "target_time": T(rec["target_from"]),
                    "status": rec["status"],
                    "entry_model": rec.get("model"),
                    "entry_time": T(rec["entry_pos"]) if "entry_pos" in rec else None,
                    "entry": round(rec["entry"], 2) if "entry" in rec else None,
                    "stop": round(rec["stop"], 2) if "stop" in rec else None,
                    "exit_time": T(rec["exit_pos"]) if "exit_pos" in rec else None,
                    "exit": rec.get("exit"),
                    "exit_reason": rec.get("exit_reason"),
                    "r": rec.get("r"),
                    "end_time": T(end),
                }
            )
        out["counts"]["mmm"] = out["counts"].get("mmm", 0) + len(strat.records)
    out["models"] = sorted(found, key=lambda m: m["tap_time"])
    return out


# =============================================================================
# Chart service
# =============================================================================
class ChartService:
    def __init__(self, data_dir: Path) -> None:
        self.data = ChartData(Path(data_dir) / "cache")
        self._cache: dict[tuple, dict] = {}

    def build(
        self,
        client: DhanClient,
        symbol: str,
        tf: str,
        sessions: int | None,
        end: date | None,
        models: bool = True,
    ) -> dict:
        self.data.instrument(symbol)  # ValueError for an unknown symbol
        if tf not in TIMEFRAMES:
            raise ValueError(f"Unknown timeframe {tf}")
        rule, htf_rule, default_sessions, max_sessions = TIMEFRAMES[tf]
        sessions = max(1, min(sessions or default_sessions, max_sessions))
        key = (symbol, tf, sessions, end, models)
        if end is not None and end < ist_now().date() and key in self._cache:
            return self._cache[key]
        bars, meta = self.data.minutes(client, symbol, sessions, end)
        result = chart_payload(bars, tf, meta, models)
        result.update(symbol=symbol, sessions=sessions)
        if not meta["live"]:
            self._cache[key] = result
        return result


def chart_payload(bars: list[Bar], tf: str, meta: dict | None = None, models: bool = True) -> dict:
    """Candles + overlays for 1-minute ``bars`` shown at timeframe ``tf``."""
    meta = meta or {"live": False, "source": "history", "market_open": False}
    rule, htf_rule, _, _ = TIMEFRAMES[tf]
    if not bars:
        return {
            "tf": tf,
            "htf": htf_rule,
            "candles": [],
            **meta,
            "overlays": build_overlays(pd.DataFrame(), htf_rule, tf),
            "forming": False,
        }
    minute = bars_to_frame(bars)
    now = ist_now()
    if tf == "1m":
        frame = minute
        forming = bool(
            meta.get("live")
            and meta.get("market_open")
            and frame.index[-1] >= now.replace(second=0, microsecond=0)
        )
        closed = frame.iloc[:-1] if forming else frame
    else:
        full = ict.resample_htf(minute, rule, ict.NSE)  # flags a still-forming last bar
        frame = full[["open", "high", "low", "close", "volume"]]
        if tf in ("1D", "1W"):  # day / week bars start at the 09:15 open, inside the session
            frame = frame.set_axis(frame.index + pd.Timedelta(hours=9, minutes=15))
        forming = not bool(full["complete"].iloc[-1])
        closed = frame.iloc[:-1] if forming else frame
    overlays = build_overlays(closed, htf_rule, tf, models)
    candles = [
        {
            "time": epoch(t),
            "open": float(r.open),
            "high": float(r.high),
            "low": float(r.low),
            "close": float(r.close),
        }
        for t, r in zip(frame.index, frame.itertuples(index=False), strict=True)
    ]
    return {
        "tf": tf,
        "htf": htf_rule,
        "candles": candles,
        "forming": forming,
        "last_price": candles[-1]["close"],
        "as_of": (minute.index[-1] if tf in ("1D", "1W") else frame.index[-1]).strftime(
            "%d %b %Y, %H:%M"
        ),  # a day / week bar is labelled at its start, so show its latest minute instead
        "overlays": overlays,
        **meta,
    }
