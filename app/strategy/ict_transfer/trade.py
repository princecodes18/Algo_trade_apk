"""Stop, targets, size, and the simulated fill and management of a short (long = mirrored).

N-R13b, N-R14b, N-R14c, N-R16, N-R17, N-R20, N-R21, R15, R17. Nothing here talks to a broker.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

import pandas as pd

from app.ict_skill import ict
from app.strategy.ict_transfer.config import EPS, Params
from app.strategy.ict_transfer.levels import round_tick
from app.strategy.ict_transfer.setup import Candidate


@dataclass(frozen=True)
class Order:
    time: datetime
    entry: float
    stop: float
    tp1: float | None
    tp2: float
    gap_top: float
    cost: float  # planned round trip, points
    charges: float  # points per unit, without slippage


@dataclass
class Result:
    status: str  # CANCELLED:<why> / MISSED / STOP / BREAKEVEN / TARGET / TIME / DATA_GAP
    end_time: datetime | None = None
    fill_time: datetime | None = None
    exits: list[tuple[datetime, int, float]] = field(default_factory=list)  # time, lots, price
    r: float | None = None  # net of charges, in units of the planned risk


def order_gate(t: datetime, expiry: date, mpc_day: bool, p: Params) -> str | None:
    """Why no new order may be placed at ``t``."""
    now = t.time()
    if expiry == t.date() and now >= p.expiry_cutoff:
        return "EXPIRY_CUTOFF"  # N-R12 / N-R19
    if now >= p.entry_end or p.midday[0] <= now < p.midday[1]:
        return "WINDOW"
    if mpc_day and p.mpc_block[0] <= now < p.mpc_block[1]:
        return "MPC_BLOCK"
    return None


def stop_price(entry: float, c2_high: float, sig: float, tick: float, p: Params) -> float | None:
    """N-R13a stop, moved out to the minimum distance; None if beyond the maximum (N-R13b)."""
    stop = round(c2_high + p.stop_buffer_ticks * tick, 4)
    nearest = entry + max(p.stop_min_sigma * sig * abs(entry), tick)
    if stop < nearest - EPS:
        stop = round_tick(nearest, tick, up=True)
    return None if stop - entry > p.stop_max_sigma * sig * abs(entry) + EPS else stop


def rr_after_costs(entry: float, stop: float, target: float, cost: float) -> float:
    return (entry - target - cost) / (stop - entry + cost)  # user, 2026-12-11


def passes(entry: float, stop: float, target: float, cost: float, p: Params) -> bool:
    return (
        entry - target >= p.cost_floor_k * cost - EPS
        and rr_after_costs(entry, stop, target, cost) >= p.min_rr - EPS
    )


def pick_target(
    entry: float,
    stop: float,
    cost: float,
    levels: dict[str, float],
    bars: pd.DataFrame,
    bars15: pd.DataFrame,
    p: Params,
) -> float | None:
    """N-R14c. ``bars`` and ``bars15`` end at the signal. A traded-through level is no target."""
    traded = bars["low"].min()
    beyond = sorted((v for v in levels.values() if v < entry and traded >= v), reverse=True)
    if not beyond and len(bars15) >= 3:  # R14 fallback: today's nearest unswept 15m swing low
        lows = bars15["low"].to_numpy(float)
        swings = ict.find_fractal_lows(bars15)
        open_ = [
            float(s.price)
            for s in swings.itertuples()
            if s.price < entry and lows[int(s.idx) + 1 :].min() >= s.price and traded >= s.price
        ]
        beyond = [max(open_)] if open_ else []
    return next((t for t in beyond if passes(entry, stop, t, cost, p)), None)


def first_opposing_gap(bars: pd.DataFrame, entry: float, eq: float, tp2: float) -> float | None:
    """TP1 (R14 / A14): near edge of the nearest untouched opposing gap in discount."""
    gaps = ict.find_fvgs(bars)
    lows = bars["low"].to_numpy(float)
    tops = [
        float(g.top)
        for g in gaps[gaps["side"] == "bull"].itertuples()
        if tp2 < g.top < min(entry, eq)
        and (lows[int(g.known_at) + 1 :] > g.top).all()  # untouched since candle 3
    ]
    return max(tops) if tops else None


def affordable(entry: float, stop: float, cost: float, lot: int, p: Params) -> bool:
    return p.lots * (stop - entry + cost) * lot <= p.equity * p.risk_pct + EPS  # N-R20


def build_order(
    c: Candidate,
    levels: dict[str, float],
    bars: pd.DataFrame,
    bars15: pd.DataFrame,
    sig: float,
    tick: float,
    lot: int,
    p: Params,
) -> tuple[Order | None, str | None]:
    """The planned order, or why there is none. Frames must end at the signal."""
    stop = stop_price(c.entry, c.c2_high, sig, tick, p)
    if stop is None:
        return None, "STOP_TOO_WIDE"
    d = c.signal_time.date()
    cost = p.cost(c.entry, d, tick)
    tp2 = pick_target(c.entry, stop, cost, levels, bars, bars15, p)
    if tp2 is None:
        return None, "NO_TARGET"
    if not affordable(c.entry, stop, cost, lot, p):
        return None, "SIZE_SKIP"
    tp1 = first_opposing_gap(bars, c.entry, c.eq, tp2)
    return (
        Order(c.signal_time, c.entry, stop, tp1, tp2, c.gap[1], cost, p.charges(c.entry, d)),
        None,
    )


def simulate(
    order: Order, minutes: pd.DataFrame, tick: float, expiry: date, mpc_day: bool, p: Params
) -> Result:
    """Walk the one-minute bars after the signal. Anything ambiguous goes against the trade."""
    day = order.time.date()
    cancel_times = [p.entry_end]
    if mpc_day and order.time.time() < p.mpc_block[0]:
        cancel_times.append(p.mpc_block[0])  # plan §7 #15
    if expiry == day:
        cancel_times.append(p.expiry_cutoff)
    cancel_at: time = min(cancel_times)
    slip = p.stop_slippage_ticks * tick
    through = p.fill_through_ticks * tick
    res = Result("CANCELLED:NO_FILL")
    stop, lots = order.stop, p.lots
    last_t, last_close = order.time - timedelta(minutes=1), None
    open_time = datetime.combine(day, time(9, 15))

    def exit_(t: datetime, n: int, price: float, status: str) -> None:
        nonlocal lots
        res.exits.append((t, n, round(price, 4)))
        lots -= n
        if not lots:
            res.status, res.end_time = status, t

    for row in minutes[(minutes.index >= order.time) & (minutes.index.date == day)].itertuples():
        t, o, h, low, close = row.Index, row.open, row.high, row.low, row.close
        gap = (t - last_t) > timedelta(minutes=p.max_gap_minutes + 1)
        last_t, last_close = t, close
        if res.fill_time is None:
            if t.time() >= cancel_at:
                return Result("CANCELLED:WINDOW", t)
            if gap:
                return Result("CANCELLED:DATA_GAP", t)
            if low <= (order.tp1 if order.tp1 is not None else order.tp2) + EPS:
                return Result("MISSED", t)  # R15: counted apart from losses
            if h >= order.entry + through - EPS:
                res.fill_time = t
                if h >= stop - EPS:  # same bar: stop first (A35)
                    exit_(t, lots, max(stop, o) + slip, "STOP")
                    break
            elif (t - open_time) // timedelta(minutes=1) % 5 == 4 and close > order.gap_top + EPS:
                return Result("CANCELLED:BODY_CLOSE", t)  # R15 / A29, on the 5m close
            continue
        if gap:
            exit_(t, lots, o + slip, "DATA_GAP")
        elif t.time() >= p.flatten:
            exit_(t, lots, o + slip, "TIME")  # N-R21
        elif h >= stop - EPS:
            exit_(t, lots, max(stop, o) + slip, "BREAKEVEN" if stop == order.entry else "STOP")
        else:
            if order.tp1 is not None and lots == p.lots and low <= order.tp1 - through + EPS:
                exit_(t, lots // 2, order.tp1, "TARGET")
                stop = order.entry  # N-R17, effective from the next bar
            if lots and low <= order.tp2 - through + EPS:
                exit_(t, lots, order.tp2, "TARGET")
        if not lots:
            break

    if res.fill_time is None:
        return res
    if lots:  # the data ended with the position open
        exit_(last_t, lots, last_close + slip, "DATA_GAP")
    points = sum(n * (order.entry - price) for _, n, price in res.exits)
    risk = p.lots * (order.stop - order.entry + order.cost)
    res.r = round((points - p.lots * order.charges) / risk, 4)
    return res
