"""Pre-session levels on the future: spot PDH/PDL plus basis, and the opening range (N-R03*)."""

from __future__ import annotations

import math
from datetime import time

import pandas as pd

OR_END = time(9, 30)


def round_tick(price: float, tick: float, up: bool) -> float:
    steps = round(price / tick, 6)
    return round((math.ceil(steps) if up else math.floor(steps)) * tick, 4)


def sigma(vix_prev: float | None) -> float | None:
    """Expected daily move as a fraction of price (N-R13b). None means no trading."""
    return vix_prev / 100 / math.sqrt(252) if vix_prev and vix_prev > 0 else None


def basis(fut_prev: pd.DataFrame, spot_prev: pd.DataFrame, at: time) -> float | None:
    """Future minus spot on the previous session's ``at`` one-minute close (N-R03c)."""
    closes = [df.loc[df.index.time == at, "close"] for df in (fut_prev, spot_prev)]
    if any(c.empty for c in closes):
        return None
    return float(closes[0].iloc[-1] - closes[1].iloc[-1])


def build_levels(
    spot_pdh: float,
    spot_pdl: float,
    base: float,
    spot_today: pd.DataFrame,
    fut_today: pd.DataFrame,
    tick: float,
) -> tuple[dict[str, float], dict[str, float], list[str]]:
    """(buy-side levels, sell-side levels, levels dropped as already crossed).

    Whether a spot level was crossed before 09:30 is checked on spot (N-R03b, N-R06b).
    A mapped level off the tick grid is rounded so it is harder to sweep (plan §7 #12).
    """
    early_spot = spot_today[spot_today.index.time < OR_END]
    early_fut = fut_today[fut_today.index.time < OR_END]
    if early_spot.empty or early_fut.empty:
        return {}, {}, []
    bsl = {"ORH": float(early_fut["high"].max())}
    ssl = {"ORL": float(early_fut["low"].min())}
    crossed = []
    if early_spot["high"].max() > spot_pdh:
        crossed.append("PDH")
    else:
        bsl["PDH"] = round_tick(spot_pdh + base, tick, up=True)
    if early_spot["low"].min() < spot_pdl:
        crossed.append("PDL")
    else:
        ssl["PDL"] = round_tick(spot_pdl + base, tick, up=False)
    return bsl, ssl, crossed


def gift_log(
    move: float | None, prev_close: float, spot_pdh: float, spot_pdl: float
) -> dict | None:
    """N-R03d: which levels a gap of GIFT Nifty's size would cross. Logged only; None if no data."""
    if move is None:
        return None
    implied = prev_close + move
    crosses = [n for n, hit in (("PDH", implied > spot_pdh), ("PDL", implied < spot_pdl)) if hit]
    return {"move": move, "would_cross": crosses}
