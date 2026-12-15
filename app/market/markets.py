"""Markets page data: a sector's stocks, the F&O movers board and headlines (read-only, no orders).

* Sector drill-down: the sector index's constituents from NSE (price, move since the open, where it
  trades in the day's range, value traded, distance from the 52-week high), with breadth inside
  the sector and the sector's headlines.
* F&O movers: every stock in NSE's "Securities in F&O" list. The move since the open is also shown
  in units of the stock's normal daily move (NSE's own daily volatility figure), so a quiet
  stock's 2% counts for more than a volatile one's; those figures are fetched once a week in the
  background, politely, and cached in data/market/daily_vol.json.
Cached 30 s while the market is open, 5 minutes otherwise; the last good data stays on screen
when NSE refuses a request. Display only: nothing here is a trading signal.
"""

from __future__ import annotations

import json
import threading
import time as _time
from datetime import datetime
from pathlib import Path

import numpy as np

from app.dhan.auth import IST
from app.market.context import SECTORS, MarketContext
from app.market.news import MARKET_QUERY, NewsFeed
from app.market.nse import NseClient, NseError

FNO = "SECURITIES IN F&O"
TTL_OPEN, TTL_CLOSED = 30.0, 300.0
VOL_MAX_AGE = 7 * 86400
VOL_PAUSE = 0.35  # seconds between quote calls while warming the volatility cache


class MarketsService:
    def __init__(
        self,
        data_dir: Path,
        context: MarketContext,
        nse: NseClient | None = None,
        news: NewsFeed | None = None,
        enabled: bool = True,
        sleep=_time.sleep,
    ) -> None:
        self.dir = Path(data_dir) / "market"
        self.context = context
        self.nse = nse or context.nse
        self.news = news or NewsFeed(enabled=enabled)
        self.enabled = enabled
        self.sleep = sleep
        self.lock = threading.Lock()
        self._cache: dict[str, tuple[float, list]] = {}
        self._errors: dict[str, str] = {}
        self._vol: dict | None = None
        self._vol_busy = False
        self.sync = False  # tests: warm the volatility cache inline

    # ------------------------------------------------------------ helpers
    def _open(self) -> bool:
        return self.context.calendar.status()["open"]

    def _stocks(self, index: str) -> tuple[list, str]:
        ttl = TTL_OPEN if self._open() else TTL_CLOSED
        with self.lock:
            hit = self._cache.get(index)
            if hit and _time.time() - hit[0] < ttl:
                return hit[1], ""
        if not self.enabled:
            return (hit[1] if hit else []), "NSE lookups are turned off"
        try:
            rows = self.nse.index_stocks(index)
        except NseError as exc:
            return (hit[1] if hit else []), str(exc)
        with self.lock:
            self._cache[index] = (_time.time(), rows)
        return rows, ""

    # -------------------------------------------------------- sector view
    def sector(self, label: str) -> dict:
        match = next(((lab, ix) for lab, ix in SECTORS if lab.lower() == label.lower()), None)
        if match is None:
            raise KeyError(label)
        lab, index = match
        rows, err = self._stocks(index)
        rows = sorted(rows, key=lambda r: -(r["pct"] if r["pct"] is not None else -1e9))
        up = sum(1 for r in rows if (r["pct"] or 0) > 0)
        down = sum(1 for r in rows if (r["pct"] or 0) < 0)
        moves = [r["pct"] for r in rows if r["pct"] is not None]
        ctx = self.context.snapshot_sector(index)
        return {
            "label": lab,
            "index": index,
            "summary": ctx,
            "stocks": rows,
            "inside": {
                "n": len(rows),
                "up": up,
                "down": down,
                "median": round(float(np.median(moves)), 2) if moves else None,
                "near_high": sum(1 for r in rows if (r["from_high52"] or -99) >= -5),
                "value_cr": round(sum(r["value_cr"] or 0 for r in rows), 1),
            },
            "news": self.news.sector(lab),
            "error": err,
        }

    # ----------------------------------------------------------- movers
    def _vol_file(self) -> Path:
        return self.dir / "daily_vol.json"

    def daily_vol(self) -> dict:
        if self._vol is None:
            try:
                self._vol = json.loads(self._vol_file().read_text("utf-8"))
            except (OSError, ValueError):
                self._vol = {"fetched": 0, "vol": {}}
        return self._vol

    def _warm_vol(self, syms: list[str]) -> None:
        vol = dict(self.daily_vol()["vol"])
        try:
            for i, s in enumerate(syms):
                try:
                    v = self.nse.quote(s).get("daily_vol")
                    if v:
                        vol[s] = v
                except NseError:
                    pass
                if i % 20 == 0:
                    with self.lock:
                        self._vol = {
                            "fetched": self.daily_vol()["fetched"],
                            "vol": dict(vol),
                            "progress": f"{i}/{len(syms)}",
                        }
                self.sleep(VOL_PAUSE)
            data = {"fetched": _time.time(), "vol": vol}
            self.dir.mkdir(parents=True, exist_ok=True)
            self._vol_file().write_text(json.dumps(data), encoding="utf-8")
            with self.lock:
                self._vol = data
        finally:
            self._vol_busy = False

    def _ensure_vol(self, syms: list[str]) -> None:
        d = self.daily_vol()
        stale = _time.time() - d.get("fetched", 0) > VOL_MAX_AGE
        missing = [s for s in syms if s not in d["vol"]]
        if not self.enabled or self._vol_busy or not (stale or len(missing) > len(syms) // 4):
            return
        self._vol_busy = True
        todo = syms if stale else missing
        if self.sync:
            self._warm_vol(todo)
        else:
            threading.Thread(target=self._warm_vol, args=(todo,), daemon=True).start()

    def movers(self) -> dict:
        rows, err = self._stocks(FNO)
        self._ensure_vol([r["sym"] for r in rows])
        vol = self.daily_vol()
        for r in rows:
            v = vol["vol"].get(r["sym"])
            r["daily_vol"] = v
            r["norm"] = round(r["from_open"] / v, 2) if v and r["from_open"] is not None else None
        return {
            "stocks": rows,
            "count": len(rows),
            "vol_ready": sum(1 for r in rows if r["norm"] is not None),
            "vol_progress": vol.get("progress") if self._vol_busy else None,
            "error": err,
        }

    def market_news(self, fresh: bool = False) -> dict:
        """Market headlines; ``fresh`` asks Google News again instead of the 15-minute cache."""
        items = self.news.market(fresh=fresh)
        ts = self.news.fetched_at(MARKET_QUERY, 7)
        fetched = datetime.fromtimestamp(ts, IST).strftime("%H:%M:%S") if ts else None
        return {"items": items, "error": self.news.error, "fetched": fetched}
