"""Market context: NSE parsing, trading calendar, sectors vs Nifty, regime and the dashboard feed.
All NSE traffic is mocked; nothing here reaches the internet."""

from __future__ import annotations

import csv
import json
import math
from datetime import date, datetime, timedelta

import pytest
import responses

from app.market.calendar import TradingCalendar
from app.market.context import MarketContext, compute_regime
from app.market.nse import BASE, NseClient, NseError
from app.strategy.bars import DayBar


def row(index, last, prev, open_=None, wk=None, m1=None, adv=None, dec=None, unch=None, pe=None):
    return {
        "index": index,
        "key": "SECTORAL INDICES",
        "last": last,
        "previousClose": prev,
        "open": open_ or prev,
        "percentChange": round((last / prev - 1) * 100, 2),
        "variation": round(last - prev, 2),
        "oneWeekAgoVal": wk,
        "perChange30d": m1,
        "advances": adv,
        "declines": dec,
        "unchanged": unch,
        "pe": pe,
        "high": last,
        "low": prev,
        "yearHigh": last,
        "yearLow": prev,
        "perChange365d": 1.0,
    }


ALL = {
    "timestamp": "04-Dec-2026 15:40",
    "data": [
        row("NIFTY 50", 25698.9, 25648.5, 25677.65, 25607.2, 7.25, "19", "31", "0", "20.93"),
        row("NIFTY 500", 24066.25, 24049.25, adv="188", dec="311", unch="2"),
        row("INDIA VIX", 15.02, 15.31, wk=16.55),
        row("NIFTY IT", 32923.9, 32296.95, 32300, 32800, 2.69, "9", "1", "0", "28"),  # opened flat
        row("NIFTY PSU BANK", 7950, 7847.7, 7700, 7900, 15.6, "12", "0", "0", "8"),  # opened down
        row(
            "NIFTY CEMENT", 14031.65, 14287.35, 14400, 14600, 0.06, "1", "9", "0", "45"
        ),  # opened up
    ],
}
HOLIDAYS = {
    "CM": [
        {"tradingDate": "25-Dec-2026", "weekDay": "Friday", "description": "Christmas"},
        {"tradingDate": "08-Dec-2026", "weekDay": "Tuesday", "description": "Test holiday"},
        {"tradingDate": "13-Dec-2026", "weekDay": "Sunday", "description": "Weekend holiday"},
    ]
}


def parse(payload):
    """Run NseClient.all_indices' parsing on a canned payload."""
    c = NseClient()
    c.get_json = lambda path: payload  # type: ignore[method-assign]
    return c.all_indices()


class FakeNse:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, {"idx": 0, "hol": 0}

    def all_indices(self):
        self.calls["idx"] += 1
        if self.fail:
            raise NseError("NSE request failed (ConnectionError)")
        return parse(ALL)

    def holidays(self):
        self.calls["hol"] += 1
        if self.fail:
            raise NseError("NSE request failed (ConnectionError)")
        return [
            {
                "date": datetime.strptime(h["tradingDate"], "%d-%b-%Y").date().isoformat(),
                "day": h["weekDay"],
                "name": h["description"],
            }
            for h in HOLIDAYS["CM"]
        ]


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


# ------------------------------------------------------------------- NSE client
@responses.activate
def test_nse_client_parses_indices_and_holidays():
    responses.get(f"{BASE}/api/allIndices", json=ALL)
    responses.get(f"{BASE}/api/holiday-master?type=trading", json=HOLIDAYS)
    c = NseClient()
    d = c.all_indices()
    n = d["indices"]["NIFTY 50"]
    assert d["timestamp"] == "04-Dec-2026 15:40" and n["pct"] == 0.2 and n["pe"] == 20.93
    assert n["w1"] == round((25698.9 / 25607.2 - 1) * 100, 2) and n["adv"] == 19.0
    assert d["indices"]["INDIA VIX"]["pe"] is None
    assert [h["date"] for h in c.holidays()] == ["2026-12-08", "2026-12-13", "2026-12-25"]
    assert responses.calls[0].request.headers["User-Agent"].startswith("Mozilla/5.0")


@responses.activate
def test_nse_client_retries_once_after_403_and_reports_failures():
    responses.get(f"{BASE}/api/allIndices", status=403)
    responses.get(f"{BASE}/", body="<html></html>")
    responses.get(f"{BASE}/api/allIndices", json=ALL)
    assert "NIFTY 50" in NseClient().all_indices()["indices"]
    responses.replace(responses.GET, f"{BASE}/api/allIndices", body="not json")
    with pytest.raises(NseError, match="not JSON"):
        NseClient().all_indices()
    responses.replace(responses.GET, f"{BASE}/api/allIndices", json={"data": []})
    with pytest.raises(NseError, match="no index data"):
        NseClient().all_indices()


# ------------------------------------------------------------------- calendar
def cal(tmp_path, now, nse=None, enabled=True):
    return TradingCalendar(tmp_path, nse or FakeNse(), Clock(now), enabled)


def test_status_and_sessions(tmp_path):
    c = cal(tmp_path, datetime(2026, 12, 7, 10, 0))  # Monday 10:00
    assert c.status()["state"] == "open" and c.status()["next_session"] is None
    assert c.status(datetime(2026, 12, 7, 9, 5))["state"] == "pre-open"
    assert c.status(datetime(2026, 12, 7, 8, 0))["next_session"] == "2026-12-07"
    after = c.status(datetime(2026, 12, 7, 16, 0))
    assert (
        after["label"] == "Closed for the day" and after["next_session"] == "2026-12-09"
    )  # 8th is a holiday
    hol = c.status(datetime(2026, 12, 8, 11, 0))
    assert hol["state"] == "holiday" and hol["label"] == "Closed: Test holiday"
    assert c.status(datetime(2026, 12, 5, 11, 0))["label"] == "Closed (weekend)"
    assert c.last_closed_session(datetime(2026, 12, 7, 15, 31)) == date(2026, 12, 7)
    assert c.last_closed_session(datetime(2026, 12, 7, 15, 29)) == date(2026, 12, 4)
    assert c.last_closed_session(datetime(2026, 12, 9, 10, 0)) == date(2026, 12, 7)


def test_expiries_move_earlier_for_holidays(tmp_path):
    c = cal(tmp_path, datetime(2026, 12, 5, 11, 0))
    assert c.expiry("NIFTY") == date(2026, 12, 7)  # Tue 8th is a holiday -> Mon 7th
    assert c.expiry("NIFTY", date(2026, 12, 9)) == date(2026, 12, 15)
    assert c.expiry("BANKNIFTY") == date(2026, 12, 29)  # last Tuesday of December
    assert c.expiry("SENSEX") == date(2026, 12, 10)
    assert c.expiry("SENSEX", date(2026, 12, 24)) == date(2026, 12, 24)
    assert [h["date"] for h in c.upcoming_holidays(5)] == [
        "2026-12-08",
        "2026-12-25",
    ]  # Sunday left out


def test_holiday_list_is_cached_and_survives_nse_failures(tmp_path):
    nse = FakeNse()
    c = cal(tmp_path, datetime(2026, 12, 5, 11, 0), nse)
    c.holidays()
    c2 = cal(tmp_path, datetime(2026, 12, 5, 11, 0), FakeNse(fail=True))
    assert date(2026, 12, 25) in c2.holidays()  # read from the saved file, no new request
    assert nse.calls["hol"] == 1
    empty = cal(tmp_path / "x", datetime(2026, 12, 5, 11, 0), FakeNse(fail=True))
    assert (
        empty.holidays() == {}
        and "unavailable" in empty.source()
        and "ConnectionError" in empty.error
    )
    off = cal(tmp_path / "y", datetime(2026, 12, 5, 11, 0), enabled=False)
    assert off.is_trading_day(date(2026, 12, 8))  # no list: weekends only


# ------------------------------------------------------------------- sectors
def test_sectors_rank_against_nifty_and_since_the_open():
    ix = parse(ALL)["indices"]
    rows = MarketContext.sectors(ix)
    assert [r["label"] for r in rows] == ["IT", "PSU Bank", "Cement"]
    it, psu, cem = rows
    assert it["vs_nifty"] == round(it["pct"] - 0.2, 2) and cem["vs_nifty"] < 0
    # by the open: Cement (+0.79%) first, IT (+0.01%) second, PSU Bank (-1.88%) third
    assert (cem["rank_open"], it["rank_open"], psu["rank_open"]) == (1, 2, 3)
    assert (psu["climb"], it["climb"], cem["climb"]) == (1, 1, -2)
    b = MarketContext.broad(ix)
    assert b["breadth"] == {"index": "NIFTY 500", "adv": 188, "dec": 311, "unch": 2, "ratio": 0.6}
    assert b["vix"]["last"] == 15.02 and b["broad"]["Nifty 50"]["pct"] == 0.2


def test_snapshot_keeps_last_good_data_when_nse_fails(tmp_path):
    nse = FakeNse()
    mc = MarketContext(tmp_path, nse, clock=Clock(datetime(2026, 12, 7, 10, 0)))
    mc.sync = True
    s = mc.snapshot()
    assert s["error"] == "" and s["beating"] == 2 and s["calendar"]["open"]
    mc._idx = (0.0, mc._idx[1])  # expire the cache
    nse.fail = True
    s = mc.snapshot()
    assert s["stale"] and "ConnectionError" in s["error"] and len(s["sectors"]) == 3
    off = MarketContext(
        tmp_path / "o", FakeNse(), clock=Clock(datetime(2026, 12, 7, 10, 0)), enabled=False
    )
    off.sync = True
    assert off.snapshot()["error"] == "NSE lookups are turned off"


# -------------------------------------------------------------------- regime
def days(n, start=20000.0, step=10.0, wiggle=30.0):
    d0 = date(2025, 6, 2)
    out, px = [], start
    for k in range(n):
        px += step + (wiggle if k % 2 else -wiggle)
        out.append(DayBar(d0 + timedelta(days=k), px - 5, px + 40, px - 40, px))
    return out


def test_compute_regime_labels():
    up = compute_regime(days(120, step=25, wiggle=0), days(30, 14, 0, 0.5))
    assert (up["trend"], up["trendiness"]) == ("up", "trending") and up["er10"] == 1.0
    assert up["vix"]["level"] == "normal" and up["label"].startswith("Up · trending")
    chop = compute_regime(days(120, step=0, wiggle=40), [])
    assert chop["trendiness"] == "choppy" and "vix" not in chop
    down = compute_regime(days(120, start=30000, step=-25, wiggle=0), [])
    assert down["trend"] == "down"
    with pytest.raises(ValueError):
        compute_regime(days(30), [])


def write_month_cache(folder, n_days, start_px):
    folder.mkdir(parents=True, exist_ok=True)
    by_month: dict[str, list] = {}
    d, px, k = date(2026, 1, 1), start_px, 0
    while k < n_days:
        if d.weekday() < 5:
            for m in range(0, 375, 60):
                t = datetime(d.year, d.month, d.day, 9, 15) + timedelta(minutes=m)
                by_month.setdefault(f"{d:%Y-%m}", []).append(
                    [t.isoformat(), px, px + 5, px - 5, px + 1]
                )
            px += 1
            k += 1
        d += timedelta(days=1)
    for month, rows in by_month.items():
        with (folder / f"{month}.csv").open("w", newline="") as fh:
            csv.writer(fh).writerows(rows)


def test_regime_from_the_cache_without_dhan(tmp_path):
    write_month_cache(tmp_path / "cache" / "IDX_I-13", 150, 24000)
    write_month_cache(tmp_path / "cache" / "IDX_I-21", 150, 14)
    mc = MarketContext(tmp_path, FakeNse(), clock=Clock(datetime(2026, 9, 30, 16, 0)))
    mc.sync = True
    r = mc.regime(None)
    assert r["trend"] == "up" and r["sessions"] >= 60 and "cached months only" in r["source"]
    assert mc.regime(None) is r  # cached for the session
    assert math.isfinite(r["atr_pct"]) and r["vix"]["close"] > 0
    empty = MarketContext(tmp_path / "none", FakeNse(), clock=Clock(datetime(2026, 9, 30, 16, 0)))
    empty.sync = True
    assert empty.regime(None)["error"].startswith("Regime unavailable")


# ---------------------------------------------------------------- feed & page
@responses.activate
def test_api_feed_and_dashboard_card(client, app, logged_in, monkeypatch):
    from tests.test_routes import _mock_dashboard_apis

    svc = app.extensions["market"]
    monkeypatch.setattr(
        svc,
        "snapshot",
        lambda c: {"calendar": {"open": False}, "sectors": [], "got_client": c is not None},
    )
    assert client.get("/api/market/context").get_json()["got_client"] is True
    _mock_dashboard_apis()
    html = client.get("/").get_data(as_text=True)
    assert 'id="market"' in html and "Market context · NSE" in html and "market-context.js" in html
    assert 'data-range="w1"' in html and "Context only, not signals" in html


def test_feed_works_signed_out(client, app, monkeypatch):
    svc = app.extensions["market"]
    seen = {}
    monkeypatch.setattr(svc, "snapshot", lambda c: seen.setdefault("client", c) or {"ok": True})
    client.get("/api/market/context")
    assert seen["client"] is None
    json.dumps(seen, default=str)
