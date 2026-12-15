"""Key market events for the dashboard: official RBI / Fed dates from events.json, India CPI by
MoSPI's rule and the next Nifty weekly expiry from the trading calendar. Times are IST."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

FILE = Path(__file__).with_name("events.json")
CPI_DAY, CPI_TIME = 12, "16:00"  # MoSPI: the 12th, 4 pm; the next working day after a holiday
EXPIRY_TIME = "15:30"


def _load() -> dict:
    try:
        return json.loads(FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {"events": [], "note": "events.json could not be read", "valid_until": None}


def cpi_releases(calendar, start: date, end: date) -> list[dict]:
    """India CPI releases between ``start`` and ``end`` (each covers the month before)."""
    out = []
    y, m = start.year, start.month
    while date(y, m, 1) <= end:
        d = date(y, m, CPI_DAY)
        # shortcut: NSE trading days stand in for central-government working days
        while not calendar.is_trading_day(d):
            d += timedelta(days=1)
        covered = (date(y, m, 1) - timedelta(days=1)).strftime("%b")
        if start <= d <= end:
            out.append(
                {
                    "date": d.isoformat(),
                    "time": CPI_TIME,
                    "title": f"India CPI inflation ({covered})",
                    "tag": "macro",
                    "source": "https://www.mospi.gov.in/",
                }
            )
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def upcoming(calendar, now: datetime, limit: int = 5, horizon_days: int = 45) -> dict:
    """The next ``limit`` events from ``now`` (IST, naive) within ``horizon_days``."""
    data = _load()
    end = now.date() + timedelta(days=horizon_days)
    rows = list(data.get("events", [])) + cpi_releases(calendar, now.date(), end)
    exp = calendar.expiry("NIFTY", now.date())
    if exp:
        rows.append(
            {
                "date": exp.isoformat(),
                "time": EXPIRY_TIME,
                "title": "Nifty 50 weekly expiry",
                "tag": "expiry",
                "source": "",
            }
        )
    stamp = now.strftime("%Y-%m-%d %H:%M")
    rows = sorted(
        (r for r in rows if f"{r['date']} {r['time']}" >= stamp and r["date"] <= end.isoformat()),
        key=lambda r: (r["date"], r["time"]),
    )
    valid = data.get("valid_until")
    stale = bool(valid) and end.isoformat() > valid
    return {
        "items": rows[:limit],
        "note": data.get("note", ""),
        "stale": stale,
        "valid_until": valid,
    }
