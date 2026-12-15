"""Read-only pull of what Version A needs, into ``data/ict_transfer/``. Safe to re-run any time.

    python -m app.strategy.ict_transfer.collect

Dhan serves minute bars only for contracts that have not expired, so run this at least once
before each expiry (better: daily). Rows merge by timestamp and are never dropped.
Uses the token the app cached; it does not sign in.
"""

from __future__ import annotations

import csv
import json
import sys
import time as _time
from collections.abc import Iterable
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path

from app.config import Config
from app.dhan.auth import TokenManager
from app.dhan.client import DhanAPIError, DhanClient
from app.dhan.contracts import UNDERLYINGS, Contract, parse_futures
from app.dhan.instruments import MASTER_URL, _download
from app.strategy.data import INDIA_VIX, NIFTY, parse_candles

SPOT = {"NIFTY": NIFTY, "BANKNIFTY": ("25", "IDX_I", "INDEX")}
INTRADAY_DAYS = 89  # Dhan allows 90 days a call
DAILY_DAYS = 400
PAUSE_S = 0.25


def read_rows(path: Path) -> list[list[str]]:
    if not path.exists():
        return []
    with path.open(newline="") as fh:
        return list(csv.reader(fh))


def merge_rows(path: Path, rows: Iterable[list]) -> int:
    """Add ``rows`` keyed by their first column (new wins); returns the file's row count."""
    merged = {r[0]: r for r in read_rows(path)}
    merged.update({r[0]: [str(v) for v in r] for r in rows})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="") as fh:
        csv.writer(fh).writerows(merged[k] for k in sorted(merged))
    tmp.replace(path)
    return len(merged)


def _start(path: Path, today: date) -> date:
    """Re-read from the last stored day (it may be partial), within Dhan's 90-day window."""
    rows = read_rows(path)
    oldest = today - timedelta(INTRADAY_DAYS)
    return max(oldest, date.fromisoformat(rows[-1][0][:10])) if rows else oldest


def _minutes(client: DhanClient, path: Path, inst: tuple, today: date, oi: bool) -> int:
    payload = client.intraday(*inst, f"{_start(path, today)} 09:00:00", f"{today} 16:00:00", oi=oi)
    bars = parse_candles(payload)
    held = payload.get("open_interest") or payload.get("oi") or []
    rows = [
        [b.t.isoformat(), b.o, b.h, b.l, b.c] + ([held[k] if k < len(held) else 0] if oi else [])
        for k, b in enumerate(bars)
    ]
    return merge_rows(path, rows)


def _days(client: DhanClient, path: Path, inst: tuple, today: date) -> int:
    payload = client.daily(*inst, str(today - timedelta(DAILY_DAYS)), str(today))
    return merge_rows(
        path, [[b.t.date().isoformat(), b.o, b.h, b.l, b.c] for b in parse_candles(payload)]
    )


def save_contracts(path: Path, contracts: Iterable[Contract]) -> None:
    """Remember each contract's lot and tick: the master forgets it once it expires."""
    known = json.loads(path.read_text("utf-8")) if path.exists() else {}
    known.update({c.key: {**asdict(c), "expiry": c.expiry.isoformat()} for c in contracts})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(known, indent=2), "utf-8")


def collect(
    client: DhanClient,
    folder: Path,
    contracts: list[Contract],
    today: date,
    pause: float = PAUSE_S,
) -> list[str]:
    """Pull futures, spot and daily bars. Returns what failed; one failure stops nothing else."""
    live = [c for c in contracts if c.expiry >= today]
    save_contracts(folder / "contracts.json", live)
    jobs = [
        (c.key, _minutes, folder / "bars" / f"{c.key}.csv", (c.sid, "NSE_FNO", "FUTIDX"), True)
        for c in live
    ]
    for u in UNDERLYINGS:
        jobs.append((f"{u} spot", _minutes, folder / "bars" / f"{u}_SPOT.csv", SPOT[u], False))
        jobs.append((f"{u} daily", _days, folder / "daily" / f"{u}.csv", SPOT[u], None))
    jobs.append(("India VIX daily", _days, folder / "daily" / "INDIAVIX.csv", INDIA_VIX, None))
    failed = []
    for name, fetch, path, inst, oi in jobs:
        try:
            extra = {} if oi is None else {"oi": oi}
            print(f"{name}: {fetch(client, path, inst, today, **extra)} rows")
        except DhanAPIError as exc:
            failed.append(f"{name}: {exc}")
        _time.sleep(pause)
    return failed


def main() -> int:
    session = TokenManager(Config.TOKEN_FILE).load()
    if session is None:
        print("No valid Dhan token. Sign in through the app, then run this again.")
        return 1
    contracts = parse_futures(_download(MASTER_URL, 120))
    if not contracts:
        print("No NIFTY / BANKNIFTY futures found in Dhan's instrument list.")
        return 1
    client = DhanClient(session, base_url=Config.DHAN_API_BASE_URL, timeout=60)
    failed = collect(client, Config.DATA_DIR / "ict_transfer", contracts, date.today())
    for line in failed:
        print("FAILED", line)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
