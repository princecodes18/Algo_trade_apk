"""Journal analytics (win rate, profit factor, drawdown, VaR, streaks) and key market events."""

from datetime import date, datetime, timedelta

from app.analytics import analyse, journal_trades
from app.market import events
from tests.test_journal import day, japp, jc, post, trade  # noqa: F401  (fixtures)

TODAY = date(2026, 12, 7)


def t(d, pnl, r=None, time="10:00"):
    return {"date": d, "time": time, "pnl": float(pnl), "r": r, "instrument": "NIFTY"}


def test_analyse_counts_wins_losses_drawdown_and_streaks():
    trades = [
        t("2026-12-01", 1000, 2.0),
        t("2026-12-02", -500, -1.0),
        t("2026-12-02", -500, -1.0, "11:00"),
        t("2026-12-03", 2000, 3.0),
        t("2026-12-04", -400),
        t("2026-12-07", 600),
    ]
    a = analyse(trades, TODAY, "30d", capital=100000, risk_per_trade=800, loss_limit=950)
    assert a["trades"] == 6 and a["wins"] == 3 and a["losses"] == 3
    assert a["net"] == 2200 and a["win_rate"] == 50.0
    assert a["profit_factor"] == round(3600 / 1400, 2)
    assert a["max_dd"] == 1000 and a["peak"] == 2200 and a["peak_trade"] == 6
    assert a["max_dd_pct"] == round(
        1000 / (100000 + 1000) * 100, 2
    )  # from the peak before the fall
    assert (a["best_streak"], a["worst_streak"]) == (1, 2)
    assert a["avg_r"] == 0.75 and a["days"] == 5
    assert a["sharpe"] is not None and a["var95"] is not None and a["var95"] < 0
    assert a["within_limit"] == (-a["var95"] <= 950)
    assert [p["cum"] for p in a["curve"]] == [1000, 500, 0, 2000, 1600, 2200]
    assert a["risk_per_trade_pct"] == 0.8 and a["small_sample"]


def test_analyse_filters_by_range_and_handles_empty_and_few_days():
    trades = [t("2026-11-01", 500), t("2026-12-06", -200), t("2026-12-07", 300)]
    assert analyse(trades, TODAY, "7d")["trades"] == 2
    assert analyse(trades, TODAY, "all")["trades"] == 3
    few = analyse(trades, TODAY, "all")
    assert few["sharpe"] is None and few["var95"] is None and few["within_limit"]
    empty = analyse([], TODAY, "30d")
    assert empty["trades"] == 0 and "net" not in empty
    only_losses = analyse([t("2026-12-07", -100)], TODAY)
    assert only_losses["profit_factor"] == 0 and only_losses["half_kelly_pct"] is None


def test_journal_trades_skips_trades_without_pnl():
    entries = [{"date": "2026-12-04", "trades": [{"pnl": 10, "time": "09:30"}, {"pnl": None}]}]
    assert [x["pnl"] for x in journal_trades(entries)] == [10.0]


def test_analytics_route_reads_the_journal(jc):  # noqa: F811
    post(jc, "/api/journal", day(trade(), trade(time="10:15", pnl="-500")))
    a = jc.get("/api/journal/analytics?range=all&capital=50000").get_json()
    assert a["trades"] == 2 and a["net"] == 806.5 and a["capital"] == 50000
    assert a["risk_per_trade"] == 800
    assert jc.get("/api/journal/analytics?range=bogus").get_json()["range"] == "30d"


class FakeCalendar:
    holidays = {date(2026, 12, 14)}

    def is_trading_day(self, d):
        return d.weekday() < 5 and d not in self.holidays

    def expiry(self, key, today):
        return today + timedelta(days=(1 - today.weekday()) % 7)  # next Tuesday


def test_events_merge_sort_and_shift_cpi_past_holidays():
    ev = events.upcoming(FakeCalendar(), datetime(2026, 12, 7, 9, 0), limit=10)
    rows = [(r["date"], r["time"], r["tag"]) for r in ev["items"]]
    assert rows[:3] == [
        ("2026-12-08", "15:30", "expiry"),
        ("2026-12-10", "00:30", "global"),
        ("2026-12-15", "16:00", "macro"),  # 12 Dec is a Saturday, 14 Dec a holiday here
    ]
    assert rows == sorted(rows)
    assert all(r[0] <= "2027-01-21" for r in rows)  # 45-day horizon
    assert not ev["stale"]
    assert len(events.upcoming(FakeCalendar(), datetime(2026, 12, 7, 9, 0), limit=2)["items"]) == 2


def test_events_drop_past_ones_and_flag_a_stale_file():
    later = events.upcoming(FakeCalendar(), datetime(2026, 12, 10, 1, 0))
    assert all(
        r["title"] != "US FOMC rate decision" or r["date"] > "2026-12-10" for r in later["items"]
    )
    assert events.upcoming(FakeCalendar(), datetime(2027, 3, 1, 9, 0))["stale"]
