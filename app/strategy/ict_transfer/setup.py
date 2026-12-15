"""Sweep -> MSS -> FVG on one session's closed bars (R02, R06-R12, N-R02b, N-R08..N-R11c).

Written for shorts only. A long is the same code on the price-mirrored day
(``ict_primitives.mirror``), so anything price-relative uses ``abs(price)``.
Frames hold one session each, so no swing or gap can use two sessions (N-R02b).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import pandas as pd

from app.ict_skill import ict
from app.strategy.ict_transfer.config import EPS, Params

SESSION = ict.Session(close=time(15, 45), tz=None)
EXEC_MIN, ORIGIN_MIN = 5, 15  # A08, N-R11c


@dataclass(frozen=True)
class Candidate:
    swept: tuple[str, ...]
    sweep_time: datetime
    extreme: float
    mss_level: float
    mss_time: datetime  # start of the 5m bar that closed through the swing
    gap: tuple[float, float]  # (bottom, top)
    c2_high: float
    range_low: float
    eq: float
    entry: float
    signal_time: datetime  # close of the bar that completed MSS and FVG; the order goes here


def session_bars(minutes: pd.DataFrame, d: date, size: int) -> pd.DataFrame:
    """Closed ``size``-minute bars of day ``d``, anchored at 09:15."""
    day = minutes[minutes.index.date == d]
    if day.empty:
        return day.iloc[:0]
    out = ict.resample_htf(day, f"{size}min", SESSION)
    return out[out["complete"]]


def is_sweep(high: float, level: float, tick: float, p: Params) -> bool:
    return high >= level + p.sweep_min_ticks * tick - EPS  # R06


def is_mss(low: float, close: float, level: float, p: Params) -> bool:
    return (low if p.mss_confirm == "wick" else close) < level - EPS  # N-R08


def equilibrium(low: float, high: float) -> float:
    return low + 0.5 * (high - low)  # R11


def entry_price(c3_high: float, tick: float, p: Params) -> float:
    return round(c3_high + p.entry_offset_ticks * tick, 4)  # R12


def big_enough(size: float, price: float, tick: float, p: Params) -> bool:
    return size >= max(tick, p.fvg_min_pct * abs(price)) - EPS  # N-R09


def find_setup(
    bars: pd.DataFrame,
    bars15: pd.DataFrame,
    levels: dict[str, float],
    tick: float,
    p: Params,
) -> tuple[Candidate | None, list[str]]:
    """The first short candidate of the day, and why earlier or this attempt failed."""
    log: list[str] = []
    if bars.empty:
        return None, ["NO_BARS"]
    high, low, close = (bars[k].to_numpy(float) for k in ("high", "low", "close"))
    times = bars.index
    step = timedelta(minutes=EXEC_MIN)
    swings = ict.find_fractal_lows(bars)
    gaps = ict.find_fvgs(bars)
    gaps = gaps[gaps["side"] == "bear"]
    pools = dict(levels)
    sweep = ext = mss = None  # bar positions
    swept: list[str] = []
    level: float | None = None  # the swing the MSS must close through
    eq = range_low = 0.0
    checked: set[int] = set()

    for i, t in enumerate(times):
        if t.time() < p.sweep_start:
            continue
        if sweep is not None and mss is None and i - sweep > p.mss_timeout_bars:
            # R07: with no swing there was nothing to break. A02. Swept levels stay used (§7 #5)
            log.append("NO_SWING" if level is None else "MSS_TIMEOUT")
            sweep, ext, swept, level = None, None, [], None
        hit = [n for n, price in pools.items() if is_sweep(high[i], price, tick, p)]
        for name in hit:
            del pools[name]
        if sweep is None:
            if not hit:
                continue
            if t.time() >= p.entry_end:
                return None, [*log, "WINDOW"]
            sweep, ext, swept = i, i, hit
        elif mss is None:
            swept += hit  # N-R03b: a further sweep only updates the extreme
            if high[i] > high[ext] + EPS:
                ext = i

        if mss is None:
            before = swings[swings["known_at"] < ext]  # R07: confirmed before the extreme bar
            if before.empty:
                continue
            level = float(before["price"].iloc[-1])
            if not is_mss(low[i], close[i], level, p):
                continue
            mss = i
            first = _run_origin(bars, bars15, times[sweep], t + step)  # N-R11c
            end = ext + 1 if ext < mss else ext
            range_low = float(low[first:end].min())
            eq = equilibrium(range_low, high[ext])
        elif high[i] > high[ext] + EPS:
            return None, [*log, "NEW_EXTREME"]  # plan §7 #6

        # gaps whose candle 3 has closed, in formation order (N-R09b; never read ahead)
        ready = gaps[(gaps["idx"] >= ext) & (gaps["idx"] <= mss + p.fvg_grace_bars)]
        for g in ready[ready["known_at"] <= i].itertuples():
            j = int(g.idx)
            if j in checked:
                continue
            checked.add(j)
            entry = entry_price(high[j + 1], tick, p)
            if not big_enough(g.size, close[j], tick, p) or entry < eq - EPS:
                continue
            signal = t + step
            if signal.time() >= p.entry_end:
                return None, [*log, "WINDOW"]
            return (
                Candidate(
                    tuple(swept),
                    times[sweep],
                    float(high[ext]),
                    level,
                    times[mss],
                    (float(g.bottom), float(g.top)),
                    float(high[j]),
                    range_low,
                    eq,
                    entry,
                    signal,
                ),
                log,
            )
        if i >= mss + p.fvg_grace_bars + 1:
            return None, [*log, "NO_FVG"]
    return None, log


def _run_origin(
    bars: pd.DataFrame, bars15: pd.DataFrame, sweep_start: datetime, known_by: datetime
) -> int:
    """Position of today's last confirmed 15m swing low before the run, else the open."""
    if len(bars15) < 3:
        return 0
    swings = ict.find_fractal_lows(bars15)
    wait = timedelta(minutes=ORIGIN_MIN)
    for s in swings.iloc[::-1].itertuples():
        confirmed = bars15.index[int(s.known_at)] + wait
        if confirmed <= known_by and bars15.index[int(s.idx)] < sweep_start:
            return int(bars.index.searchsorted(bars15.index[int(s.idx)]))
    return 0
