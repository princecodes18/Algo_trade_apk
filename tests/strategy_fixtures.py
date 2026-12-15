"""Synthetic Nifty minute data with one textbook bearish Turtle Soup setup."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta

from app.strategy.bars import Bar

TEST_DAY = date(2026, 3, 4)  # Wednesday; next weekly expiry Tue 2026-03-10


def _weekdays_before(d: date, n: int) -> list[date]:
    out, cur = [], d - timedelta(days=1)
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur)
        cur -= timedelta(days=1)
    return out[::-1]


def history_minutes(days: int = 22) -> list[Bar]:
    """Quiet sine-wave sessions around 25,000; the 3rd-last session dips to ~24,900."""
    bars: list[Bar] = []
    for n, d in enumerate(_weekdays_before(TEST_DAY, days)):
        prev = None
        for k in range(375):
            t = datetime(d.year, d.month, d.day, 9, 15) + timedelta(minutes=k)
            px = 25000 + 10 * math.sin(2 * math.pi * k / 30)
            if n == days - 3 and 200 <= k <= 260:
                px -= 100 - abs(k - 230) * (100 / 30)
            o = prev if prev is not None else px
            bars.append(Bar(t, o, max(o, px) + 0.5, min(o, px) - 0.5, px))
            prev = px
    return bars


# (o, h, l, c) 3-minute bars for the test day from 09:15
TEST_DAY_3M = [
    (25000, 25005, 24995, 25000),  # 09:15 opening range
    (25000, 25005, 24995, 25000),  # 09:18
    (25000, 25005, 24995, 25000),  # 09:21
    (25000, 25005, 24995, 25000),  # 09:24
    (25000, 25005, 24995, 25000),  # 09:27
    (25000, 25004, 24996, 24999),  # 09:30
    (24999, 25000, 24990, 24992),  # 09:33 swing low (pivot) 24,990
    (24992, 24998, 24994, 24997),  # 09:36
    (24997, 25008, 24995, 25006),  # 09:39
    (25006, 25018, 25004, 25007),  # 09:42 sweeps PDH 25,010 and closes back below
    (25007, 25008, 24985, 24986),  # 09:45 displacement, closes below 24,990 -> MSS
    (24986, 24995, 24980, 24990),  # 09:48 completes the bearish FVG 24,995-25,004
    (24990, 24996, 24988, 24994),  # 09:51 retrace into the FVG -> entry at 24,995
    (24994, 24995, 24960, 24962),  # 09:54
    (24962, 24965, 24880, 24884),  # 09:57 reaches the ~24,891 sell-side target (dip low)
]


def _split(t: datetime, o: float, h: float, low: float, c: float) -> list[Bar]:
    m = timedelta(minutes=1)
    if c < o:  # o -> h -> l -> c
        return [Bar(t, o, h, o, h), Bar(t + m, h, h, low, low), Bar(t + 2 * m, low, c, low, c)]
    return [Bar(t, o, o, low, low), Bar(t + m, low, h, low, h), Bar(t + 2 * m, h, h, c, c)]


def setup_day_minutes(extra_flat_until: str | None = "15:29") -> list[Bar]:
    start = datetime(TEST_DAY.year, TEST_DAY.month, TEST_DAY.day, 9, 15)
    out: list[Bar] = []
    for n, (o, h, low, c) in enumerate(TEST_DAY_3M):
        out += _split(start + timedelta(minutes=3 * n), o, h, low, c)
    if extra_flat_until:
        hh, mm = map(int, extra_flat_until.split(":"))
        t = out[-1].t + timedelta(minutes=1)
        last = out[-1].c
        while t.time() <= datetime(2000, 1, 1, hh, mm).time():
            out.append(Bar(t, last, last + 0.5, last - 0.5, last))
            t += timedelta(minutes=1)
    return out


def vix_bars(level: float = 14.0) -> list[Bar]:
    t = datetime(2025, 1, 1, 9, 15)
    return [Bar(t, level, level, level, level)]
