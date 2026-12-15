"""Market context for the dashboard: sectors against Nifty, breadth, India VIX, the trading calendar
and the daily regime. Display only: nothing here is a trading signal or changes any strategy.

* Sectors, breadth and VIX: NSE's all-indices feed (one call, cached 15 s while the market is open,
  5 minutes otherwise). "Since the open" ranks each sector by its open against the previous close
  and compares that with its rank now, so no intraday history has to be stored.
* Regime: from Dhan's 1-minute candles (the same cache the ICT chart uses), aggregated to daily
  bars and read at the last completed session's close: Nifty trend (EMA 20/50), how trending it
  is (10-day efficiency ratio), its volatility (ATR(14) percentile over a year) and India VIX.
  The thresholds that turn numbers into words are descriptive choices, not tested rules.
"""

from __future__ import annotations

import threading
import time as _time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from app.dhan.client import DhanAPIError
from app.formatting import format_when
from app.market.calendar import TradingCalendar, ist_now
from app.market.nse import NseClient, NseError
from app.strategy.bars import daily_bars
from app.strategy.data import INDIA_VIX, NIFTY, MarketData

# (label, NSE index name): the sector and theme indices shown against Nifty
SECTORS: list[tuple[str, str]] = [
    ("Bank", "NIFTY BANK"),
    ("Private Bank", "NIFTY PRIVATE BANK"),
    ("PSU Bank", "NIFTY PSU BANK"),
    ("Fin Services", "NIFTY FINANCIAL SERVICES"),
    ("Cap Markets", "NIFTY CAPITAL MARKETS"),
    ("IT", "NIFTY IT"),
    ("Auto", "NIFTY AUTO"),
    ("Pharma", "NIFTY PHARMA"),
    ("Healthcare", "NIFTY HEALTHCARE INDEX"),
    ("FMCG", "NIFTY FMCG"),
    ("Cons Durables", "NIFTY CONSUMER DURABLES"),
    ("Metal", "NIFTY METAL"),
    ("Realty", "NIFTY REALTY"),
    ("Energy", "NIFTY ENERGY"),
    ("Oil & Gas", "NIFTY OIL & GAS"),
    ("Infra", "NIFTY INFRASTRUCTURE"),
    ("Media", "NIFTY MEDIA"),
    ("Chemicals", "NIFTY CHEMICALS"),
    ("Cement", "NIFTY CEMENT"),
    ("Defence", "NIFTY INDIA DEFENCE"),
    ("Tourism", "NIFTY INDIA TOURISM"),
    ("Railways PSU", "NIFTY INDIA RAILWAYS PSU"),
]
BREADTH_INDEX = "NIFTY 500"
BROAD = [
    ("Nifty 50", "NIFTY 50"),
    ("Bank Nifty", "NIFTY BANK"),
    ("Midcap 150", "NIFTY MIDCAP 150"),
    ("Smallcap 250", "NIFTY SMALLCAP 250"),
]
TTL_OPEN, TTL_CLOSED = 15.0, 300.0
REGIME_DAYS = 400  # calendar days of history for the regime (about 270 sessions)


def _r(x, n=2):
    return (
        None if x is None or (isinstance(x, float) and not np.isfinite(x)) else round(float(x), n)
    )


class MarketContext:
    def __init__(
        self,
        data_dir: Path,
        nse: NseClient | None = None,
        calendar: TradingCalendar | None = None,
        clock: Callable[[], datetime] = ist_now,
        enabled: bool = True,
    ) -> None:
        self.cache_dir = Path(data_dir) / "cache"
        self.nse = nse or NseClient()
        self.enabled = enabled
        self.calendar = calendar or TradingCalendar(data_dir, self.nse, clock, enabled)
        self.clock = clock
        self.lock = threading.Lock()
        self._idx: tuple[float, dict] | None = None
        self._idx_error = ""
        self._regime: tuple[tuple, dict] | None = None
        self._regime_busy = False
        self.sync = False  # tests: compute the regime inline

    # -------------------------------------------------------------- indices
    def indices(self, market_open: bool) -> dict | None:
        ttl = TTL_OPEN if market_open else TTL_CLOSED
        with self.lock:
            if self._idx and _time.time() - self._idx[0] < ttl:
                return self._idx[1]
        if not self.enabled:
            self._idx_error = "NSE lookups are turned off"
            return self._idx[1] if self._idx else None
        try:
            d = self.nse.all_indices()
            with self.lock:
                self._idx, self._idx_error = (_time.time(), d), ""
            return d
        except NseError as exc:
            self._idx_error = str(exc)
            return self._idx[1] if self._idx else None  # keep showing the last good data

    @staticmethod
    def sectors(ix: dict) -> list[dict]:
        nifty = (ix.get("NIFTY 50") or {}).get("pct")
        rows = []
        for label, name in SECTORS:
            r = ix.get(name)
            if not r or r.get("pct") is None:
                continue
            open_pct = (
                (r["open"] / r["prev"] - 1) * 100 if r.get("open") and r.get("prev") else None
            )
            rows.append(
                {
                    "label": label,
                    "index": name,
                    "last": r.get("last"),
                    "pct": _r(r["pct"]),
                    "vs_nifty": _r(r["pct"] - nifty) if nifty is not None else None,
                    "w1": _r(r.get("w1")),
                    "m1": _r(r.get("m1")),
                    "pe": _r(r.get("pe"), 1),
                    "adv": int(r["adv"]) if r.get("adv") is not None else None,
                    "dec": int(r["dec"]) if r.get("dec") is not None else None,
                    "open_pct": _r(open_pct),
                }
            )
        by_now = sorted(rows, key=lambda x: -x["pct"])
        for k, x in enumerate(by_now):
            x["rank"] = k + 1
        with_open = [x for x in rows if x["open_pct"] is not None]
        for k, x in enumerate(sorted(with_open, key=lambda x: -x["open_pct"])):
            x["rank_open"] = k + 1
            x["climb"] = x["rank_open"] - x["rank"]  # > 0: moved up the table since the open
        return by_now

    @staticmethod
    def broad(ix: dict) -> dict:
        out = {}
        for label, name in BROAD:
            r = ix.get(name)
            if r:
                out[label] = {
                    "last": r.get("last"),
                    "pct": _r(r.get("pct")),
                    "w1": _r(r.get("w1")),
                    "m1": _r(r.get("m1")),
                    "pe": _r(r.get("pe"), 1),
                }
        b = ix.get(BREADTH_INDEX) or {}
        adv, dec, unch = b.get("adv"), b.get("dec"), b.get("unch")
        breadth = None
        if adv is not None and dec is not None:
            breadth = {
                "index": BREADTH_INDEX,
                "adv": int(adv),
                "dec": int(dec),
                "unch": int(unch or 0),
                "ratio": _r(adv / dec) if dec else None,
            }
        v = ix.get("INDIA VIX") or {}
        vix = {"last": v.get("last"), "pct": _r(v.get("pct")), "w1": _r(v.get("w1"))} if v else None
        return {"broad": out, "breadth": breadth, "vix": vix}

    # --------------------------------------------------------------- regime
    def _daily(self, instrument, start: date, end: date, client) -> list:
        if client is not None:
            bars = MarketData(client, self.cache_dir).minutes(instrument, start, end)
        else:  # no Dhan session: whatever complete months are cached
            sid, seg, _ = instrument
            folder = self.cache_dir / f"{seg}-{sid}"
            bars = []
            for f in sorted(folder.glob("*.csv")) if folder.exists() else []:
                bars += MarketData._read(f)
            bars = [b for b in bars if start <= b.t.date() <= end]
            bars.sort(key=lambda b: b.t)
        return daily_bars(bars)

    def regime(self, client=None, now: datetime | None = None) -> dict:
        """The cached regime of the last closed session; computed in the background when missing,
        so the dashboard never waits for Dhan's history (``sync`` makes tests compute it inline)."""
        now = now or self.clock()
        as_of = self.calendar.last_closed_session(now)
        key = (as_of, client is not None)
        with self.lock:
            if self._regime and self._regime[0] == key:
                return self._regime[1]
            if self._regime_busy:
                return {"loading": True}
            self._regime_busy = True
        if self.sync:
            self._compute_regime(key, as_of, client)
            return self._regime[1]
        threading.Thread(
            target=self._compute_regime, args=(key, as_of, client), daemon=True
        ).start()
        return {"loading": True}

    def _compute_regime(self, key, as_of: date, client) -> None:
        try:
            start = as_of - timedelta(days=REGIME_DAYS)
            nifty = self._daily(NIFTY, start, as_of, client)
            vix = self._daily(INDIA_VIX, start, as_of, client)
            out = compute_regime(nifty, vix)
            out["source"] = "Dhan daily candles" + (
                "" if client is not None else " (cached months only: sign in for the latest)"
            )
        except (DhanAPIError, OSError, ValueError) as exc:
            out = {"error": f"Regime unavailable: {exc}"}
        with self.lock:
            self._regime, self._regime_busy = (key, out), False

    def snapshot_sector(self, index: str) -> dict | None:
        """One sector's row (move, against Nifty, ranks) from the cached all-indices data."""
        d = self.indices(self.calendar.status()["open"])
        if not d:
            return None
        return next((r for r in self.sectors(d["indices"]) if r["index"] == index), None)

    # -------------------------------------------------------------- payload
    def snapshot(self, client=None) -> dict:
        now = self.clock()
        cal = self.calendar.summary(now)
        ix = self.indices(cal["open"])
        out = {
            "now": now.isoformat(timespec="seconds"),
            "calendar": cal,
            "regime": self.regime(client, now),
        }
        if ix is None:
            out.update(
                error=self._idx_error or "No index data yet",
                sectors=[],
                broad={},
                breadth=None,
                vix=None,
            )
            return out
        out.update(self.broad(ix["indices"]))
        out["sectors"] = self.sectors(ix["indices"])
        out["as_of"] = format_when(ix.get("timestamp")) if ix.get("timestamp") else None
        out["beating"] = sum(1 for s in out["sectors"] if (s["vs_nifty"] or 0) > 0)
        out["stale"] = bool(self._idx_error)
        out["error"] = self._idx_error
        return out


def compute_regime(nifty: list, vix: list) -> dict:
    """Nifty trend, trendiness, volatility and India VIX at the last daily close."""
    if len(nifty) < 60:
        raise ValueError(f"only {len(nifty)} daily candles of Nifty")
    c = pd.Series([d.c for d in nifty], dtype=float)
    h = pd.Series([d.h for d in nifty], dtype=float)
    lo = pd.Series([d.l for d in nifty], dtype=float)
    e20 = c.ewm(span=20, adjust=False).mean()
    e50 = c.ewm(span=50, adjust=False).mean()
    last, a, b = float(c.iloc[-1]), float(e20.iloc[-1]), float(e50.iloc[-1])
    trend = "up" if last > a > b else "down" if last < a < b else "sideways"
    moves = c.diff().abs()
    er = (
        float(abs(c.iloc[-1] - c.iloc[-11]) / moves.iloc[-10:].sum())
        if moves.iloc[-10:].sum()
        else 0.0
    )
    trendiness = "trending" if er >= 0.4 else "choppy" if er < 0.25 else "mixed"
    pc = c.shift()
    tr = pd.concat([h - lo, (h - pc).abs(), (lo - pc).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    window = atr.iloc[-250:]
    pctile = float((window < atr.iloc[-1]).mean() * 100)
    vol = "low" if pctile < 30 else "high" if pctile > 75 else "normal"
    rng5 = float(((h - lo) / c * 100).iloc[-5:].mean())
    out = {
        "as_of": nifty[-1].d.isoformat(),
        "close": _r(last),
        "ema20": _r(a),
        "ema50": _r(b),
        "trend": trend,
        "er10": _r(er),
        "trendiness": trendiness,
        "atr_pct": _r(float(atr.iloc[-1]) / last * 100),
        "atr_pctile": round(pctile),
        "volatility": vol,
        "range5_pct": _r(rng5),
        "sessions": len(nifty),
    }
    if len(vix) >= 6:
        v_now, v_5 = vix[-1].c, vix[-6].c
        level = (
            "low"
            if v_now < 12
            else "normal"
            if v_now < 16
            else "elevated"
            if v_now < 20
            else "high"
        )
        out["vix"] = {
            "close": _r(v_now),
            "chg5_pct": _r((v_now / v_5 - 1) * 100) if v_5 else None,
            "level": level,
            "as_of": vix[-1].d.isoformat(),
        }
    out["label"] = f"{trend.capitalize()} · {trendiness} · {vol} volatility"
    return out
