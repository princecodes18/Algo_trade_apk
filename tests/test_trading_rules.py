"""The nine trading rules (app/trading_rules.py): each one, plus the pre-trade gate.

All loss and profit figures are after estimated charges. The app places no orders, so entry
rules are checked on the trade book (breaks) and by `check_entry` before any entry.
"""

from datetime import date, datetime, timedelta

import pytest
import responses

from app.discipline import (
    DEFAULT_RULES,
    Discipline,
    build_trades,
    check_entry,
    evaluate,
    is_expiry_day,
    parse_fills,
)
from tests.conftest import API
from tests.test_discipline import DAY, round_trip, row, wired  # noqa: F401
from tests.test_risk_guard import FakeDhan, changes

TUE = DAY + timedelta(days=1)  # NIFTY weekly expiry day
NOW = datetime.combine(DAY, datetime.min.time()).replace(hour=10, minute=0)
TICKET = {"setup": "5m FVG", "stop": 90.0, "target": 130.0}


def plan(created: str = "09:00:00", day: date = DAY, symbol: str = "", **kw) -> dict:
    return {
        "id": f"P{created}{symbol}",
        "day": day.isoformat(),
        "created": f"{day} {created}",
        "symbol": symbol,
        "qty": 650,
        **TICKET,
        **kw,
    }


def run(rows, day_pnl=None, plans=None, rules=None, now=None, peak_hint=0.0):
    r = {**DEFAULT_RULES, **(rules or {})}
    trades = build_trades(parse_fills(rows))
    return evaluate(trades, day_pnl, r, plans, 10_000, now, peak_hint)


def breaks(s, i=0) -> str:
    return " | ".join(s["trades"][i]["breaks"])


def test_numbers_come_from_one_config():
    r = DEFAULT_RULES
    assert (r["daily_loss_limit"], r["profit_lock_at"], r["profit_floor"]) == (3000, 5000, 2500)
    assert (r["max_trades"], r["hard_max_trades"], r["extra_trade_if_positive"]) == (3, 3, False)
    assert (r["max_open_qty"], r["expiry_max_qty"]) == (325, 130)
    assert (r["cooldown_after_loss_min"], r["cooldown_after_two_losses_min"]) == (10, 30)
    assert (r["earliest_entry"], r["last_entry"]) == ("09:30", "11:00")


def test_old_saved_rules_cannot_override_the_config(tmp_path):
    d = tmp_path / "discipline"
    d.mkdir()
    (d / "settings.json").write_text('{"rules": {"max_trades": 9}, "enforce": false}')
    assert Discipline(tmp_path).rules["max_trades"] == 3


# 1 -- daily loss limit, after charges
def test_loss_limit_counts_charges():
    near = run(round_trip("10:00:00", "10:05:00", -44))  # -2,860 gross, about -2,910 net
    assert near["stop"] is None
    over = run(round_trip("10:00:00", "10:05:00", -46))  # -2,990 gross, about -3,040 net
    assert over["stop"]["rule"] == "net_loss" and over["booked"] > -3000


def test_loss_limit_on_an_open_trade_uses_the_live_pnl():
    open_trade = [row("10:00:00", "BUY", 65, 100.0)]
    assert run(open_trade, day_pnl=-2900)["stop"] is None
    assert run(open_trade, day_pnl=-3000)["stop"]["rule"] == "net_loss"


# 2 -- profit lock
def test_profit_lock_stops_at_the_floor_after_reaching_five_thousand():
    up = round_trip("10:00:00", "10:05:00", 90)  # about +5,800 net
    assert run(up)["stop"] is None
    s = run(up + round_trip("10:20:00", "10:25:00", -52, sid="40002"))  # about +2,400 net
    assert s["stop"]["rule"] == "floor" and "2,500" in s["stop"]["reason"]


def test_profit_lock_needs_the_five_thousand_first():
    s = run(
        round_trip("10:00:00", "10:05:00", 50) + [row("10:20:00", "BUY", 65, 100.0, "40002")], 2400
    )
    assert s["stop"] is None  # peak never reached 5,000, so falling to 2,400 is allowed


def test_profit_lock_sees_a_peak_made_inside_one_open_trade():
    open_trade = [row("10:00:00", "BUY", 65, 100.0)]
    assert run(open_trade, day_pnl=2500, peak_hint=5100)["stop"]["rule"] == "floor"
    assert run(open_trade, day_pnl=2600, peak_hint=5100)["stop"] is None


def test_the_day_peak_is_kept_across_polls_and_restarts(tmp_path):
    d = Discipline(tmp_path)
    open_trade = [row("10:00:00", "BUY", 65, 100.0)]
    d.update(NOW, open_trade, 5200, 10_000)
    again, _ = Discipline(tmp_path).update(NOW + timedelta(seconds=15), open_trade, 2500, 10_000)
    assert again["stop"]["rule"] == "floor"


# 3 -- three trades, flat to flat, one entry order
def test_max_three_trades_and_the_gate_refuses_a_fourth():
    rows = (
        round_trip("10:00:00", "10:02:00", 3)
        + round_trip("10:20:00", "10:22:00", 3, sid="40002")
        + round_trip("10:40:00", "10:42:00", 3, sid="40003")
    )
    s = run(rows)
    assert s["trades_allowed"] == 3 and s["stop"]["rule"] == "trades"
    trades = build_trades(parse_fills(rows))
    order = {"security_id": "40004", "segment": "NSE_FNO", "side": "BUY", "qty": 65, **TICKET}
    why = check_entry(order, trades, NOW.replace(hour=10, minute=50))
    assert any("day is over" in w for w in why) and any("trade limit" in w for w in why)


def test_a_second_entry_order_is_an_add_and_a_losing_add_is_named():
    losing = [
        row("10:00:00", "BUY", 65, 100.0),
        row("10:05:00", "BUY", 65, 95.0),  # below the entry: adding to a loser
        row("10:20:00", "SELL", 130, 100.0),
    ]
    s = run(losing)
    assert "added to the position (2 entry orders)" in breaks(s)
    assert "added to a losing position" in breaks(s)
    winning = [losing[0], row("10:05:00", "BUY", 65, 105.0), losing[2]]
    s = run(winning)
    assert "added to the position" in breaks(s) and "losing position" not in breaks(s)
    scaled = [row("10:00:00", "BUY", 130, 100.0), row("10:05:00", "SELL", 65, 101.0), losing[2]]
    assert "added" not in breaks(run(scaled))  # scaling out is not an add


# 4 -- five lots open at once; no adding to a loser
def test_five_lots_open_at_once_across_contracts():
    ok = [row("10:00:00", "BUY", 325, 100.0)]
    assert "maximum" not in breaks(run(ok))
    big = [row("10:00:00", "BUY", 390, 100.0)]
    assert "390 qty open at once is above the 325 maximum" in breaks(run(big))
    two = [row("10:00:00", "BUY", 195, 100.0), row("10:10:00", "BUY", 195, 100.0, sid="40002")]
    s = run(two)
    assert "maximum" not in breaks(s, 0) and "390 qty" in breaks(s, 1)


# 5 -- cooldowns
def test_cooldown_after_a_loss_is_ten_minutes():
    loss = round_trip("10:00:00", "10:05:00", -5)
    early = loss + [row("10:14:00", "BUY", 65, 100.0, "40002")]
    on_time = loss + [row("10:15:00", "BUY", 65, 100.0, "40002")]
    assert "10-minute cooldown after 1 loss" in breaks(run(early), 1)
    assert "cooldown" not in breaks(run(on_time), 1)


def test_cooldown_after_two_losses_in_a_row_is_thirty_minutes():
    two = round_trip("10:00:00", "10:02:00", -5) + round_trip("10:15:00", "10:17:00", -5, "40002")
    early = two + [row("10:40:00", "BUY", 65, 100.0, "40003")]
    on_time = two + [row("10:47:00", "BUY", 65, 100.0, "40003")]
    assert "30-minute cooldown after 2 loss" in breaks(run(early), 2)
    assert "cooldown" not in breaks(run(on_time), 2)


def test_a_win_ends_the_streak_and_no_cooldown_follows_a_win():
    win = round_trip("10:00:00", "10:02:00", 8)
    assert "cooldown" not in breaks(run(win + [row("10:03:00", "BUY", 65, 100.0, "40002")]), 1)


def test_the_planner_waits_out_the_cooldown():
    loss = round_trip("10:00:00", "10:05:00", -5)
    s = run(loss, now=NOW.replace(minute=8))
    assert not s["can_trade"] and "cooldown until 10:15" in s["wait"]
    assert run(loss, now=NOW.replace(minute=15))["can_trade"]


# 6 -- setup, stop, target; no call with a put
def test_every_entry_needs_a_setup_stop_and_target():
    rows = round_trip("10:00:00", "10:05:00", 2)
    assert "no setup, stop loss and target" in breaks(run(rows))
    bare = plan("09:50:00", setup="")
    assert "no setup, stop loss and target" in breaks(run(rows, plans=[bare]))
    assert "no setup" not in breaks(run(rows, plans=[plan("09:50:00")]))


def test_the_gate_refuses_an_entry_without_setup_stop_or_target():
    order = {"security_id": "40001", "segment": "NSE_FNO", "side": "BUY", "qty": 65}
    assert any("no setup" in w for w in check_entry(order, [], NOW))
    assert check_entry({**order, **TICKET}, [], NOW) == []
    assert any("no setup" in w for w in check_entry({**order, **TICKET, "stop": 0}, [], NOW))


def test_never_a_call_and_a_put_at_once():
    put = {**row("10:10:00", "BUY", 65, 100.0, "40002"), "tradingSymbol": "NIFTY-Dec2026-40002-PE"}
    both = [row("10:00:00", "BUY", 65, 100.0), put]
    assert "call and a put" in breaks(run(both), 1)
    after_exit = [
        *round_trip("10:00:00", "10:05:00", 1),
        {**put, "exchangeTime": f"{DAY} 10:30:00"},
    ]
    assert "call and a put" not in breaks(run(after_exit), 1)
    trades = build_trades(parse_fills(both[:1]))
    order = {"security_id": "40002", "segment": "NSE_FNO", "side": "BUY", "qty": 65, **TICKET}
    assert any(
        "call and a put" in w
        for w in check_entry({**order, "symbol": "NIFTY 26000 PUT"}, trades, NOW)
    )
    assert not any(
        "call and a put" in w
        for w in check_entry({**order, "symbol": "NIFTY 26000 CALL"}, trades, NOW)
    )


# 7 -- not before 09:30 unless planned before the open
def test_no_entry_before_0930_unless_planned_before_the_open():
    early = round_trip("09:20:00", "09:25:00", 1)
    assert "before 09:30" in breaks(run(early))
    assert "before 09:30" not in breaks(run(early, plans=[plan("08:45:00")]))
    assert "before 09:30" in breaks(run(early, plans=[plan("09:16:00")]))  # made after the open
    assert "before 09:30" in breaks(run(early, plans=[plan("08:45:00", symbol="BANKNIFTY")]))
    assert "before 09:30" not in breaks(run(round_trip("09:30:00", "09:35:00", 1)))


# 8 -- expiry day: two lots
def test_expiry_day_allows_two_lots():
    assert is_expiry_day(TUE) and not is_expiry_day(DAY)
    ok = run([row("10:00:00", "BUY", 130, 100.0, day=TUE)])
    assert "expiry" not in breaks(ok)
    three = run([row("10:00:00", "BUY", 195, 100.0, day=TUE)])
    assert "195 qty on an expiry day is above the 130 maximum" in breaks(three)
    assert "expiry" not in breaks(run([row("10:00:00", "BUY", 195, 100.0)]))  # Monday: 5 lots ok


def test_a_holiday_moved_expiry_can_be_listed():
    rules = {"extra_expiry_dates": [DAY.isoformat()]}
    assert "expiry day" in breaks(run([row("10:00:00", "BUY", 195, 100.0)], rules=rules))


# 9 -- no new trades after 11:00, configurable
def test_no_new_trades_after_eleven_and_it_is_configurable():
    late = round_trip("11:01:00", "11:05:00", 1)
    assert "entered after 11:00" in breaks(run(late))
    assert "after" not in breaks(run(round_trip("11:00:00", "11:05:00", 1)))
    assert "entered after" not in breaks(run(late, rules={"last_entry": "12:00"}))
    s = run([], now=NOW.replace(hour=11, minute=1))
    assert not s["can_trade"] and "no new trades after 11:00" in s["wait"]
    assert run([], now=NOW.replace(hour=11, minute=1), rules={"last_entry": "12:00"})["can_trade"]
    why = check_entry(
        {"security_id": "1", "segment": "NSE_FNO", "side": "BUY", "qty": 65, **TICKET},
        [],
        NOW.replace(hour=11, minute=5),
    )
    assert "entered after 11:00" in why


# the clean case, and enforcement through the existing kill path
def test_a_clean_trade_has_no_breaks():
    s = run(round_trip("10:00:00", "10:05:00", 2), plans=[plan("09:55:00")])
    assert s["trades"][0]["breaks"] == [] and s["breaks"] == 0


@responses.activate
def test_net_loss_is_enforced_by_the_existing_kill_sequence(wired):  # noqa: F811
    g, d = wired
    d.set_enforce(True, DAY)
    FakeDhan(pnl_open=0, realized=-3000, open_qty=0).install()
    responses.add(responses.GET, f"{API}/trades", json=round_trip("09:35:00", "09:45:00", -46))
    g.tick()
    assert changes() == ["DELETE /orders/111", "POST /killswitch?killSwitchStatus=ACTIVATE"]
    assert d.status["stop"]["rule"] == "net_loss"


@responses.activate
def test_the_trade_limit_and_loss_limit_are_enforced_even_in_shadow_mode(wired):  # noqa: F811
    g, d = wired
    assert not d.enforcing(DAY)  # the switch is off, the hard rules act anyway
    FakeDhan(pnl_open=0, realized=-3000, open_qty=0).install()
    responses.add(responses.GET, f"{API}/trades", json=round_trip("09:35:00", "09:45:00", -46))
    g.tick()
    assert changes() == ["DELETE /orders/111", "POST /killswitch?killSwitchStatus=ACTIVATE"]


@responses.activate
def test_closing_the_third_trade_triggers_the_kill_switch_in_shadow_mode(wired):  # noqa: F811
    g, d = wired
    FakeDhan(pnl_open=0, realized=30, open_qty=0).install()
    rows = (
        round_trip("09:35:00", "09:40:00", 1)
        + round_trip("09:50:00", "09:55:00", 1, sid="40002")
        + round_trip("10:00:00", "10:05:00", 1, sid="40003")
    )
    responses.add(responses.GET, f"{API}/trades", json=rows)
    g.tick()
    assert changes() == ["DELETE /orders/111", "POST /killswitch?killSwitchStatus=ACTIVATE"]
    assert d.status["stop"]["rule"] == "trades" and d.status["enforce"] is True


@responses.activate
def test_two_trades_and_a_small_loss_do_not_trigger_anything(wired):  # noqa: F811
    g, _ = wired
    FakeDhan(pnl_open=0, realized=-400, open_qty=0).install()
    rows = round_trip("09:35:00", "09:40:00", -3) + round_trip("10:00:00", "10:05:00", -3, "40002")
    responses.add(responses.GET, f"{API}/trades", json=rows)
    g.tick()
    assert changes() == []


def test_the_numbers_are_json_ready():
    import json

    json.dumps(DEFAULT_RULES)
    assert pytest.approx(DEFAULT_RULES["max_open_qty"]) == 5 * 65
