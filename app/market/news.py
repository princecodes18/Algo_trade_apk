"""Headlines for the market, a sector or a stock from Google News (India edition) RSS.

Each headline is tagged RESULTS / POLICY / NEWS by keywords, duplicates are dropped, and every
query is cached for 15 minutes; a refresh asks Google again (at most every 30 s). Headlines
only: titles, source and link, never article text.
Keyword lists and the RSS approach follow the MIT-licensed market-lab project.
"""

from __future__ import annotations

import re
import threading
import time as _time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import requests

RSS = "https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"
TTL = 900.0
MIN_REFRESH = 30.0  # a forced refresh re-uses headlines fetched less than this long ago
RESULTS = re.compile(
    r"\b(q[1-4]|quarter|results?|profit|earnings|revenue|ebitda|net income|fy2\d)\b", re.I
)
POLICY = re.compile(
    r"\b(rbi|sebi|government|govt|ministry|policy|budget|tariff|gst|duty|cabinet|regulat|ban|"
    r"subsid|import|export curb|minister)\b",
    re.I,
)
SECTOR_QUERY = {
    "Bank": "bank stocks india OR HDFC bank OR ICICI bank",
    "Private Bank": "private bank stocks india",
    "PSU Bank": "psu bank stocks OR SBI OR bank of baroda",
    "Fin Services": "nbfc stocks india OR bajaj finance",
    "Cap Markets": "BSE share OR CDSL OR MCX OR capital market stocks",
    "IT": "IT stocks india OR infosys OR tcs OR wipro",
    "Auto": "auto stocks india OR maruti OR tata motors sales",
    "Pharma": "pharma stocks india OR sun pharma OR usfda",
    "Healthcare": "hospital stocks india OR apollo hospitals OR max healthcare",
    "FMCG": "fmcg stocks india OR HUL OR ITC OR nestle india",
    "Cons Durables": "consumer durables stocks india OR dixon OR voltas OR havells",
    "Metal": "metal stocks india OR tata steel OR hindalco OR jsw steel",
    "Realty": "realty stocks india OR DLF OR godrej properties",
    "Energy": "power stocks OR oil gas stocks india OR coal india OR ntpc",
    "Oil & Gas": "oil gas stocks india OR ONGC OR reliance OR BPCL",
    "Infra": "infrastructure stocks india OR L&T order",
    "Media": "media stocks india OR zee OR sun tv OR PVR",
    "Chemicals": "chemical stocks india",
    "Cement": "cement stocks india OR ultratech OR ambuja",
    "Defence": "defence stocks india OR HAL OR BEL OR mazagon dock",
    "Tourism": "hotel stocks india OR indigo OR tourism stocks",
    "Railways PSU": "railway stocks OR IRCTC OR RVNL OR IRFC",
}
MARKET_QUERY = 'sensex OR nifty OR "stock market" india'


def tag(title: str) -> str:
    return "RESULTS" if RESULTS.search(title) else "POLICY" if POLICY.search(title) else "NEWS"


class NewsFeed:
    def __init__(self, timeout: float = 15, enabled: bool = True, fetch=None) -> None:
        self.timeout = timeout
        self.enabled = enabled
        self.fetch = fetch or self._fetch
        self._cache: dict[tuple, tuple[float, list]] = {}
        self.lock = threading.Lock()
        self.error = ""

    def _fetch(self, url: str) -> bytes:
        r = requests.get(url, timeout=self.timeout, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        return r.content

    def search(self, q: str, days: int = 30, limit: int = 20, fresh: bool = False) -> list[dict]:
        """Headlines for a query; ``fresh`` skips the cache unless it is under 30 s old."""
        key = (q, days)
        with self.lock:
            hit = self._cache.get(key)
            if hit and _time.time() - hit[0] < (MIN_REFRESH if fresh else TTL):
                return hit[1][:limit]
        if not self.enabled:
            self.error = "news lookups are turned off"
            return hit[1][:limit] if hit else []
        try:
            raw = self.fetch(RSS.format(q=quote(f"{q} when:{days}d")))
            if b"<!DOCTYPE" in raw[:4096].upper() or b"<!ENTITY" in raw.upper():
                raise ET.ParseError("DTD or entity declarations are not accepted")
            root = ET.fromstring(raw)  # noqa: S314 - no DTD / entities (checked above)
        except (requests.RequestException, ET.ParseError, OSError) as exc:
            self.error = f"news: {exc.__class__.__name__}"
            return hit[1][:limit] if hit else []
        out, seen = [], set()
        cutoff = datetime.now(UTC) - timedelta(days=days)
        for it in root.iter("item"):
            src, title = it.findtext("source", ""), it.findtext("title", "")
            if src and title.endswith(" - " + src):
                title = title[: -len(src) - 3]
            k = title.lower()[:60]
            if not title or k in seen:
                continue
            seen.add(k)
            try:
                t = parsedate_to_datetime(it.findtext("pubDate"))
            except (TypeError, ValueError):
                continue
            if t < cutoff:
                continue
            link = it.findtext("link", "")
            if not link.startswith("https://"):
                link = ""
            out.append(
                {
                    "time": t.isoformat(),
                    "title": title,
                    "source": src,
                    "link": link,
                    "tag": tag(title),
                }
            )
        out.sort(key=lambda x: x["time"], reverse=True)
        with self.lock:
            self._cache[key] = (_time.time(), out)
        self.error = ""
        return out[:limit]

    def market(self, limit: int = 20, fresh: bool = False) -> list[dict]:
        return self.search(MARKET_QUERY, 7, limit, fresh)

    def fetched_at(self, q: str, days: int) -> float | None:
        """When the cached headlines for a query were fetched (epoch seconds)."""
        with self.lock:
            hit = self._cache.get((q, days))
        return hit[0] if hit else None

    def sector(self, label: str, limit: int = 12) -> list[dict]:
        return self.search(SECTOR_QUERY.get(label, f"{label} stocks india"), 30, limit)

    def stock(self, sym: str, company: str | None, limit: int = 12) -> list[dict]:
        short = re.sub(
            r"\b(limited|ltd\.?|corporation|corp\.?|india|industries)\b",
            "",
            company or sym,
            flags=re.I,
        ).strip(" .,")
        return self.search(f'"{short}" OR {sym}', 60, limit)
