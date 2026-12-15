"""The "since the open" view: every F&O stock's move from today's open, minute by minute.

Read-only display data from NSE's public pages, no orders and no signals.

* Backfill: NSE's quote chart gives each stock's minute prices for the session so far, so the
  paths start at 09:15 even when the app starts later. The ~220 stocks are fetched one at a time
  in a background thread with a pause between calls (several minutes in all; the lines
  appear as they arrive, most-traded stocks first).
* Live: while the market is open, every call adds the current minute from the F&O price list
  the Markets page already loads (cached 30 s), so NSE sees no extra traffic. If the app was not
  asked for a while (a gap of more than GAP_S), the backfill runs again to fill the hole.
* After the close one last backfill completes the day. Each session is kept in
  data/market/since_open/<date>.json (the last KEEP_DAYS sessions), so a day can be looked at again.

Moves are measured from the stock's official open price (NSE's "open"), so the first point is
not always 0: it is the close of the 09:15 minute.
"""

from __future__ import annotations

import json
import threading
import time as _time
from datetime import UTC, date, datetime, time
from pathlib import Path

from app.market.calendar import TradingCalendar, ist_now
from app.market.nse import NseClient, NseError

FNO = "SECURITIES IN F&O"
INDEX = "NIFTY 50"
PAUSE = 0.35  # seconds between NSE chart calls during a backfill
GAP_S = 5 * 60  # refill when the last recorded minute is older than this
REFILL_EVERY = 10 * 60  # but never start backfills closer together than this
KEEP_DAYS = 10
NO_RECORD = "No record for that day"
# From 15:20 F&O stocks are in NSE's closing auction: their prices are indicative, so live
# points stop there and the backfill after the close adds the official 15:30 close.
AUCTION = time(15, 20)
MERGE_EVERY = 20  # stocks per partial save during a backfill


def _epoch(d: date, t: time) -> int:
    """IST wall-clock time as epoch seconds (the convention the app's charts use)."""
    return int(datetime.combine(d, t, tzinfo=UTC).timestamp())


class SinceOpen:
    def __init__(
        self,
        data_dir: Path,
        markets,  # MarketsService: the F&O price list and the daily-volatility figures
        nse: NseClient | None = None,
        calendar: TradingCalendar | None = None,
        enabled: bool = True,
        clock=ist_now,
        sleep=_time.sleep,
    ) -> None:
        self.dir = Path(data_dir) / "market" / "since_open"
        self.markets = markets
        self.nse = nse or markets.nse
        self.calendar = calendar or markets.context.calendar
        self.enabled = enabled
        self.clock = clock
        self.sleep = sleep
        self.lock = threading.RLock()  # the inline (test) backfill merges while feed holds it
        self.day: dict | None = None
        self.busy = False
        self.progress = (0, 0)
        self.error = ""
        self._saved_t = 0
        self.sync = False  # tests: run the backfill inline

    # ------------------------------------------------------------ storage
    def _file(self, session: str) -> Path:
        return self.dir / f"{session}.json"

    @staticmethod
    def _blank(session: str) -> dict:
        return {
            "session": session,
            "open": {},
            "names": {},
            "paths": {},
            "nifty_open": None,
            "nifty": {},
            "filled_at": 0,
            "complete": False,
            "rev": 0,
        }

    def _load(self, session: str) -> dict:
        if self.day and self.day["session"] == session:
            return self.day
        try:
            d = json.loads(self._file(session).read_text("utf-8"))
            if d.get("session") != session:
                raise ValueError
            d["paths"] = {s: {int(t): p for t, p in pts.items()} for s, pts in d["paths"].items()}
            d["nifty"] = {int(t): p for t, p in d["nifty"].items()}
        except (OSError, ValueError, KeyError, AttributeError):
            d = self._blank(session)
        self.day = d
        return d

    def _save(self, d: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self._file(d["session"]).with_suffix(".tmp")
        tmp.write_text(json.dumps(d, separators=(",", ":")), encoding="utf-8")
        tmp.replace(self._file(d["session"]))
        for old in sorted(self.dir.glob("*.json"))[:-KEEP_DAYS]:
            old.unlink(missing_ok=True)

    def sessions(self) -> list[str]:
        return sorted((p.stem for p in self.dir.glob("*.json")), reverse=True)

    # ----------------------------------------------------------- backfill
    def _merge(
        self, session: str, got: dict[str, list], nifty: list, done: bool, final: bool
    ) -> None:
        with self.lock:
            d = self._load(session)
            for s, pts in got.items():
                d["paths"].setdefault(s, {}).update({int(t): p for t, p in pts})
            d["nifty"].update({int(t): p for t, p in nifty})
            if done:
                d["filled_at"] = _time.time()
                d["complete"] = final and bool(d["paths"])
            d["rev"] += 1
            self._save(d)

    def _backfill(self, session: str, syms: list[str], final: bool) -> None:
        got: dict[str, list] = {}
        nifty: list = []
        err, n_ok = "", 0
        try:
            try:
                day, pts = self.nse.minute_prices(INDEX, index=True)
                if day == session:
                    nifty = pts
            except NseError as exc:
                err = str(exc)
            for i, s in enumerate(syms):
                self.progress = (i, len(syms))
                try:
                    day, pts = self.nse.minute_prices(s)
                    if day == session and pts:
                        got[s] = pts
                        n_ok += 1
                except NseError as exc:
                    err = str(exc)
                if len(got) >= MERGE_EVERY:  # show the lines as they arrive
                    self._merge(session, got, nifty, False, final)
                    got, nifty = {}, []
                self.sleep(PAUSE)
            self._merge(session, got, nifty, True, final)
            self.error = "" if n_ok else (err or "NSE returned no minute prices")
        finally:
            self.progress = (0, 0)
            self.busy = False

    def _maybe_backfill(self, d: dict, syms: list[str], live: bool, now_t: int, last: int) -> None:
        if not self.enabled or self.busy or d["complete"] or not syms:
            return
        recent = _time.time() - d["filled_at"] < REFILL_EVERY
        if d["filled_at"] and (recent or (live and now_t - last <= GAP_S)):
            return
        self.busy = True
        args = (d["session"], syms, not live)
        if self.sync:
            self._backfill(*args)
        else:
            threading.Thread(target=self._backfill, args=args, daemon=True).start()

    # --------------------------------------------------------------- feed
    def _session(self) -> tuple[str, bool]:
        now = self.clock()
        if self.calendar.status(now)["open"]:
            return now.date().isoformat(), True
        return self.calendar.last_closed_session(now).isoformat(), False

    def feed(self, since: int = 0, session: str | None = None) -> dict:
        today, live = self._session()
        archived = session not in (None, today)
        session = session if archived else today
        now = self.clock()
        now_t = _epoch(now.date(), now.time().replace(second=0, microsecond=0))
        rows, err, nifty_row = [], "", {}
        if not archived:
            rows, err = self.markets._stocks(FNO)
            # Nifty's official open. Outside pre-open NSE's index list still describes the last
            # session, so a day recorded after the close can take its open from there too.
            if self.calendar.status(now)["state"] != "pre-open":
                nifty_row = self._index_row(live)
        with self.lock:
            d = self._read_archived(session) if archived else self._load(session)
            if d is None:
                return {"session": session, "error": NO_RECORD, "series": []}
            if archived:
                return self._payload(d, since, False, "")
            last = max((max(p) for p in d["paths"].values() if p), default=0)
            trading = live and now.time() < AUCTION
            changed = False
            for r in rows:
                if r.get("open") and r["sym"] not in d["open"]:
                    d["open"][r["sym"]] = r["open"]
                    d["names"][r["sym"]] = r.get("name") or r["sym"]
                    changed = True
                if trading and r.get("ltp") and r.get("open"):
                    d["paths"].setdefault(r["sym"], {})[now_t] = r["ltp"]
            if nifty_row.get("open") and (live or not d["nifty_open"]):
                d["nifty_open"] = nifty_row["open"]
                changed = True
            if live and nifty_row.get("last"):
                d["nifty"][now_t] = nifty_row["last"]
            if live and rows and now_t - self._saved_t >= 60:
                self._saved_t = now_t
                changed = True
            if changed:
                self._save(d)
            by_value = sorted(rows, key=lambda r: -(r.get("value_cr") or 0))
            syms = [r["sym"] for r in by_value if r["sym"] in d["open"]]
            syms += sorted(set(d["open"]) - set(syms))
            self._maybe_backfill(d, syms, live, now_t, last)
            return self._payload(d, since, live, err)

    def _index_row(self, live: bool) -> dict:
        ix = self.markets.context.indices(live) or {}
        return (ix.get("indices") or {}).get(INDEX) or {}

    def _read_archived(self, session: str) -> dict | None:
        try:
            date.fromisoformat(session)
        except ValueError:
            return None
        if not self._file(session).exists():
            return None
        keep = self.day
        try:
            self.day = None
            return self._load(session)
        finally:
            self.day = keep

    def _payload(self, d: dict, since: int, live: bool, err: str) -> dict:
        vol = self.markets.daily_vol()["vol"]
        series = []
        for s, path in d["paths"].items():
            o = d["open"].get(s)
            if not o or not path:
                continue
            ts = sorted(path)
            last = round((path[ts[-1]] / o - 1) * 100, 2)
            series.append(
                {
                    "sym": s,
                    "name": d["names"].get(s, s),
                    "pct": last,
                    "vol": vol.get(s),
                    "points": [[t, round((path[t] / o - 1) * 100, 2)] for t in ts if t > since],
                }
            )
        series.sort(key=lambda x: -x["pct"])
        n_open = d["nifty_open"] or (d["nifty"][min(d["nifty"])] if d["nifty"] else None)
        nifty = (
            [
                [t, round((d["nifty"][t] / n_open - 1) * 100, 2)]
                for t in sorted(d["nifty"])
                if t > since
            ]
            if n_open
            else []
        )
        all_t = [t for p in d["paths"].values() for t in p]
        done, total = self.progress
        return {
            "session": d["session"],
            "live": live,
            "t_open": _epoch(date.fromisoformat(d["session"]), time(9, 15)),
            "t_close": _epoch(date.fromisoformat(d["session"]), time(15, 30)),
            "last_t": max(all_t) if all_t else None,
            "rev": d["rev"],
            "series": series,
            "nifty": nifty,
            "backfill": {"running": self.busy, "done": done, "total": total},
            "sessions": self.sessions(),
            "error": err or self.error,
        }
