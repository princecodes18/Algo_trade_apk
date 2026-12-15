"""Headline explainer (rules only). NSE and news are faked: nothing reaches the internet."""

from __future__ import annotations

from datetime import UTC, datetime

from app.market.explain import EVENTS, TERMS, NewsExplainer, events_in, terms_in, tone
from tests.test_markets_research import services


def names(xs):
    return [x["term"] if isinstance(x, dict) else x.name for x in xs]


def test_rules_read_real_headlines():
    t = "RBI Rate Hike Hits Borrowers, Five Public Sector Banks Raise Lending Rates By 50 Bps"
    assert names(events_in(t)) == ["Interest rates going up", "A bank changing its lending rate"]
    assert names(terms_in(t)) == [
        "RBI",
        "Interest-rate hike / cut",
        "PSU (public sector undertaking)",
        "Lending rate (MCLR / repo-linked rate)",
        "Basis point (bps)",
    ]
    t = "GE Vernova T&D India Share Price Falls 3.5% Despite Sensex and Nifty Gains"
    assert names(events_in(t)) == ["A stock's own price move"]  # not a market-wide move
    assert tone(t) == {"label": "mixed", "positive": ["gains"], "negative": ["falls"]}
    t = "HCL Tech Q2 net profit jumps 10% YoY, margins expand; declares dividend"
    assert names(events_in(t)) == ["Quarterly results", "Corporate action"]
    assert "YoY (year on year)" in names(terms_in(t)) and tone(t)["label"] == "positive"
    assert tone("Sun Pharma gets USFDA warning letter")["label"] == "negative"
    assert events_in("Something unusual happened today") == []


def test_every_learn_link_is_https_and_every_rule_has_text():
    for t in TERMS:
        assert t.meaning and t.why and t.learn
        assert all(link["url"].startswith("https://") for link in t.learn), t.key
    assert all(e.text and e.name for e in EVENTS)


class FakeSinceOpen:
    """Minute prices for 2026-12-07 keyed like the recorder (IST wall clock as UTC epoch)."""

    def __init__(self):
        def t(hm):
            return int(datetime.fromisoformat(f"2026-12-07T{hm}").replace(tzinfo=UTC).timestamp())

        self.day = {
            "session": "2026-12-07",
            "paths": {"HCLTECH": {t("10:00"): 1400.0, t("10:30"): 1407.0, t("10:59"): 1428.0}},
            "nifty": {t("10:00"): 25600.0, t("10:59"): 25651.2},
        }


def explainer(tmp_path):
    nse, ctx, m, r = services(tmp_path)
    return NewsExplainer(m, r, FakeSinceOpen(), clock=lambda: datetime(2026, 12, 7, 11, 0))


def test_explain_links_the_underlying_and_its_moves(tmp_path):
    ex = explainer(tmp_path)
    d = ex.explain(
        "HCL Technologies Q2 net profit jumps 10% YoY",
        source="Mint",
        published="2026-12-07T04:40:00+00:00",  # 10:10 IST
        link="https://news.google.com/rss/articles/abc",
        context="sector:IT",
    )
    assert d["events"][0]["name"] == "Quarterly results"
    kinds = [(a["kind"], a.get("sym") or a.get("label")) for a in d["assets"]]
    assert kinds == [("sector", "IT"), ("stock", "HCLTECH")]  # listed under IT, named in it
    hcl = d["assets"][1]
    assert hcl["why"] == "named in the headline" and hcl["since"]["pct"] == 2.0  # 1400 -> 1428
    assert d["market"]["since"]["pct"] == 0.2  # 25600 -> 25651.2
    assert d["session_note"].startswith("Published 10:10 IST during the 07 Dec session")
    assert d["session"] == {"date": "2026-12-07", "live": True}
    assert d["link"].startswith("https://") and "not from the article" in d["caveat"]


def test_explain_adds_the_sectors_that_usually_react(tmp_path):
    ex = explainer(tmp_path)
    d = ex.explain(
        "RBI announces jumbo rate hike of 50 bps",
        published="2026-12-06T10:00:00+05:30",
        link="http://insecure.example/x",
    )
    labels = [a["label"] for a in d["assets"] if a["kind"] == "sector"]
    assert labels[:3] == ["Bank", "PSU Bank", "Fin Services"]
    assert d["link"] == ""  # only https links are passed on
    assert d["session_note"].startswith("Published 06 Dec, 10:00 IST, before the 07 Dec session")
    d = ex.explain("Shares of HCLTECH rally", context="stock:hcltech")
    assert d["assets"][0]["sym"] == "HCLTECH" and d["assets"][0]["since"] is None  # no time given


def test_api_and_pages(client, app, tmp_path):
    app.extensions["news_explainer"] = explainer(tmp_path)
    assert client.get("/api/news/explain").status_code == 400
    r = client.get("/api/news/explain?title=Sensex%20falls%20as%20FIIs%20sell&context=market")
    d = r.get_json()
    assert r.status_code == 200 and d["events"][0]["name"] == "Foreign investor flows"
    assert {"FII / FPI", "Sensex"} <= set(names(d["terms"]))
    for page in ("/markets", "/research?sym=HCLTECH"):
        assert "news-popup.js" in client.get(page).get_data(as_text=True)


def test_a_headline_after_the_close_is_not_credited_with_the_days_move(tmp_path):
    nse, ctx, m, r = services(tmp_path)
    ex = NewsExplainer(
        m, r, FakeSinceOpen(), clock=lambda: datetime(2026, 12, 5, 18, 0)
    )  # Saturday
    d = ex.explain("Banks raise lending rates", published="2026-12-05T16:47:00+05:30")
    assert d["session"] == {"date": "2026-12-04", "live": False}
    assert "after the 04 Dec session closed" in d["session_note"]
    assert "not a reaction to it" in d["session_note"]
