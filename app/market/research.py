"""Company research notes: a plain-language page per NSE stock, built only from facts.

Sources: NSE's quote page (classification, valuation, delivery, 52-week range, daily volatility)
and integrated filings (last 8 quarters, consolidated when filed), the sector index's other
members (NSE), Wikipedia's summary, Google News headlines, and a plain-language industry table
(app/market/industries.py, from market-lab, MIT). Notes are cached for 12 hours per stock.

There is deliberately no overall score: the strengths and watch-points are rules on the numbers,
each stated with its figure, so nothing is presented as a recommendation.
"""

from __future__ import annotations

import json
import re
import threading
import time as _time
from datetime import date
from pathlib import Path
from urllib.parse import quote

import requests

from app.market.industries import FACTOR_NAMES, MARGIN_NORM, lookup
from app.market.news import NewsFeed
from app.market.nse import NseClient, NseError

NOTE_TTL = 12 * 3600
LIST_TTL = 24 * 3600
SYMBOL = re.compile(r"^[A-Z0-9&_.-]{1,20}$")
WIKI_UA = {"User-Agent": "AlgoTrading-local/1.0 (personal research tool)"}


def size_word(mcap_cr: float) -> str:
    return (
        "very large"
        if mcap_cr >= 100000
        else "large"
        if mcap_cr >= 50000
        else "mid-sized"
        if mcap_cr >= 15000
        else "small"
        if mcap_cr >= 3000
        else "very small"
    )


def growth(results: list[dict], key: str) -> tuple[float | None, int]:
    """Sum of the latest (up to 4) quarters against the same quarters a year earlier."""
    by_month = {r["date"][:7]: r for r in results}
    pairs = []
    for r in results[-4:]:
        y = int(r["date"][:4]) - 1
        prev = by_month.get(f"{y}{r['date'][4:7]}")
        if prev and r.get(key) is not None and prev.get(key) is not None:
            pairs.append((r[key], prev[key]))
    if not pairs:
        return None, 0
    now, then = sum(a for a, _ in pairs), sum(b for _, b in pairs)
    return ((now / then - 1) * 100 if then > 0 else None), len(pairs)


class ResearchService:
    def __init__(
        self,
        data_dir: Path,
        nse: NseClient | None = None,
        news: NewsFeed | None = None,
        enabled: bool = True,
        wiki=None,
    ) -> None:
        self.dir = Path(data_dir) / "research"
        self.nse = nse or NseClient()
        self.news = news or NewsFeed(enabled=enabled)
        self.enabled = enabled
        self.wiki = wiki or self._wiki
        self.lock = threading.Lock()
        self._symbols: tuple[float, list] | None = None

    # --------------------------------------------------------- symbol list
    def symbols(self) -> list[dict]:
        with self.lock:
            if self._symbols and _time.time() - self._symbols[0] < LIST_TTL:
                return self._symbols[1]
        cache = self.dir / "symbols.json"
        try:
            saved = json.loads(cache.read_text("utf-8"))
            if _time.time() - saved["fetched"] < LIST_TTL:
                with self.lock:
                    self._symbols = (saved["fetched"], saved["rows"])
                return saved["rows"]
        except (OSError, ValueError, KeyError):
            saved = None
        if not self.enabled:
            return saved["rows"] if saved else []
        rows: dict[str, dict] = {}
        try:
            for r in self.nse.nifty500():
                rows[r["sym"]] = {
                    "sym": r["sym"],
                    "name": r["name"],
                    "industry": r["industry"],
                    "fno": False,
                }
        except NseError:
            pass
        try:
            for r in self.nse.index_stocks("SECURITIES IN F&O"):
                cur = rows.setdefault(
                    r["sym"], {"sym": r["sym"], "name": r["name"], "industry": None}
                )
                cur["fno"] = True
        except NseError:
            pass
        if not rows:
            return saved["rows"] if saved else []
        out = sorted(rows.values(), key=lambda r: r["sym"])
        self.dir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"fetched": _time.time(), "rows": out}), encoding="utf-8")
        with self.lock:
            self._symbols = (_time.time(), out)
        return out

    def search(self, q: str, limit: int = 12) -> list[dict]:
        q = q.strip().upper()
        if not q:
            return []
        rows = self.symbols()
        starts = [r for r in rows if r["sym"].startswith(q)]
        named = [r for r in rows if r not in starts and q in (r["name"] or "").upper()]
        return (starts + named)[:limit]

    # ------------------------------------------------------------- sources
    def _wiki(self, name: str | None) -> dict | None:
        if not name:
            return None
        short = re.sub(r"\b(limited|ltd\.?)$", "", name.strip(), flags=re.I).strip()
        try:
            s = requests.get(
                "https://en.wikipedia.org/w/api.php?action=query&list=search&format=json&srlimit=3"
                f"&srsearch={quote(short + ' company India')}",
                headers=WIKI_UA,
                timeout=15,
            ).json()
            words = [w for w in re.findall(r"[a-z]+", short.lower()) if len(w) > 2][:3]
            for hit in (s.get("query") or {}).get("search", []):
                title = hit.get("title", "")
                if not any(w in title.lower() for w in words):
                    continue
                p = requests.get(
                    "https://en.wikipedia.org/api/rest_v1/page/summary/"
                    + quote(title.replace(" ", "_")),
                    headers=WIKI_UA,
                    timeout=15,
                ).json()
                text = p.get("extract") or ""
                if text:
                    sent = re.split(r"(?<=[.!?])\s+", text)
                    url = ((p.get("content_urls") or {}).get("desktop") or {}).get("page")
                    return {"text": " ".join(sent[:3]), "url": url, "title": title}
        except (requests.RequestException, ValueError):
            return None
        return None

    # ---------------------------------------------------------------- note
    def note(self, sym: str, fresh: bool = False) -> dict:
        sym = sym.strip().upper()
        if not SYMBOL.match(sym):
            raise ValueError("Not a valid NSE symbol.")
        path = self.dir / f"{sym}.json"
        if not fresh:
            try:
                if _time.time() - path.stat().st_mtime < NOTE_TTL:
                    return json.loads(path.read_text("utf-8"))
            except (OSError, ValueError):
                pass
        if not self.enabled:
            raise NseError("NSE lookups are turned off")
        note = self.build(sym)
        self.dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(note), encoding="utf-8")
        return note

    def build(self, sym: str) -> dict:
        q = self.nse.quote(sym)  # raises NseError for an unknown symbol
        try:
            results = self.nse.filings(sym)
        except NseError:
            results = []
        peers = []
        if q.get("sector_index"):
            try:
                peers = sorted(
                    self.nse.index_stocks(q["sector_index"]), key=lambda r: -(r["ffmc_cr"] or 0)
                )[:10]
            except NseError:
                peers = []
        what, drivers = lookup(q.get("basic"), q.get("macro"))
        inc = [r["income"] for r in results if r["income"] is not None]
        pat = [r["profit"] for r in results if r["profit"] is not None]
        ttm_inc = sum(inc[-4:]) if len(inc) >= 4 else None
        ttm_pat = sum(pat[-4:]) if len(pat) >= 4 else None
        margin = ttm_pat / ttm_inc * 100 if ttm_inc and ttm_pat is not None else None
        g_inc, n_inc = growth(results, "income")
        g_pat, _ = growth(results, "profit")
        for r in results:
            r["margin"] = (
                round(r["profit"] / r["income"] * 100, 1)
                if r["income"] and r["profit"] is not None
                else None
            )
        norm = MARGIN_NORM.get(q.get("macro") or "", 8)
        profit_q = sum(1 for p in pat if p > 0)
        pe, spe = q.get("pe"), q.get("sector_pe")
        ltp, hi, lo = q.get("ltp"), q.get("high52"), q.get("low52")
        from_hi = (ltp / hi - 1) * 100 if ltp and hi else None
        from_lo = (ltp / lo - 1) * 100 if ltp and lo else None
        fin = (q.get("macro") or "") == "Financial Services"

        good, watch = [], []
        if g_pat is not None and g_pat > 15:
            good.append(f"Profit up {g_pat:.0f}% on the same quarters a year earlier.")
        if g_inc is not None and g_inc > 10:
            good.append(f"Income up {g_inc:.0f}% on a year earlier.")
        if margin is not None and margin >= norm:
            good.append(
                f"Net margin {margin:.1f}% (about {norm}% is typical for "
                f"{q.get('macro') or 'its kind'})."
            )
        if pat and profit_q == len(pat) and len(pat) >= 6:
            good.append(f"Profit in each of the last {len(pat)} quarters.")
        if pe and spe and pe < 0.85 * spe:
            good.append(f"P/E {pe:.1f} against {spe:.1f} for its sector index.")
        if from_hi is not None and from_hi > -5:
            good.append(f"Within {abs(from_hi):.1f}% of its 52-week high.")
        if g_pat is not None and g_pat < -10:
            watch.append(f"Profit down {abs(g_pat):.0f}% on a year earlier.")
        if g_inc is not None and g_inc < -5:
            watch.append(f"Income down {abs(g_inc):.0f}% on a year earlier.")
        if margin is not None and margin < norm / 2:
            watch.append(f"Thin net margin: {margin:.1f}% of income.")
        if pat and profit_q < len(pat):
            watch.append(f"Loss in {len(pat) - profit_q} of the last {len(pat)} quarters.")
        if pe and spe and pe > 1.5 * spe:
            watch.append(f"P/E {pe:.1f} against {spe:.1f} for its sector index.")
        if from_hi is not None and from_hi < -30:
            watch.append(f"{abs(from_hi):.0f}% below its 52-week high.")
        if q.get("daily_vol") and q["daily_vol"] > 3:
            watch.append(f"Volatile: NSE's daily volatility is {q['daily_vol']:.1f}%.")

        mcap = q.get("mcap_cr") or 0
        lines = [
            f"{q.get('name') or sym}: {what}",
            f"A {size_word(mcap)} company, valued at about ₹{mcap:,.0f} crore.",
        ]
        if ttm_inc and ttm_pat is not None:
            lines.append(
                f"Over the last four reported quarters it brought in ₹{ttm_inc:,.0f} crore "
                "and kept "
                f"₹{ttm_pat:,.0f} crore as profit"
                + (f" (₹{margin:.1f} on every ₹100)." if margin is not None else ".")
            )
        if pe:
            cmp_ = (
                ""
                if not spe
                else " — lower than"
                if pe < 0.9 * spe
                else " — higher than"
                if pe > 1.1 * spe
                else " — about the same as"
            )
            lines.append(
                f"The price is about {pe:.0f}× a year's profit{cmp_}"
                + (f" its sector index (~{spe:.0f}×)." if spe else ".")
            )

        return {
            "sym": q["sym"],
            "built": int(_time.time()),
            "built_date": date.today().isoformat(),
            "quote": q,
            "summary": lines,
            "what": what,
            "drivers": [
                {"factor": f, "name": FACTOR_NAMES.get(f, f), "effect": e, "why": w}
                for f, e, w in drivers
            ],
            "results": results,
            "ttm": {
                "income": round(ttm_inc, 1) if ttm_inc is not None else None,
                "profit": round(ttm_pat, 1) if ttm_pat is not None else None,
                "margin": round(margin, 1) if margin is not None else None,
                "g_income": round(g_inc, 1) if g_inc is not None else None,
                "g_profit": round(g_pat, 1) if g_pat is not None else None,
                "pairs": n_inc,
                "margin_norm": norm,
                "financial": fin,
            },
            "range52": {
                "from_high": round(from_hi, 1) if from_hi is not None else None,
                "from_low": round(from_lo, 1) if from_lo is not None else None,
            },
            "peers": peers,
            "good": good,
            "watch": watch,
            "wiki": self.wiki(q.get("name")),
            "news": self.news.stock(sym, q.get("name")),
            "sources": [
                "NSE quote page and quarterly filings",
                "NSE sector index members",
                "Wikipedia",
                "Google News",
                "Industry table from market-lab (MIT)",
            ],
        }
