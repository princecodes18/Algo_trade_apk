"""The Markets page's "since the open" recorder. NSE is always faked: no internet."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import responses

from app.market.context import MarketContext
from app.market.markets import MarketsService
from app.market.news import NewsFeed
from app.market.nse import BASE, NseClient, NseError
from app.market.since_open import SinceOpen
from tests.test_markets_research import FakeNse


def ts(d: str, hm: str, s: int = 0) -> int:
    """IST wall-clock time as epoch seconds, the app's chart convention."""
    return int(datetime.fromisoformat(f"{d}T{hm}:{s:02d}").replace(tzinfo=UTC).timestamp())


class MovingClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class ChartNse(FakeNse):
    """FakeNse plus minute charts: AAA climbs, BBB slips, CCC has no chart."""

    def __init__(self, day: str, upto: str = "15:29") -> None:
        super().__init__()
        self.day, self.upto, self.chart_calls = day, upto, 0
        self.ltp = {"AAA": 105.0, "BBB": 99.0}

    def minutes(self, start: float, step: float):
        out, px = [], start
        for m in range(9 * 60 + 15, 15 * 60 + 30):
            hm = f"{m // 60:02d}:{m % 60:02d}"
            if hm > self.upto:
                break
            out.append([ts(self.day, hm), round(px, 2)])
            px += step
        return out

    def minute_prices(self, symbol, index=False):
        self.chart_calls += 1
        if index:
            return self.day, self.minutes(25677.65, 0.1)
        if symbol == "AAA":
            return self.day, self.minutes(100.0, 0.01)
        if symbol == "BBB":
            return self.day, self.minutes(100.0, -0.005)
        raise NseError("NSE returned no chart for CCC")


def make(tmp_path, now: datetime, nse=None):
    clock = MovingClock(now)
    nse = nse or ChartNse(now.date().isoformat())
    ctx = MarketContext(tmp_path, nse, clock=clock)
    m = MarketsService(
        tmp_path, ctx, nse=nse, news=NewsFeed(fetch=lambda u: ""), sleep=lambda s: None
    )
    so = SinceOpen(tmp_path, m, nse=nse, clock=clock, sleep=lambda s: None)
    so.sync = True
    return so, nse, clock, m


# ------------------------------------------------------------------- NSE client
@responses.activate
def test_minute_prices_keep_the_normal_market_minutes_only():
    d = "2026-12-04"
    pts = [
        [ts(d, "09:00", 59) * 1000, 1335.7, "PO", "0", "0"],  # pre-open: dropped
        [ts(d, "09:15", 0) * 1000, 1335.5, "NM", "-0.2", "-0.01"],
        [ts(d, "09:15", 59) * 1000, 1327.2, "NM", "-8.5", "-0.64"],  # same minute: last wins
        [ts(d, "09:16", 59) * 1000, 1330.0, "NM", "-5.7", "-0.43"],
        [ts(d, "15:20", 4) * 1000, 1290.0, "IC", "0", "0"],  # closing auction: indicative
        [ts(d, "15:31", 40) * 1000, 1341.6, "NM", "5.9", "0.44"],  # official close -> 15:30
        [ts(d, "15:56", 0) * 1000, 1341.6, "NM", "5.9", "0.44"],  # later repeats: dropped
    ]
    responses.get(
        BASE + "/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolChartData"
        "&symbol=M%26MEQN&days=1D",
        json={"identifier": "M&MEQN", "grapthData": pts},
    )
    responses.get(
        BASE + "/api/NextApi/apiClient?functionName=getGraphChart&type=NIFTY%2050&flag=1D",
        json={"data": {"grapthData": [[ts(d, "09:15") * 1000, 25598.25, "NM"]]}},
    )
    responses.get(
        BASE + "/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolChartData"
        "&symbol=NOPEEQN&days=1D",
        json={"identifier": "NOPEEQN"},
    )
    c = NseClient()
    assert c.minute_prices("M&M") == (
        d,
        [[ts(d, "09:15"), 1327.2], [ts(d, "09:16"), 1330.0], [ts(d, "15:30"), 1341.6]],
    )
    assert c.minute_prices("NIFTY 50", index=True) == (d, [[ts(d, "09:15"), 25598.25]])
    try:
        c.minute_prices("NOPE")
        raise AssertionError("expected NseError")
    except NseError:
        pass


# --------------------------------------------------------------------- recorder
def test_after_the_close_the_day_is_filled_in_once_and_kept(tmp_path):
    so, nse, clock, _ = make(tmp_path, datetime(2026, 12, 4, 16, 10))  # Friday, closed
    f = so.feed()
    assert f["session"] == "2026-12-04" and not f["live"]
    assert [s["sym"] for s in f["series"]] == ["AAA", "BBB"]  # strongest first; CCC had no chart
    aaa = f["series"][0]
    # measured from NSE's official open (100), not from the first minute's close
    assert aaa["points"][0] == [ts("2026-12-04", "09:15"), 0.0]
    assert aaa["pct"] == round((100 + 0.01 * 374) / 100 * 100 - 100, 2)
    assert f["nifty"][0] == [ts("2026-12-04", "09:15"), 0.0]  # open 25677.65 from all-indices
    assert f["t_open"] == ts("2026-12-04", "09:15") and f["error"] == ""
    assert f["sessions"] == ["2026-12-04"]
    saved = json.loads((tmp_path / "market" / "since_open" / "2026-12-04.json").read_text())
    assert saved["complete"] and len(saved["paths"]["AAA"]) == 375

    calls = nse.chart_calls
    clock.now = datetime(2026, 12, 5, 12, 0)  # Saturday: same session, nothing to fetch
    so.day = None  # a restart: read back from disk
    again = so.feed(since=ts("2026-12-04", "15:28"))
    assert nse.chart_calls == calls
    assert [len(s["points"]) for s in again["series"]] == [1, 1]  # only after `since`


def test_live_minutes_come_from_the_price_list_and_gaps_are_refilled(tmp_path):
    day = "2026-12-07"  # Monday
    nse = ChartNse(day, upto="10:59")
    so, nse, clock, m = make(tmp_path, datetime(2026, 12, 7, 11, 0, 20), nse)
    f = so.feed()  # first call: backfill to 10:59, then this minute from the price list
    assert f["live"] and f["session"] == day
    aaa = next(s for s in f["series"] if s["sym"] == "AAA")
    assert aaa["points"][-1] == [ts(day, "11:00"), 5.0]  # FNO list: AAA 105 from an open of 100
    assert len(aaa["points"]) == 106
    first = nse.chart_calls

    clock.now = datetime(2026, 12, 7, 11, 3, 5)  # 3 minutes later: no gap, no refetch
    m._cache.clear()
    f = so.feed(since=ts(day, "11:00"))
    assert nse.chart_calls == first
    assert [p[0] for p in next(s for s in f["series"] if s["sym"] == "AAA")["points"]] == [
        ts(day, "11:03")
    ]
    assert not f["backfill"]["running"]

    clock.now = datetime(2026, 12, 7, 12, 30)  # the page was closed for over an hour
    m._cache.clear()
    so.day["filled_at"] -= 3600  # and the last backfill is old
    nse.upto = "12:29"
    f = so.feed()
    assert nse.chart_calls > first
    aaa = next(s for s in f["series"] if s["sym"] == "AAA")
    times = [p[0] for p in aaa["points"]]
    assert ts(day, "12:00") in times and times[-1] == ts(day, "12:30")
    assert not json.loads((tmp_path / "market" / "since_open" / f"{day}.json").read_text())[
        "complete"
    ]  # only a backfill after the close completes the day


def test_nse_off_records_nothing(tmp_path):
    so, nse, _, m = make(tmp_path, datetime(2026, 12, 7, 11, 0))
    m.enabled = so.enabled = False
    f = so.feed()
    assert f["series"] == [] and nse.chart_calls == 0


def test_api_and_page(client, app, tmp_path):
    so, *_ = make(tmp_path, datetime(2026, 12, 4, 16, 10))
    app.extensions["since_open"] = so
    html = client.get("/markets").get_data(as_text=True)
    assert 'id="mk-so-chart"' in html and "since-open.js" in html and "lightweight-charts" in html
    f = client.get("/api/markets/since-open").get_json()
    assert f["session"] == "2026-12-04" and len(f["series"]) == 2
    old = client.get("/api/markets/since-open?session=2026-12-04").get_json()
    assert len(old["series"]) == 2  # the latest day is also readable by date
    assert client.get("/api/markets/since-open?session=2026-11-02").status_code == 404
    assert client.get("/api/markets/since-open?session=../x").status_code == 404
    assert client.get("/api/markets/since-open?since=abc").status_code == 200


def test_no_live_points_during_the_closing_auction(tmp_path):
    day = "2026-12-07"
    so, nse, clock, m = make(tmp_path, datetime(2026, 12, 7, 15, 19, 30), ChartNse(day, "15:18"))
    so.feed()
    clock.now = datetime(2026, 12, 7, 15, 25, 0)
    m._cache.clear()
    f = so.feed()
    aaa = next(s for s in f["series"] if s["sym"] == "AAA")
    assert aaa["points"][-1][0] == ts(day, "15:19")  # nothing from the auction minutes
    assert f["t_close"] == ts(day, "15:30")
