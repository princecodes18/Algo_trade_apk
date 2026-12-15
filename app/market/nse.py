"""NSE's public website endpoints: every index in one call, and the trading-holiday list.

Plain GET requests with a browser-like User-Agent; no account data is sent. These are NSE's own web
endpoints, not an official API: they can change or refuse requests, so every caller handles
NseError and keeps showing the last good data. The approach follows the MIT-licensed
market-lab project (github.com/heysanjeevv/market-lab).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import requests

BASE = "https://www.nseindia.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-IN,en;q=0.9",
}


class NseError(Exception):
    pass


def _f(x: Any) -> float | None:
    try:
        v = float(str(x).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return v


class NseClient:
    def __init__(self, timeout: float = 15, session: requests.Session | None = None) -> None:
        self.timeout = timeout
        self.http = session or requests.Session()
        self.http.headers.update(HEADERS)

    def get_json(self, path: str) -> Any:
        url = BASE + path
        try:
            r = self.http.get(url, timeout=self.timeout)
            if r.status_code in (401, 403):  # NSE sometimes wants its cookies first: get them once
                self.http.get(BASE + "/", timeout=self.timeout)
                r = self.http.get(url, timeout=self.timeout)
            r.raise_for_status()
        except requests.RequestException as exc:
            raise NseError(f"NSE request failed ({exc.__class__.__name__})") from exc
        try:
            return json.loads(r.text)
        except ValueError as exc:
            raise NseError("NSE sent something that is not JSON") from exc

    def all_indices(self) -> dict:
        """{"timestamp": str, "indices": {name: {...}}} for every NSE index."""
        d = self.get_json("/api/allIndices")
        rows = d.get("data") if isinstance(d, dict) else None
        if not rows:
            raise NseError("NSE returned no index data")
        out = {}
        for r in rows:
            name = r.get("index")
            if not name:
                continue
            last, wk = _f(r.get("last")), _f(r.get("oneWeekAgoVal"))
            out[name] = {
                "name": name,
                "group": r.get("key"),
                "last": last,
                "chg": _f(r.get("variation")),
                "pct": _f(r.get("percentChange")),
                "open": _f(r.get("open")),
                "high": _f(r.get("high")),
                "low": _f(r.get("low")),
                "prev": _f(r.get("previousClose")),
                "w1": round((last / wk - 1) * 100, 2) if last and wk else None,
                "m1": _f(r.get("perChange30d")),
                "y1": _f(r.get("perChange365d")),
                "pe": _f(r.get("pe")) or None,
                "adv": _f(r.get("advances")),
                "dec": _f(r.get("declines")),
                "unch": _f(r.get("unchanged")),
                "high52": _f(r.get("yearHigh")),
                "low52": _f(r.get("yearLow")),
            }
        return {"timestamp": d.get("timestamp"), "indices": out}

    def holidays(self) -> list[dict]:
        """Equity (CM) trading holidays of the current list: [{date, day, name}]."""
        d = self.get_json("/api/holiday-master?type=trading")
        rows = (d or {}).get("CM") if isinstance(d, dict) else None
        if rows is None:
            raise NseError("NSE returned no holiday list")
        out = []
        for r in rows:
            try:
                day = datetime.strptime(r["tradingDate"], "%d-%b-%Y").date()
            except (KeyError, ValueError):
                continue
            out.append(
                {"date": day.isoformat(), "day": r.get("weekDay"), "name": r.get("description")}
            )
        return sorted(out, key=lambda x: x["date"])

    # ---------------------------------------------------------- stocks
    def get_text(self, url: str) -> str:
        try:
            r = self.http.get(url, timeout=self.timeout)
            r.raise_for_status()
            return r.text
        except requests.RequestException as exc:
            raise NseError(f"NSE request failed ({exc.__class__.__name__})") from exc

    def index_stocks(self, index: str) -> list[dict]:
        """Constituents of an NSE index (or "SECURITIES IN F&O") with today's prices."""
        q = requests.utils.quote(index)
        d = self.get_json(
            f"/api/NextApi/apiClient/marketWatchApi?functionName=getIndicesData&symbol={q}"
        )
        rows = (((d or {}).get("data") or {}).get("data")) if isinstance(d, dict) else None
        if rows is None:
            raise NseError(f"NSE returned no constituents for {index}")
        out = []
        for r in rows:
            if r.get("series") != "EQ" or not r.get("symbol"):
                continue
            ltp, opn, prev = _f(r.get("lastPrice")), _f(r.get("open")), _f(r.get("previousClose"))
            hi, lo = _f(r.get("dayHigh")), _f(r.get("dayLow"))
            out.append(
                {
                    "sym": r["symbol"],
                    "name": (r.get("companyName") or r["symbol"]).title(),
                    "ltp": ltp,
                    "pct": _f(r.get("pChange")),
                    "prev": prev,
                    "open": opn,
                    "high": hi,
                    "low": lo,
                    "from_open": round((ltp / opn - 1) * 100, 2) if ltp and opn else None,
                    "range_pos": round((ltp - lo) / (hi - lo), 2)
                    if ltp and hi and lo and hi > lo
                    else None,
                    "value_cr": round((_f(r.get("totalTradedValue")) or 0) / 1e7, 2),
                    "volume": _f(r.get("totalTradedVolume")),
                    "ffmc_cr": round((_f(r.get("ffmc")) or 0) / 1e7),
                    "high52": _f(r.get("yearHigh")),
                    "low52": _f(r.get("yearLow")),
                    "from_high52": round((ltp / _f(r.get("yearHigh")) - 1) * 100, 1)
                    if ltp and _f(r.get("yearHigh"))
                    else None,
                    "m1": _f(r.get("perChange30d")),
                    "y1": _f(r.get("perChange365d")),
                }
            )
        return out

    def quote(self, symbol: str) -> dict:
        """One stock's quote page: classification, valuation, delivery and volatility."""
        q = requests.utils.quote(symbol)
        d = self.get_json(
            "/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolData&marketType=N"
            f"&series=EQ&symbol={q}"
        )
        try:
            e = d["equityResponse"][0]
        except (KeyError, IndexError, TypeError) as exc:
            raise NseError(f"NSE has no quote for {symbol}") from exc
        si, ti = e.get("secInfo") or {}, e.get("tradeInfo") or {}
        pi, md = e.get("priceInfo") or {}, e.get("metaData") or {}
        if not md.get("symbol") and not ti.get("lastPrice"):
            raise NseError(f"NSE has no quote for {symbol}")
        return {
            "sym": md.get("symbol") or symbol,
            "name": md.get("companyName"),
            "isin": md.get("isinCode"),
            "ltp": _f(ti.get("lastPrice")) or _f(md.get("closePrice")),
            "pct": _f(md.get("pChange")),
            "prev": _f(md.get("previousClose")),
            "open": _f(md.get("open")),
            "high": _f(md.get("dayHigh")),
            "low": _f(md.get("dayLow")),
            "vwap": _f(md.get("averagePrice")),
            "macro": si.get("macro"),
            "sector": si.get("sector"),
            "industry": si.get("industryInfo"),
            "basic": si.get("basicIndustry"),
            "sector_index": (si.get("pdSectorInd") or "").strip() or None,
            "index": si.get("index"),
            "listed": (si.get("listingDate") or "")[:11] or None,
            "pe": _f(si.get("pdSymbolPe")),
            "sector_pe": _f(si.get("pdSectorPe")),
            "delivery_pct": _f(ti.get("deliveryToTradedQuantity")),
            "mcap_cr": round((_f(ti.get("totalMarketCap")) or 0) / 1e7),
            "ffmc_cr": round((_f(ti.get("ffmc")) or 0) / 1e7),
            "value_cr": round((_f(ti.get("totalTradedValue")) or 0) / 1e7, 2),
            "face_value": _f(ti.get("faceValue")),
            "high52": _f(pi.get("yearHigh")),
            "high52_date": (pi.get("yearHightDt") or "")[:11] or None,
            "low52": _f(pi.get("yearLow")),
            "low52_date": (pi.get("yearLowDt") or "")[:11] or None,
            "daily_vol": _f(pi.get("cmDailyVolatility")),
            "annual_vol": _f(pi.get("cmAnnualVolatility")),
            "price_band": pi.get("priceBand"),
            "as_of": e.get("lastUpdateTime"),
        }

    def filings(self, symbol: str) -> list[dict]:
        """Quarterly results from NSE's integrated filings, in Rs crore (NSE reports Rs lakh).
        One row per quarter: consolidated when filed, else standalone; latest 8 quarters."""
        q = requests.utils.quote(symbol)
        rows = self.get_json(
            f"/api/NextApi/apiClient/GetQuoteApi?functionName=getIntegratedFilingData&symbol={q}"
        )
        if not isinstance(rows, list):
            raise NseError(f"NSE returned no filings for {symbol}")
        by: dict[str, dict] = {}
        for r in rows:
            try:
                qd = datetime.strptime(r.get("gfrQuaterEnded") or "", "%d %b %Y").date()
            except ValueError:
                continue
            kind = r.get("gfrConsolidated") or ""
            lakh = {
                k: _f(r.get(f))
                for k, f in (
                    ("income", "gfrTotalIncome"),
                    ("pbt", "gfrProBefTax"),
                    ("profit", "gfrNetProLoss"),
                )
            }
            row = {
                "date": qd.isoformat(),
                "label": qd.strftime("%b %y"),
                "kind": kind,
                "audited": r.get("gfrAuditedUnaudited"),
                **{k: (round(v / 100, 2) if v is not None else None) for k, v in lakh.items()},
                "eps": _f(r.get("gfrErnPerShare")),
            }
            cur = by.get(row["date"])
            if cur is None or (
                kind == "Consolidated"
                and cur["kind"] != "Consolidated"
                and row["profit"] is not None
            ):
                by[row["date"]] = row
        return sorted(by.values(), key=lambda x: x["date"])[-8:]

    def nifty500(self) -> list[dict]:
        """NSE's Nifty 500 list: symbol, company, industry."""
        import csv
        import io

        text = self.get_text(
            "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv"
        )
        rows = [
            {"sym": r.get("Symbol"), "name": r.get("Company Name"), "industry": r.get("Industry")}
            for r in csv.DictReader(io.StringIO(text))
            if r.get("Symbol")
        ]
        if not rows:
            raise NseError("NSE returned an empty Nifty 500 list")
        return rows

    def minute_prices(self, symbol: str, index: bool = False) -> tuple[str | None, list[list]]:
        """The last session's minute prices for a stock (or an index) from NSE's quote chart.

        Returns (session date "YYYY-MM-DD", [[t, price], ...]) with one point per minute from
        09:15 to 15:29 plus the official close at 15:30; t is the IST wall-clock time as epoch
        seconds, like the app's charts. NSE stamps each point at the end of its minute. Its flags:
        PO = pre-open, NM = normal market, IC = the closing auction (15:20-15:30), whose prices
        are indicative, not trades; after the auction NM points carry the official close. So for
        stocks only NM points count, and the first one after 15:30 becomes the 15:30 point.
        """
        q = requests.utils.quote(symbol)
        if index:
            d = self.get_json(f"/api/NextApi/apiClient?functionName=getGraphChart&type={q}&flag=1D")
            d = (d or {}).get("data") if isinstance(d, dict) else None
        else:
            d = self.get_json(
                "/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolChartData"
                f"&symbol={requests.utils.quote(symbol + 'EQN')}&days=1D"
            )
        raw = (d or {}).get("grapthData") if isinstance(d, dict) else None
        if not isinstance(raw, list):
            raise NseError(f"NSE returned no chart for {symbol}")
        by: dict[int, float] = {}
        day, close = None, None
        start, end = 9 * 3600 + 15 * 60, 15 * 3600 + 30 * 60
        for p in raw:
            try:
                t, px = int(p[0]) // 1000, float(p[1])
            except (TypeError, ValueError, IndexError):
                continue
            flag = p[2] if len(p) > 2 else "NM"
            if px <= 0 or (not index and flag != "NM"):
                continue
            minute = t - t % 60
            tod = minute % 86400
            if start <= tod < end:
                by[minute] = px  # the last point in a minute wins
                day = datetime.fromtimestamp(minute, UTC).date().isoformat()
            elif tod >= end and close is None and not index:
                close = (minute - tod + end, px)
        if close and by and close[0] - max(by) < 86400:
            by[close[0]] = close[1]
        return day, [[t, by[t]] for t in sorted(by)]
