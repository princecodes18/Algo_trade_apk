"""OHLC bars and session-anchored aggregation (NSE session starts 09:15 IST)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta


@dataclass(slots=True)
class Bar:
    t: datetime  # bar START time, IST (naive)
    o: float
    h: float
    l: float  # noqa: E741
    c: float

    @property
    def body(self) -> float:
        return abs(self.c - self.o)

    @property
    def range(self) -> float:
        return self.h - self.l


@dataclass(slots=True)
class DayBar:
    d: date
    o: float
    h: float
    l: float  # noqa: E741
    c: float


def bucket_start(t: datetime, minutes: int) -> datetime:
    """Start of the N-minute bucket containing t, anchored at 09:15."""
    anchor = t.replace(hour=9, minute=15, second=0, microsecond=0)
    k = int((t - anchor).total_seconds() // 60) // minutes
    return anchor + timedelta(minutes=k * minutes)


class Aggregator:
    """Builds N-minute bars from 1-minute bars.

    `add()` returns the bars that completed with this minute (usually 0 or 1).
    A bucket completes on its last minute, or when a minute from a later bucket
    arrives (if minutes are missing).
    """

    def __init__(self, minutes: int) -> None:
        self.minutes = minutes
        self.cur: Bar | None = None

    def add(self, bar: Bar) -> list[Bar]:
        done: list[Bar] = []
        start = bucket_start(bar.t, self.minutes)
        if self.cur is not None and self.cur.t != start:
            done.append(self.cur)
            self.cur = None
        if self.cur is None:
            self.cur = Bar(start, bar.o, bar.h, bar.l, bar.c)
        else:
            self.cur.h = max(self.cur.h, bar.h)
            self.cur.l = min(self.cur.l, bar.l)
            self.cur.c = bar.c
        if bar.t >= start + timedelta(minutes=self.minutes - 1):
            done.append(self.cur)
            self.cur = None
        return done

    def flush(self) -> list[Bar]:
        if self.cur is None:
            return []
        done, self.cur = [self.cur], None
        return done


def daily_bars(minutes: list[Bar]) -> list[DayBar]:
    out: list[DayBar] = []
    for b in minutes:
        d = b.t.date()
        if out and out[-1].d == d:
            day = out[-1]
            day.h = max(day.h, b.h)
            day.l = min(day.l, b.l)
            day.c = b.c
        else:
            out.append(DayBar(d, b.o, b.h, b.l, b.c))
    return out
