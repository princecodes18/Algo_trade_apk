"""Historical minute data from Dhan with a month-by-month CSV cache."""

from __future__ import annotations

import csv
import time as _time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from app.dhan.auth import IST
from app.dhan.client import DhanClient
from app.strategy.bars import Bar

NIFTY = ("13", "IDX_I", "INDEX")
INDIA_VIX = ("21", "IDX_I", "INDEX")
MIN_BARS_PER_SESSION = 200  # drops special sessions (e.g. Muhurat trading)


def _month_starts(start: date, end: date):
    d = start.replace(day=1)
    while d <= end:
        yield d
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def _month_end(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def parse_candles(payload: dict) -> list[Bar]:
    out: list[Bar] = []
    ts = payload.get("timestamp") or []
    for k, epoch in enumerate(ts):
        t = datetime.fromtimestamp(int(epoch), IST).replace(tzinfo=None)
        out.append(
            Bar(
                t,
                float(payload["open"][k]),
                float(payload["high"][k]),
                float(payload["low"][k]),
                float(payload["close"][k]),
            )
        )
    return out


def clean_session_bars(bars: list[Bar], min_bars: int = MIN_BARS_PER_SESSION) -> list[Bar]:
    """Keep 09:15-15:29 regular-session minutes, sorted, de-duplicated, full sessions only."""
    seen: dict[datetime, Bar] = {}
    for b in bars:
        hm = b.t.hour * 60 + b.t.minute
        if 9 * 60 + 15 <= hm <= 15 * 60 + 29:
            seen[b.t] = b
    ordered = [seen[t] for t in sorted(seen)]
    per_day: dict[date, int] = {}
    for b in ordered:
        per_day[b.t.date()] = per_day.get(b.t.date(), 0) + 1
    return [b for b in ordered if per_day[b.t.date()] >= min_bars]


class MarketData:
    def __init__(self, client: DhanClient, cache_dir: Path, pause: float = 0.25) -> None:
        self.client = client
        self.cache_dir = Path(cache_dir)
        self.pause = pause

    def minutes(
        self,
        instrument: tuple[str, str, str],
        start: date,
        end: date,
        progress: Callable[[str], None] | None = None,
    ) -> list[Bar]:
        sid, seg, inst = instrument
        folder = self.cache_dir / f"{seg}-{sid}"
        folder.mkdir(parents=True, exist_ok=True)
        today = datetime.now(IST).date()
        bars: list[Bar] = []
        for m0 in _month_starts(start, end):
            m1 = _month_end(m0)
            path = folder / f"{m0:%Y-%m}.csv"
            complete = m1 < today
            if complete and path.exists():
                bars += self._read(path)
                continue
            if progress:
                progress(f"Downloading {seg}:{sid} {m0:%b %Y}")
            payload = self.client.intraday(
                sid, seg, inst, f"{m0:%Y-%m-%d} 09:00:00", f"{min(m1, today):%Y-%m-%d} 16:00:00"
            )
            got = parse_candles(payload)
            if complete:
                self._write(path, got)
            bars += got
            _time.sleep(self.pause)
        bars = [b for b in bars if start <= b.t.date() <= end]
        return clean_session_bars(bars)

    @staticmethod
    def _read(path: Path) -> list[Bar]:
        with path.open(newline="") as fh:
            return [
                Bar(
                    datetime.fromisoformat(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])
                )
                for r in csv.reader(fh)
            ]

    @staticmethod
    def _write(path: Path, bars: list[Bar]) -> None:
        with path.open("w", newline="") as fh:
            w = csv.writer(fh)
            for b in bars:
                w.writerow([b.t.isoformat(), b.o, b.h, b.l, b.c])
