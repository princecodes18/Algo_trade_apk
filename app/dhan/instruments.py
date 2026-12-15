"""NSE stock symbol -> Dhan security ID, from Dhan's official instrument list.

Dhan's charts and feed take a numeric security ID, not a symbol. The list is Dhan's
"scrip master" CSV (every exchange and contract). It is read as a stream and only the NSE
cash-market equities are kept (about 2,500 rows, a small JSON file in data/market/). The
copy is refreshed once a week; when a refresh fails the last good copy keeps working.
"""

from __future__ import annotations

import csv
import json
import re
import threading
import time as _time
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path

import requests

MASTER_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"
REFRESH_S = 7 * 86400
RETRY_S = 3600  # after a failed download, wait this long before trying again
SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9&\-]{0,19}$")  # NSE symbols: M&M, BAJAJ-AUTO, 3MINDIA
SERIES_RANK = {"EQ": 0, "BE": 1, "BZ": 2}  # prefer the normal rolling-settlement series


class InstrumentError(Exception):
    pass


def valid_symbol(symbol: str) -> bool:
    return bool(SYMBOL_RE.match(symbol or ""))


def parse_master(lines: Iterable[str]) -> dict[str, dict]:
    """NSE equities from the compact scrip-master CSV: {symbol: {"sid", "name"}}."""
    out: dict[str, dict] = {}
    rank: dict[str, int] = {}
    for row in csv.DictReader(lines):
        if (row.get("SEM_EXM_EXCH_ID") or "").strip() != "NSE":
            continue
        if (row.get("SEM_INSTRUMENT_NAME") or "").strip() != "EQUITY":
            continue
        sym = (row.get("SEM_TRADING_SYMBOL") or "").strip().upper()
        sid = (row.get("SEM_SMST_SECURITY_ID") or "").strip()
        if not valid_symbol(sym) or not sid.isdigit():
            continue
        series = (row.get("SEM_SERIES") or "EQ").strip().upper()
        r = SERIES_RANK.get(series, 9)
        if sym in out and rank[sym] <= r:
            continue
        name = (row.get("SM_SYMBOL_NAME") or row.get("SEM_CUSTOM_SYMBOL") or "").strip()
        out[sym], rank[sym] = {"sid": sid, "name": name}, r
    return out


def _download(url: str, timeout: float) -> Iterable[str]:
    r = requests.get(url, stream=True, timeout=timeout)
    r.raise_for_status()
    r.encoding = r.encoding or "utf-8"
    return r.iter_lines(decode_unicode=True)


class StockMaster:
    """Resolves NSE stock symbols to Dhan chart instruments ``(sid, "NSE_EQ", "EQUITY")``."""

    def __init__(
        self,
        data_dir: Path,
        url: str = MASTER_URL,
        enabled: bool = True,
        fetch: Callable[[str, float], Iterable[str]] = _download,
        timeout: float = 120,
    ) -> None:
        self.path = Path(data_dir) / "market" / "dhan_nse_equity.json"
        self.url = url
        self.enabled = enabled
        self.fetch = fetch
        self.timeout = timeout
        self.lock = threading.Lock()
        self._rows: dict[str, dict] | None = None
        self._fetched = 0.0
        self._failed_at = 0.0
        self.error = ""

    def resolve(self, symbol: str) -> tuple[str, str, str] | None:
        row = self.lookup(symbol)
        return (row["sid"], "NSE_EQ", "EQUITY") if row else None

    def lookup(self, symbol: str) -> dict | None:
        symbol = (symbol or "").strip().upper()
        if not valid_symbol(symbol):
            return None
        return self.rows().get(symbol)

    def search(self, q: str, limit: int = 12) -> list[dict]:
        """Stocks whose symbol starts with ``q``, then those whose name contains it."""
        q = (q or "").strip().upper()
        if not q:
            return []
        rows = self.rows()
        starts = sorted(s for s in rows if s.startswith(q))
        if q in rows:  # an exact symbol first
            starts.remove(q)
            starts.insert(0, q)
        named = sorted(s for s, r in rows.items() if s not in starts and q in r["name"].upper())
        return [{"sym": s, "name": rows[s]["name"]} for s in (starts + named)[:limit]]

    def rows(self) -> dict[str, dict]:
        with self.lock:
            if self._rows is None:
                self._read_file()
            stale = _time.time() - self._fetched > REFRESH_S
            may_retry = _time.time() - self._failed_at > RETRY_S
            if (self._rows is None or stale) and self.enabled and may_retry:
                self._refresh()
            if self._rows is None:
                raise InstrumentError(
                    self.error or "Dhan's instrument list is not available (lookups are off)"
                )
            return self._rows

    def _read_file(self) -> None:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            self._rows, self._fetched = d["rows"], float(d["fetched"])
        except (OSError, ValueError, KeyError, TypeError):
            self._rows, self._fetched = None, 0.0

    def _refresh(self) -> None:
        try:
            rows = parse_master(self.fetch(self.url, self.timeout))
            if len(rows) < 500:  # a truncated or changed file: keep what we have
                raise InstrumentError(f"only {len(rows)} NSE stocks found in the file")
        except (requests.RequestException, InstrumentError, csv.Error, UnicodeError) as exc:
            self._failed_at = _time.time()
            self.error = f"Could not load Dhan's instrument list: {exc}"[:300]
            return
        self._rows, self._fetched, self.error = rows, _time.time(), ""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {"fetched": self._fetched, "saved": datetime.now().isoformat(), "rows": rows}
            ),
            encoding="utf-8",
        )
        tmp.replace(self.path)
