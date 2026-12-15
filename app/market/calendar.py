"""NSE trading calendar: holidays from NSE's own list (cached a week), market status and expiries.

Expiry weekdays follow the exchange rules in force since September 2025 and must be re-checked when
NSE / BSE change them: Nifty weekly on Tuesday, Bank Nifty monthly on the last Tuesday, Sensex
weekly on Thursday. A holiday moves an expiry to the previous trading day.
"""

from __future__ import annotations

import json
import time as _time
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from pathlib import Path

from app.dhan.auth import IST
from app.market import events as key_events
from app.market.nse import NseClient, NseError

PRE_OPEN, OPEN, CLOSE = time(9, 0), time(9, 15), time(15, 30)
REFRESH_SECONDS = 7 * 86400
EXPIRY_RULES = {  # weekday (Mon=0) and whether only the month's last such day counts
    "NIFTY": (1, False),
    "BANKNIFTY": (1, True),
    "SENSEX": (3, False),
}
EXPIRY_NOTE = (
    "Nifty weekly Tuesday, Bank Nifty last Tuesday of the month, Sensex weekly Thursday; "
    "moved earlier for holidays. Verify on the exchange if the rules change."
)


def ist_now() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


SESSIONS_FILE = Path(__file__).with_name("sessions.json")


def session_rules(d: date) -> dict:
    """The exchange timings in force on ``d``, and whether it is a special session."""
    data = json.loads(SESSIONS_FILE.read_text("utf-8"))
    row = [r for r in data["regimes"] if r["from"] <= d.isoformat()][-1]
    return {
        **row,
        "cash_close": time.fromisoformat(row["cash_close"]),
        "fo_close": time.fromisoformat(row["fo_close"]),
        "special": data["special"].get(d.isoformat()),
    }


class TradingCalendar:
    def __init__(
        self,
        data_dir: Path,
        nse: NseClient | None = None,
        clock: Callable[[], datetime] = ist_now,
        enabled: bool = True,
    ) -> None:
        self.file = Path(data_dir) / "market" / "holidays.json"
        self.nse = nse or NseClient()
        self.clock = clock
        self.enabled = enabled
        self._mem: dict | None = None
        self.error = ""

    # ------------------------------------------------------------ holidays
    def _load_file(self) -> dict | None:
        try:
            return json.loads(self.file.read_text("utf-8"))
        except (OSError, ValueError):
            return None

    def _data(self) -> dict:
        if self._mem and _time.time() - self._mem.get("fetched", 0) < REFRESH_SECONDS:
            return self._mem
        saved = self._load_file()
        if saved and _time.time() - saved.get("fetched", 0) < REFRESH_SECONDS:
            self._mem = saved
            return saved
        if self.enabled:
            try:
                rows = self.nse.holidays()
                data = {"fetched": _time.time(), "holidays": rows}
                self.file.parent.mkdir(parents=True, exist_ok=True)
                self.file.write_text(json.dumps(data), encoding="utf-8")
                self._mem, self.error = data, ""
                return data
            except NseError as exc:
                self.error = f"holiday list: {exc}"
        self._mem = saved or {"fetched": 0, "holidays": []}
        return self._mem

    def holidays(self) -> dict[date, str]:
        return {date.fromisoformat(h["date"]): h["name"] for h in self._data()["holidays"]}

    def source(self) -> str:
        d = self._data()
        if not d["holidays"]:
            return "holiday list unavailable: weekends only"
        when = datetime.fromtimestamp(d["fetched"]).strftime("%d %b %Y") if d["fetched"] else "?"
        return f"NSE holiday list (fetched {when})"

    # -------------------------------------------------------------- days
    def is_trading_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays()

    def next_trading_day(self, d: date, include: bool = False) -> date:
        x = d if include else d + timedelta(days=1)
        while not self.is_trading_day(x):
            x += timedelta(days=1)
        return x

    def previous_trading_day(self, d: date, include: bool = False) -> date:
        x = d if include else d - timedelta(days=1)
        while not self.is_trading_day(x):
            x -= timedelta(days=1)
        return x

    def last_closed_session(self, now: datetime | None = None) -> date:
        """The latest session whose 15:30 close has passed."""
        now = now or self.clock()
        today = now.date()
        if self.is_trading_day(today) and now.time() >= CLOSE:
            return today
        return self.previous_trading_day(today)

    def status(self, now: datetime | None = None) -> dict:
        now = now or self.clock()
        d, t = now.date(), now.time()
        hol = self.holidays().get(d)
        if d.weekday() >= 5:
            state, label = "closed", "Closed (weekend)"
        elif hol:
            state, label = "holiday", f"Closed: {hol}"
        elif t < PRE_OPEN:
            state, label = "closed", "Closed: opens 09:15"
        elif t < OPEN:
            state, label = "pre-open", "Pre-open (09:00-09:15)"
        elif t < CLOSE:
            state, label = "open", "Open"
        else:
            state, label = "closed", "Closed for the day"
        if state == "open":
            nxt = None
        elif self.is_trading_day(d) and t < OPEN:  # later today
            nxt = d
        else:
            nxt = self.next_trading_day(d)
        return {
            "state": state,
            "label": label,
            "open": state == "open",
            "next_session": nxt.isoformat() if nxt else None,
        }

    # ------------------------------------------------------------ expiries
    def expiry(self, key: str, today: date | None = None) -> date | None:
        """The next expiry of ``key`` on or after ``today`` (moved earlier for holidays)."""
        today = today or self.clock().date()
        weekday, monthly = EXPIRY_RULES[key]
        for k in range(0, 70):
            x = today + timedelta(days=k)
            if x.weekday() != weekday:
                continue
            if monthly and (x + timedelta(days=7)).month == x.month:
                continue
            e = x
            while not self.is_trading_day(e):
                e -= timedelta(days=1)
            if e >= today:
                return e
        return None

    def upcoming_holidays(self, n: int = 3, today: date | None = None) -> list[dict]:
        today = today or self.clock().date()
        rows = [
            {"date": d.isoformat(), "day": d.strftime("%a"), "name": name}
            for d, name in sorted(self.holidays().items())
            if d >= today and d.weekday() < 5
        ]
        return rows[:n]

    def summary(self, now: datetime | None = None) -> dict:
        now = now or self.clock()
        return {
            **self.status(now),
            "expiries": {
                k: (e.isoformat() if (e := self.expiry(k, now.date())) else None)
                for k in EXPIRY_RULES
            },
            "expiry_note": EXPIRY_NOTE,
            "holidays": self.upcoming_holidays(3, now.date()),
            "events": key_events.upcoming(self, now),
            "source": self.source(),
            "error": self.error,
        }
