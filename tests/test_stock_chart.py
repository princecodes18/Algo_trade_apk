"""ICT chart for any NSE stock: Dhan's instrument list (faked here) and the chart pop-up."""

from __future__ import annotations

import pytest

from app.dhan.instruments import InstrumentError, StockMaster, parse_master, valid_symbol

HEADER = (
    "SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_EXPIRY_CODE,"
    "SEM_TRADING_SYMBOL,SEM_LOT_UNITS,SEM_CUSTOM_SYMBOL,SEM_EXPIRY_DATE,SEM_STRIKE_PRICE,"
    "SEM_OPTION_TYPE,SEM_TICK_SIZE,SEM_EXPIRY_FLAG,SEM_EXCH_INSTRUMENT_TYPE,SEM_SERIES,SM_SYMBOL_NAME"
)


def row(exch, sid, inst, sym, series="EQ", name=""):
    return f"{exch},E,{sid},{inst},0,{sym},1,{sym},,,,0.05,,ES,{series},{name}"


def master_lines(extra=600):
    lines = [
        HEADER,
        row("NSE", 2885, "EQUITY", "RELIANCE", name="RELIANCE INDUSTRIES LTD"),
        row("NSE", 99999, "EQUITY", "RELIANCE", series="BE", name="RELIANCE INDUSTRIES LTD"),
        row("NSE", 2031, "EQUITY", "M&M", name="MAHINDRA & MAHINDRA LTD"),
        row("NSE", 16669, "EQUITY", "BAJAJ-AUTO", name="BAJAJ AUTO LIMITED"),
        row("BSE", 500325, "EQUITY", "RELIANCE", name="RELIANCE INDUSTRIES LTD"),
        row("NSE", 35001, "OPTIDX", "NIFTY-Dec2026-25000-CE", series="NA"),
        row("NSE", 1, "EQUITY", "BAD SYMBOL"),
    ]
    lines += [
        row("NSE", 100000 + i, "EQUITY", f"STOCK{i}", name=f"Filler {i} Ltd") for i in range(extra)
    ]
    return lines


def test_the_master_keeps_nse_equities_and_prefers_the_eq_series():
    rows = parse_master(master_lines(extra=0))
    assert rows == {
        "RELIANCE": {"sid": "2885", "name": "RELIANCE INDUSTRIES LTD"},  # EQ over BE, NSE only
        "M&M": {"sid": "2031", "name": "MAHINDRA & MAHINDRA LTD"},
        "BAJAJ-AUTO": {"sid": "16669", "name": "BAJAJ AUTO LIMITED"},
    }
    assert valid_symbol("M&M") and valid_symbol("3MINDIA")
    assert not valid_symbol("<script>") and not valid_symbol("") and not valid_symbol("A" * 21)


def test_the_list_is_downloaded_once_and_cached(tmp_path):
    calls = []

    def fetch(url, timeout):
        calls.append(url)
        return iter(master_lines())

    m = StockMaster(tmp_path, fetch=fetch)
    assert m.resolve("reliance") == ("2885", "NSE_EQ", "EQUITY")
    assert m.resolve("NOPE") is None and m.resolve("../etc") is None
    assert [r["sym"] for r in m.search("relia")] == ["RELIANCE"]
    assert [r["sym"] for r in m.search("mahindra")] == ["M&M"]  # by company name
    again = StockMaster(tmp_path, fetch=fetch)  # a restart reads the saved copy
    assert again.resolve("BAJAJ-AUTO") == ("16669", "NSE_EQ", "EQUITY") and len(calls) == 1


def test_a_bad_download_is_reported_and_not_saved(tmp_path):
    m = StockMaster(tmp_path, fetch=lambda url, t: iter(master_lines(extra=0)))  # too few rows
    with pytest.raises(InstrumentError, match="only 3 NSE stocks"):
        m.resolve("RELIANCE")
    assert not (tmp_path / "market" / "dhan_nse_equity.json").exists()
    with pytest.raises(InstrumentError, match="lookups are off"):
        StockMaster(tmp_path, enabled=False).resolve("RELIANCE")


@pytest.fixture
def stocks(app, tmp_path):
    m = StockMaster(tmp_path / "m", fetch=lambda url, t: iter(master_lines()))
    app.extensions["stocks"] = m
    app.extensions["ict_chart"].data.stocks = m
    return m


def test_the_chart_resolves_indices_and_stocks(app, stocks):
    data = app.extensions["ict_chart"].data
    assert data.instrument("NIFTY") == ("13", "IDX_I", "INDEX")
    assert data.instrument("RELIANCE") == ("2885", "NSE_EQ", "EQUITY")
    with pytest.raises(ValueError, match="Unknown symbol NOPE"):
        data.instrument("NOPE")


def test_symbol_search_and_chart_api_checks(client, logged_in, stocks):
    d = client.get("/api/ict/symbols?q=baj").get_json()
    assert d["stocks"] == [{"sym": "BAJAJ-AUTO", "name": "BAJAJ AUTO LIMITED"}]
    assert client.get("/api/ict/chart?symbol=%3Cx%3E").status_code == 400
    r = client.get("/api/ict/chart?symbol=NOPE")
    assert r.status_code == 400 and "Unknown symbol NOPE" in r.get_json()["error"]


def test_the_chart_page_opens_a_stock_and_has_an_embed_mode(client):
    html = client.get("/chart?symbol=reliance&embed=1").get_data(as_text=True)
    assert 'data-symbol="RELIANCE"' in html and "tv-embed" in html and 'data-embed="1"' in html
    html = client.get("/chart?symbol=%3Cscript%3E").get_data(as_text=True)
    assert 'data-symbol=""' in html and "tv-embed" not in html  # a bad symbol is dropped


def test_stock_lists_load_the_chart_popup(client):
    for page in ("/markets", "/research?sym=HCLTECH"):
        assert "chart-popup.js" in client.get(page).get_data(as_text=True), page
