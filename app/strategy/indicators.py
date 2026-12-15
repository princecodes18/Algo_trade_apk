"""Classic indicators on closed bars, matching TradingView's built-ins.

Every function returns a list aligned with its input; values that are not yet defined
(warm-up) are None. Value i only uses inputs 0..i, so nothing looks ahead.
"""

from __future__ import annotations

import math
from collections.abc import Sequence


def rma(values: Sequence[float], n: int) -> list[float | None]:
    """Wilder's moving average (TradingView ta.rma): seeded with the SMA of the first n."""
    out: list[float | None] = [None] * len(values)
    if len(values) < n:
        return out
    avg = sum(values[:n]) / n
    out[n - 1] = avg
    for i in range(n, len(values)):
        avg = (avg * (n - 1) + values[i]) / n
        out[i] = avg
    return out


def true_range(h: Sequence[float], lo: Sequence[float], c: Sequence[float]) -> list[float]:
    tr = []
    for i in range(len(c)):
        if i == 0:
            tr.append(h[0] - lo[0])
        else:
            tr.append(max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1])))
    return tr


def atr(h: Sequence[float], lo: Sequence[float], c: Sequence[float], n: int):
    return rma(true_range(h, lo, c), n)


def supertrend(
    h: Sequence[float], lo: Sequence[float], c: Sequence[float], period: int = 10, mult: float = 2
) -> tuple[list[float | None], list[int | None]]:
    """SuperTrend line and direction (+1 up / -1 down), as in TradingView's classic script."""
    a = atr(h, lo, c, period)
    line: list[float | None] = [None] * len(c)
    trend: list[int | None] = [None] * len(c)
    up_prev = dn_prev = None
    tr_prev = 1
    for i in range(len(c)):
        if a[i] is None:
            continue
        mid = (h[i] + lo[i]) / 2
        up, dn = mid - mult * a[i], mid + mult * a[i]
        if up_prev is not None and c[i - 1] > up_prev:
            up = max(up, up_prev)
        if dn_prev is not None and c[i - 1] < dn_prev:
            dn = min(dn, dn_prev)
        t = tr_prev
        if tr_prev == -1 and dn_prev is not None and c[i] > dn_prev:
            t = 1
        elif tr_prev == 1 and up_prev is not None and c[i] < up_prev:
            t = -1
        line[i], trend[i] = (up if t == 1 else dn), t
        up_prev, dn_prev, tr_prev = up, dn, t
    return line, trend


def rsi(c: Sequence[float], n: int = 14) -> list[float | None]:
    """Wilder's RSI (TradingView ta.rsi)."""
    out: list[float | None] = [None] * len(c)
    if len(c) <= n:
        return out
    gains = [max(c[i] - c[i - 1], 0.0) for i in range(1, len(c))]
    losses = [max(c[i - 1] - c[i], 0.0) for i in range(1, len(c))]
    ag, al = rma(gains, n), rma(losses, n)
    for i in range(len(gains)):
        if ag[i] is None:
            continue
        if al[i] == 0:
            out[i + 1] = 100.0 if ag[i] > 0 else 50.0
        else:
            out[i + 1] = 100.0 - 100.0 / (1.0 + ag[i] / al[i])
    return out


def bollinger(c: Sequence[float], n: int = 20, k: float = 2.0):
    """(basis, upper, lower) with the population standard deviation (TradingView ta.stdev)."""
    basis: list[float | None] = [None] * len(c)
    upper: list[float | None] = [None] * len(c)
    lower: list[float | None] = [None] * len(c)
    for i in range(n - 1, len(c)):
        w = c[i - n + 1 : i + 1]
        m = sum(w) / n
        sd = math.sqrt(sum((x - m) ** 2 for x in w) / n)
        basis[i], upper[i], lower[i] = m, m + k * sd, m - k * sd
    return basis, upper, lower


def pivots_traditional(high: float, low: float, close: float) -> dict[str, float]:
    """Floor-trader (traditional) pivots from one period's high, low and close."""
    p = (high + low + close) / 3
    return {
        "P": p,
        "R1": 2 * p - low,
        "S1": 2 * p - high,
        "R2": p + (high - low),
        "S2": p - (high - low),
        "R3": high + 2 * (p - low),
        "S3": low - 2 * (high - p),
    }
