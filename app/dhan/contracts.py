"""NSE index-futures contract data: expiry, lot, tick and the contract to trade (N-R12, N-R22).

Live values come from Dhan's instrument list. The effective-dated tables below only rebuild
history (INDIAN_FNO_ADAPTATION §4) and raise for periods that are not documented.
"""

from __future__ import annotations

import csv
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta

UNDERLYINGS = ("NIFTY", "BANKNIFTY")
# by the contract's own expiry date
LOT_HISTORY = {
    "NIFTY": [(date(2025, 1, 1), 75), (date(2026, 1, 1), 65)],
    "BANKNIFTY": [(date(2026, 1, 1), 30)],
}
ROLL_SESSIONS = 2  # A-N06: switch at T-2 if open interest has not moved first
MONTH_DAYS = 35  # the longest gap between two monthly expiries


@dataclass(frozen=True)
class Contract:
    underlying: str
    sid: str
    expiry: date
    lot: int
    tick: float

    @property
    def key(self) -> str:
        return f"{self.underlying}_{self.expiry.isoformat()}"


def parse_futures(lines: Iterable[str]) -> list[Contract]:
    """Index futures of ``UNDERLYINGS`` from Dhan's compact scrip-master CSV."""
    out: list[Contract] = []
    for row in csv.DictReader(lines):
        if row.get("SEM_EXM_EXCH_ID") != "NSE" or row.get("SEM_INSTRUMENT_NAME") != "FUTIDX":
            continue
        name = (row.get("SEM_TRADING_SYMBOL") or "").split("-")[0]
        sid = (row.get("SEM_SMST_SECURITY_ID") or "").strip()
        if name not in UNDERLYINGS or not sid.isdigit():
            continue
        try:
            expiry = date.fromisoformat((row.get("SEM_EXPIRY_DATE") or "")[:10])
            lot = int(float(row["SEM_LOT_UNITS"]))
            tick = float(row["SEM_TICK_SIZE"])
        except (KeyError, ValueError, TypeError):
            continue
        if tick >= 1:  # Dhan lists NSE ticks in paise
            tick /= 100
        if lot > 0 and tick > 0:
            out.append(Contract(name, sid, expiry, lot, tick))
    return sorted(out, key=lambda c: (c.underlying, c.expiry))


def lot_size(underlying: str, expiry: date) -> int:
    rows = [lot for start, lot in LOT_HISTORY.get(underlying, []) if expiry >= start]
    if not rows:
        raise LookupError(f"no documented lot size for {underlying} expiring {expiry}")
    return rows[-1]


def weekly_expiry_weekday(expiry: date) -> int:
    """NIFTY weekly expiry weekday (Mon=0): Thursday before September 2025, then Tuesday."""
    return 3 if expiry < date(2025, 9, 1) else 1


def near_month(
    contracts: Iterable[Contract],
    d: date,
    prev_oi: dict[date, float],
    is_trading_day: Callable[[date], bool],
) -> Contract | None:
    """The contract to trade on ``d``. ``prev_oi``: previous close's open interest by expiry."""
    live = sorted((c for c in contracts if c.expiry >= d), key=lambda c: c.expiry)
    # nothing expiring within a month means the real near month was never collected
    if not live or (live[0].expiry - d).days > MONTH_DAYS:
        return None
    if len(live) < 2:
        return live[0]
    near, nxt = live[0], live[1]
    if prev_oi.get(nxt.expiry, 0) > prev_oi.get(near.expiry, 0):
        return nxt
    left = sum(is_trading_day(d + timedelta(k)) for k in range(1, (near.expiry - d).days + 1))
    return nxt if left <= ROLL_SESSIONS else near
