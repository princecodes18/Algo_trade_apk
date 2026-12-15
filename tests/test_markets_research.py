"""Markets page, Research page, news feed and the new ICT chart levels. NSE, Google News and
Wikipedia are always faked: nothing here reaches the internet."""

from __future__ import annotations

import json
import math
import re
from datetime import UTC, date, datetime, timedelta

import pytest
import responses

from app.market.context import MarketContext
from app.market.markets import MarketsService
from app.market.news import NewsFeed, tag
from app.market.nse import BASE, NseClient, NseError
from app.market.research import ResearchService, growth
from app.strategy.bars import Bar

NOW = datetime(2026, 12, 7, 11, 0)  # a Monday, market open


class Clock:
    def __call__(self):
        return NOW


def stock(sym, ltp, prev, open_, hi, lo, value, ffmc=1e11, high52=None, low52=None, name=None):
    return {
        "symbol": sym,
        "series": "EQ",
        "companyName": name or f"{sym} LIMITED",
        "lastPrice": ltp,
        "previousClose": prev,
        "open": open_,
        "dayHigh": hi,
        "dayLow": lo,
        "pChange": round((ltp / prev - 1) * 100, 2),
        "totalTradedValue": value * 1e7,
        "totalTradedVolume": 1000,
        "ffmc": ffmc,
        "yearHigh": high52 or hi * 1.1,
        "yearLow": low52 or lo * 0.8,
        "perChange30d": 3.0,
        "perChange365d": 10.0,
    }


IT = [
    stock("INFY", 1171.3, 1151.8, 1160, 1180.9, 1158.1, 1160, 4.1e12),
    stock("HCLTECH", 1438.8, 1378.5, 1392, 1442, 1390, 729, 1.5e12, high52=1450),
    stock("WIPRO", 195.5, 199.0, 198, 199.5, 194, 300, 5e11),
]
FNO = [
    stock("AAA", 105, 100, 100, 106, 99, 50),
    stock("BBB", 99, 100, 100, 101, 98, 900),
    stock("CCC", 210, 200, 205, 212, 204, 10),
]


class FakeNse:
    def __init__(self):
        self.fail = False
        self.quotes = {}
        self.calls = 0

    def all_indices(self):
        from tests.test_market_context import ALL, parse

        return parse(ALL)

    def holidays(self):
        return []

    def index_stocks(self, index):
        self.calls += 1
        if self.fail:
            raise NseError("NSE request failed (ConnectionError)")
        rows = {"NIFTY IT": IT, "SECURITIES IN F&O": FNO}.get(index)
        if rows is None:
            raise NseError(f"NSE returned no constituents for {index}")
        c = NseClient()
        c.get_json = lambda path: {"data": {"data": rows}}  # type: ignore[method-assign]
        return c.index_stocks(index)

    def quote(self, sym):
        if sym not in self.quotes:
            raise NseError("NSE request failed (HTTPError)")
        return self.quotes[sym]

    def filings(self, sym):
        return FILINGS

    def nifty500(self):
        return [
            {
                "sym": "HCLTECH",
                "name": "HCL Technologies Ltd.",
                "industry": "Information Technology",
            },
            {"sym": "HDFCBANK", "name": "HDFC Bank Ltd.", "industry": "Financial Services"},
            {"sym": "INFY", "name": "Infosys Ltd.", "industry": "Information Technology"},
        ]


QUOTE = {
    "sym": "HCLTECH",
    "name": "HCL Technologies Limited",
    "ltp": 1438.8,
    "pct": 4.37,
    "macro": "Information Technology",
    "sector": "Information Technology",
    "industry": "IT - Software",
    "basic": "Computers - Software & Consulting",
    "sector_index": "NIFTY IT",
    "index": "Nifty 50",
    "pe": 20.4,
    "sector_pe": 19.6,
    "mcap_cr": 390442,
    "high52": 1780.1,
    "low52": 1030.0,
    "daily_vol": 1.89,
    "delivery_pct": 32.2,
    "as_of": "04-Dec-2026 16:00:00",
}
FILINGS = [
    {
        "date": f"{y}-{m}-{d}",
        "label": f"{m}/{y}",
        "kind": "Consolidated",
        "income": inc,
        "pbt": p * 1.3,
        "profit": p,
        "eps": 10,
    }
    for (y, m, d, inc, p) in [
        ("2025", "03", "31", 30695, 4309),
        ("2025", "06", "30", 30805, 3844),
        ("2025", "09", "30", 32357, 4236),
        ("2025", "12", "31", 34257, 4082),
        ("2026", "03", "31", 34303, 4490),
        ("2026", "06", "30", 34940, 4626),
        ("2026", "09", "30", 35854, 5132),
    ]
]


def services(tmp_path, nse=None):
    nse = nse or FakeNse()
    ctx = MarketContext(tmp_path, nse, clock=Clock())
    ctx.sync = True
    news = NewsFeed(fetch=lambda url: RSS)
    m = MarketsService(tmp_path, ctx, nse=nse, news=news, sleep=lambda s: None)
    m.sync = True
    r = ResearchService(
        tmp_path,
        nse=nse,
        news=news,
        wiki=lambda name: {
            "text": "A company.",
            "url": "https://en.wikipedia.org/wiki/X",
            "title": "X",
        },
    )
    return nse, ctx, m, r


RFC822 = "%a, %d %b %Y %H:%M:%S GMT"


def rss(items):
    body = "".join(
        f"<item><title>{t} - {s}</title><source>{s}</source><link>https://news.example/{i}</link>"
        f"<pubDate>{(datetime.now(UTC) - timedelta(hours=h)).strftime(RFC822)}</pubDate></item>"
        for i, (t, s, h) in enumerate(items)
    )
    return f"<?xml version='1.0'?><rss><channel>{body}</channel></rss>".encode()


RSS = rss(
    [
        ("Infosys Q2 results beat estimates", "Mint", 2),
        ("Infosys Q2 results beat estimates", "ET", 3),
        ("RBI policy keeps rates unchanged", "Reuters", 5),
        ("Nifty ends higher", "BS", 1),
        ("Old story", "X", 24 * 90),
    ]
)


# ---------------------------------------------------------------------- NSE client
@responses.activate
def test_nse_client_index_quote_filings_and_list():
    responses.get(
        re.compile(rf"{re.escape(BASE)}/api/NextApi/apiClient/marketWatchApi.*"),
        json={"data": {"data": IT + [{"symbol": "X", "series": "BE"}]}},
    )
    responses.get(
        re.compile(
            rf"{re.escape(BASE)}/api/NextApi/apiClient/GetQuoteApi\?functionName=getSymbolData.*"
        ),
        json={
            "equityResponse": [
                {
                    "metaData": {
                        "symbol": "HCLTECH",
                        "companyName": "HCL Technologies Limited",
                        "pChange": 4.37,
                        "previousClose": 1378.5,
                    },
                    "tradeInfo": {
                        "lastPrice": 1438.8,
                        "totalMarketCap": 3904421340124.8,
                        "deliveryToTradedQuantity": 32.2,
                        "ffmc": 1.5e12,
                        "totalTradedValue": 7.29e9,
                    },
                    "priceInfo": {
                        "yearHigh": 1780.1,
                        "yearLow": 1030,
                        "cmDailyVolatility": "1.89",
                        "yearHightDt": "03-Feb-2026 00:00:00",
                    },
                    "secInfo": {
                        "pdSymbolPe": "20.41",
                        "pdSectorPe": "19.64",
                        "pdSectorInd": "NIFTY IT      ",
                        "basicIndustry": "Computers - Software & Consulting",
                        "macro": "Information Technology",
                    },
                }
            ]
        },
    )
    responses.get(
        re.compile(
            rf"{re.escape(BASE)}/api/NextApi/apiClient/GetQuoteApi\?functionName=getIntegratedFilingData.*"
        ),
        json=[
            {
                "gfrQuaterEnded": "30 Sep 2026",
                "gfrConsolidated": "Standalone",
                "gfrTotalIncome": "1609800",
                "gfrNetProLoss": "430200",
                "gfrProBefTax": "506500",
                "gfrErnPerShare": "15.89",
            },
            {
                "gfrQuaterEnded": "30 Sep 2026",
                "gfrConsolidated": "Consolidated",
                "gfrTotalIncome": "3585400",
                "gfrNetProLoss": "513200",
                "gfrProBefTax": "680000",
                "gfrErnPerShare": "18.9",
            },
            {"gfrQuaterEnded": "bad", "gfrConsolidated": "Consolidated"},
        ],
    )
    responses.get(
        "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
        body=(
            "Company Name,Industry,Symbol,Series,ISIN Code\n"
            "HCL Technologies Ltd.,Information Technology,HCLTECH,EQ,INE\n"
        ),
    )
    c = NseClient()
    rows = c.index_stocks("NIFTY IT")
    assert [r["sym"] for r in rows] == ["INFY", "HCLTECH", "WIPRO"]  # non-EQ series dropped
    h = rows[1]
    assert h["from_open"] == round((1438.8 / 1392 - 1) * 100, 2) and h["value_cr"] == 729.0
    assert h["range_pos"] == round((1438.8 - 1390) / (1442 - 1390), 2) and h[
        "from_high52"
    ] == round((1438.8 / 1450 - 1) * 100, 1)
    q = c.quote("HCLTECH")
    assert (q["pe"], q["sector_pe"], q["sector_index"], q["daily_vol"], q["mcap_cr"]) == (
        20.41,
        19.64,
        "NIFTY IT",
        1.89,
        390442,
    )
    f = c.filings("HCLTECH")
    assert (
        len(f) == 1
        and f[0]["kind"] == "Consolidated"
        and f[0]["income"] == 35854.0
        and f[0]["profit"] == 5132.0
    )
    assert c.nifty500() == [
        {"sym": "HCLTECH", "name": "HCL Technologies Ltd.", "industry": "Information Technology"}
    ]


# --------------------------------------------------------------------------- news
def test_news_feed_tags_dedupes_caches_and_rejects_dtd():
    calls = []
    feed = NewsFeed(fetch=lambda url: calls.append(url) or RSS)
    items = feed.search("infosys")
    assert [i["title"] for i in items] == [
        "Nifty ends higher",
        "Infosys Q2 results beat estimates",
        "RBI policy keeps rates unchanged",
    ]
    assert [i["tag"] for i in items] == ["NEWS", "RESULTS", "POLICY"] and items[1][
        "source"
    ] == "Mint"
    feed.search("infosys")
    assert len(calls) == 1 and "hl=en-IN" in calls[0]
    bad = NewsFeed(fetch=lambda url: b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><rss/>')
    assert bad.search("x") == [] and "ParseError" in bad.error
    assert NewsFeed(enabled=False).search("x") == []
    assert tag("Q3 profit jumps") == "RESULTS" and tag("SEBI tightens F&O rules") == "POLICY"


def test_news_refresh_skips_the_cache_but_not_more_than_every_30_s(monkeypatch):
    import app.market.news as news_mod

    clock = [1000.0]
    monkeypatch.setattr(news_mod._time, "time", lambda: clock[0])
    calls = []
    feed = NewsFeed(fetch=lambda url: calls.append(url) or RSS)
    feed.market()
    feed.market()
    assert len(calls) == 1  # 15-minute cache
    feed.market(fresh=True)
    assert len(calls) == 1  # fetched under 30 s ago: no new request
    clock[0] += 31
    assert len(feed.market(fresh=True)) == 3 and len(calls) == 2
    assert feed.fetched_at(news_mod.MARKET_QUERY, 7) == 1031.0
    failing = NewsFeed(fetch=lambda url: (_ for _ in ()).throw(OSError("down")))
    failing._cache[(news_mod.MARKET_QUERY, 7)] = (0.0, [{"title": "old"}])
    assert failing.market(fresh=True) == [{"title": "old"}] and "OSError" in failing.error


# ------------------------------------------------------------------------ markets
def test_sector_drilldown(tmp_path):
    nse, ctx, m, _ = services(tmp_path)
    d = m.sector("it")
    assert d["label"] == "IT" and d["index"] == "NIFTY IT"
    assert [s["sym"] for s in d["stocks"]] == ["HCLTECH", "INFY", "WIPRO"]
    assert d["inside"]["up"] == 2 and d["inside"]["down"] == 1 and d["inside"]["near_high"] >= 1
    assert d["summary"]["label"] == "IT" and len(d["news"]) == 3 and d["error"] == ""
    with pytest.raises(KeyError):
        m.sector("Nope")
    nse.fail = True
    m._cache["NIFTY IT"] = (0.0, m._cache["NIFTY IT"][1])
    d = m.sector("IT")
    assert len(d["stocks"]) == 3 and "ConnectionError" in d["error"]  # last good data kept


def test_movers_normalise_by_daily_volatility(tmp_path):
    nse, _, m, _ = services(tmp_path)
    nse.quotes = {"AAA": {"daily_vol": 2.5}, "BBB": {"daily_vol": 0.5}, "CCC": {"daily_vol": 1.0}}
    d = m.movers()
    by = {r["sym"]: r for r in d["stocks"]}
    assert d["count"] == 3 and d["vol_ready"] == 3
    assert (
        by["AAA"]["norm"] == 2.0
        and by["BBB"]["norm"] == -2.0
        and by["CCC"]["norm"] == round(2.44 / 1.0, 2)
    )
    saved = json.loads((tmp_path / "market" / "daily_vol.json").read_text())
    assert saved["vol"] == {"AAA": 2.5, "BBB": 0.5, "CCC": 1.0}
    nse.quotes = {}
    m2 = MarketsService(tmp_path, m.context, nse=nse, news=m.news, sleep=lambda s: None)
    m2.sync = True
    assert m2.movers()["vol_ready"] == 3  # weekly cache reused, no new quotes needed


# ------------------------------------------------------------------------ research
def test_growth_matches_same_quarters_a_year_earlier():
    g, n = growth(FILINGS, "income")
    assert n == 3
    assert g == pytest.approx((34303 + 34940 + 35854) / (30695 + 30805 + 32357) * 100 - 100)


def test_research_note_and_cache(tmp_path):
    nse, _, _, r = services(tmp_path)
    nse.quotes = {"HCLTECH": QUOTE}
    n = r.note("hcltech")
    assert n["sym"] == "HCLTECH" and n["quote"]["pe"] == 20.4
    assert n["ttm"]["income"] == pytest.approx(34257 + 34303 + 34940 + 35854)
    assert n["ttm"]["profit"] == pytest.approx(4082 + 4490 + 4626 + 5132)
    assert n["results"][-1]["margin"] == round(5132 / 35854 * 100, 1)
    assert "Profit in each of the last 7 quarters." in n["good"]
    assert any(x.startswith("Profit up") for x in n["good"]) and n["watch"] == []
    assert (
        n["what"].startswith("Writes and runs software")
        and n["drivers"][0]["name"] == "US economy & tech budgets"
    )
    assert [p["sym"] for p in n["peers"]][0] == "INFY" and n["wiki"]["text"] == "A company."
    assert "about the same as its sector index" in n["summary"][-1]
    nse.quotes = {}
    assert r.note("HCLTECH")["sym"] == "HCLTECH"  # served from the 12-hour cache
    with pytest.raises(NseError):
        r.note("HCLTECH", fresh=True)
    with pytest.raises(ValueError):
        r.note("hcl tech; drop")


def test_research_search_orders_symbol_matches_first(tmp_path):
    nse, _, m, r = services(tmp_path)
    hits = r.search("hc")
    assert [h["sym"] for h in hits] == ["HCLTECH"]
    assert [h["sym"] for h in r.search("infosys")] == ["INFY"]
    assert r.search("") == []
    assert {h["sym"]: h["fno"] for h in r.symbols()}["AAA"] is True  # F&O list merged in


# -------------------------------------------------------------------- pages / API
def test_pages_and_api(client, app, tmp_path):
    nse, ctx, m, r = services(tmp_path)
    app.extensions["markets"], app.extensions["research"] = m, r
    nse.quotes = {"HCLTECH": QUOTE}
    html = client.get("/markets").get_data(as_text=True)
    assert (
        'class="nav-item active" aria-current="page">Markets' in html
        and "markets.js" in html
        and 'data-sort="weak"' in html
    )
    html = client.get("/research?sym=hcltech").get_data(as_text=True)
    assert (
        'data-sym="HCLTECH"' in html
        and 'class="nav-item active" aria-current="page">Research' in html
    )
    assert client.get("/api/markets/sector?name=IT").get_json()["index"] == "NIFTY IT"
    assert client.get("/api/markets/sector?name=Zzz").status_code == 404
    assert client.get("/api/markets/movers").get_json()["count"] == 3
    assert len(client.get("/api/markets/news").get_json()["items"]) == 3
    fresh = client.get("/api/markets/news?refresh=1").get_json()
    assert len(fresh["items"]) == 3 and re.fullmatch(r"\d\d:\d\d:\d\d", fresh["fetched"])
    assert client.get("/api/research/search?q=HC").get_json()[0]["sym"] == "HCLTECH"
    assert client.get("/api/research/HCLTECH").get_json()["sym"] == "HCLTECH"
    bad = client.get("/api/research/NOPE")
    assert bad.status_code == 502 and "Could not load NOPE" in bad.get_json()["error"]
    assert client.get("/api/research/bad%20sym").status_code == 400


# ---------------------------------------------------------------- chart levels
def test_cpr_and_previous_week_levels_on_the_chart():
    from app.ict_chart import LAYERS, chart_payload

    assert {"cpr", "zones"} <= set(LAYERS)
    bars, d0 = [], date(2026, 3, 2)  # Mon 2 Mar .. Fri 13 Mar: two weeks
    for k in range(10):
        d = d0 + timedelta(days=k + (2 if k >= 5 else 0))
        base = 25000 + 30 * k
        for m in range(375):
            t = datetime(d.year, d.month, d.day, 9, 15) + timedelta(minutes=m)
            px = base + 40 * math.sin(m / 25)
            bars.append(Bar(t, px, px + 3, px - 3, px + 1))
    ov = chart_payload(bars, "5m", models=False)["overlays"]
    cpr = [b for b in ov["boxes"] if b["layer"] == "cpr"]
    assert len(cpr) == 9  # every session after the first
    prev = [b for b in bars if b.t.date() == date(2026, 3, 12)]  # the session before the last
    h, lo, c = max(b.h for b in prev), min(b.l for b in prev), prev[-1].c
    pv = (h + lo + c) / 3
    assert cpr[-1]["ce"] == pytest.approx(pv) and cpr[-1]["extend"] is True
    pw = [ln for ln in ov["lines"] if ln["layer"] == "cpr"]
    week1 = [b for b in bars if b.t.date() < date(2026, 3, 9)]
    assert {ln["kind"]: round(ln["price"], 2) for ln in pw} == {
        "PWH": round(max(b.h for b in week1), 2),
        "PWL": round(min(b.l for b in week1), 2),
    }
    assert all(
        z["layer"] == "zones" and z["top"] > z["bottom"]
        for z in ov["boxes"]
        if z["layer"] == "zones"
    )
