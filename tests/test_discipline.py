"""Trading discipline: flat-to-flat trades, daily rules, planner, shadow / enforced modes."""

from datetime import date, timedelta

import pytest
import responses

from app import create_app
from app.config import TestConfig
from app.dhan import TokenManager
from app.discipline import Discipline, build_trades, evaluate, parse_fills, plan_trade
from app.risk_guard import DailyLossGuard, ist_now
from tests.conftest import API, csrf
from tests.test_risk_guard import MON_1000, Clock, FakeDhan, changes

DAY = MON_1000.date()


def row(
    t: str,
    side: str,
    qty: int,
    price: float,
    sid: str = "40001",
    oid: str | None = None,
    day: date = DAY,
    seg: str = "NSE_FNO",
) -> dict:
    """A Dhan trade book row (one fill)."""
    return {
        "orderId": oid or f"{sid}{t.replace(':', '')}{side[0]}",
        "securityId": sid,
        "tradingSymbol": f"NIFTY-Dec2026-{sid}-CE",
        "exchangeSegment": seg,
        "transactionType": side,
        "tradedQuantity": qty,
        "tradedPrice": price,
        "exchangeTime": f"{day.isoformat()} {t}",
    }


def round_trip(
    t_in: str, t_out: str, pnl_per_unit: float, sid: str = "40001", qty: int = 65, day: date = DAY
) -> list[dict]:
    return [
        row(t_in, "BUY", qty, 100.0, sid, day=day),
        row(t_out, "SELL", qty, 100.0 + pnl_per_unit, sid, day=day),
    ]


def status_for(rows, day_pnl=None, plans=None):
    return evaluate(build_trades(parse_fills(rows)), day_pnl, None, plans)


# ------------------------------------------------------------- flat to flat
def test_adding_and_scaling_out_is_one_trade():
    rows = [
        row("09:20:00", "BUY", 65, 100.0),
        row("09:21:00", "BUY", 65, 104.0),  # adds to the same position
        row("09:25:00", "SELL", 65, 110.0),  # scales out
        row("09:30:00", "SELL", 65, 112.0),  # flat: the trade ends here
        row("09:40:00", "BUY", 65, 90.0, sid="40002"),
    ]
    trades = build_trades(parse_fills(rows))
    assert [t.n for t in trades] == [1, 2]
    first = trades[0]
    assert first.qty == 130 and first.closed is not None and len(first.orders) == 4
    assert first.pnl == pytest.approx(65 * (110 + 112) - 65 * (100 + 104))
    assert trades[1].is_open and trades[1].pnl is None


def test_a_reversing_fill_closes_the_trade_and_opens_the_next():
    trades = build_trades(
        parse_fills([row("09:20:00", "BUY", 65, 100.0), row("09:25:00", "SELL", 130, 105.0)])
    )
    assert len(trades) == 2
    assert trades[0].side == "long" and trades[0].pnl == pytest.approx(65 * 5)
    assert trades[1].side == "short" and trades[1].is_open and trades[1].qty == 65


def test_rows_without_time_or_quantity_are_skipped():
    bad = [
        {**row("09:20:00", "BUY", 65, 100.0), "exchangeTime": "NA", "createTime": ""},
        {**row("09:21:00", "BUY", 0, 100.0)},
    ]
    assert parse_fills(bad) == []


def test_charges_are_estimated_per_closed_trade():
    t = build_trades(parse_fills(round_trip("09:20:00", "09:30:00", 10)))[0]
    assert 40 < t.charges < 80  # 2 orders x Rs 20 brokerage plus statutory charges
    assert t.net == pytest.approx(t.pnl - t.charges)


# ------------------------------------------------------------------- rules
def test_three_trades_with_the_day_down_end_the_day():
    rows = (
        round_trip("09:20:00", "09:25:00", 10)
        + round_trip("09:40:00", "09:45:00", -5, sid="40002")
        + round_trip("10:00:00", "10:05:00", -8, sid="40003")
    )
    s = status_for(rows)
    assert s["trades_allowed"] == 3 and s["stop"]["rule"] == "trades"
    assert s["stop"]["time"] == "10:05:00" and not s["can_trade"]


def test_never_a_fourth_trade_even_when_the_day_is_up():
    rows = (
        round_trip("09:20:00", "09:25:00", 10)
        + round_trip("09:40:00", "09:45:00", 5, sid="40002")
        + round_trip("10:00:00", "10:05:00", 4, sid="40003")
    )
    s = status_for(rows)
    assert s["trades_allowed"] == 3 and s["stop"]["rule"] == "trades" and not s["can_trade"]


def test_opening_past_the_hard_maximum_ends_the_day_while_trades_are_open():
    rows = [row(f"09:3{i}:00", "BUY", 65, 100.0, sid=f"4000{i}") for i in range(5)]
    s = status_for(rows, day_pnl=-200.0)
    assert s["stop"]["rule"] == "trades" and s["stop"]["time"] == "09:33:00"
    assert "trade 4 opened" in s["stop"]["reason"] and not s["can_trade"]
    assert status_for(rows[:3])["stop"] is None  # 3 open trades are within the maximum


def test_three_losses_end_the_day_and_later_trades_are_flagged():
    rows = (
        round_trip("09:20:00", "09:25:00", -3)
        + round_trip("09:40:00", "09:45:00", -3, sid="40002")
        + round_trip("10:00:00", "10:05:00", -3, sid="40003")
        + round_trip("10:30:00", "10:35:00", 5, sid="40004")
    )  # revenge trade
    s = status_for(rows)
    assert s["stop"]["rule"] == "losses" and s["losses"] == 3
    late = s["trades"][3]["breaks"]
    assert any("after the day ended" in b for b in late)


def test_profit_floor_after_five_thousand():
    up = round_trip("09:20:00", "09:30:00", 100)  # +6,500 gross
    s = status_for(up)
    assert s["peak"] > 5000 and s["floor"] == 2500 and s["stop"] is None
    s = status_for(up + round_trip("09:40:00", "09:50:00", -62, sid="40002"))  # booked ~2,400 net
    assert s["stop"]["rule"] == "floor"
    # an open trade dragging the day back to the floor ends it too
    s = status_for(up + [row("09:40:00", "BUY", 65, 100.0, sid="40002")], day_pnl=2500)
    assert s["stop"]["rule"] == "floor" and s["stop"]["time"] is None


def test_loss_limit_is_shown_but_left_to_the_loss_guard():
    s = status_for(round_trip("09:20:00", "09:30:00", -10), day_pnl=-2600)
    assert s["stop"]["rule"] == "loss_limit"  # the guard's own (gross) limit, 2,500 here


def test_oversized_loss_and_plan_tickets():
    plans = [
        {"id": "P1", "created": f"{DAY} 09:10:00", "symbol": "", "qty": 65},
        {"id": "P2", "created": f"{DAY} 09:00:00", "symbol": "", "qty": 65},
    ]
    rows = (
        round_trip("09:20:00", "09:30:00", -20)  # loss 1,300 > 950 x 1.1
        + round_trip("09:40:00", "09:50:00", 5, sid="40002", qty=130)
    )
    s = status_for(rows, plans=plans)
    first, second = s["trades"]
    assert first["plan_id"] == "P1"
    assert any("above the ₹950 maximum risk" in b for b in first["breaks"])
    assert second["plan_id"] is None and "no plan ticket before entry" in second["breaks"]
    plans.append({"id": "P3", "created": f"{DAY} 09:35:00", "symbol": "", "qty": 65})
    s = status_for(rows, plans=plans)
    assert s["trades"][1]["plan_id"] == "P3"
    assert "size 130 is above the plan's 65" in s["trades"][1]["breaks"]


# ----------------------------------------------------------------- planner
def test_planner_sizes_from_the_rupee_risk():
    p = plan_trade(120, 110, 65, risk=800)
    assert (p["lots"], p["qty"], p["risk"], p["target"], p["reward"]) == (1, 65, 650, 150, 1950)
    assert p["ok"] and p["side"] == "long"
    assert plan_trade(120, 117, 65, risk=800)["lots"] == 4  # 195 a lot


def test_planner_allows_one_lot_up_to_the_maximum_and_refuses_beyond():
    p = plan_trade(120, 106, 65, risk=800)  # 910 a lot
    assert p["lots"] == 1 and "within the ₹950 maximum" in p["warnings"][0]
    p = plan_trade(120, 100, 65, risk=800)  # 1,300 a lot
    assert p["lots"] == 0 and not p["ok"]
    with pytest.raises(ValueError, match="can't be above"):
        plan_trade(120, 110, 65, risk=1000)
    with pytest.raises(ValueError):
        plan_trade(120, 120, 65)


def test_planner_warns_when_three_losses_pass_the_daily_limit():
    p = plan_trade(120, 106, 65, risk=950)
    assert any("daily loss limit" in w for w in p["warnings"])


# ----------------------------------------------------------------- service
def test_enforcement_on_at_once_and_off_only_from_tomorrow(tmp_path):
    d = Discipline(tmp_path)
    assert not d.enforcing(DAY)
    d.set_enforce(True, DAY)
    assert d.enforcing(DAY)
    assert "goes off tomorrow" in d.set_enforce(False, DAY)
    assert d.enforcing(DAY) and not d.enforcing(DAY + timedelta(days=1))
    assert Discipline(tmp_path).enforcing(DAY)  # saved
    d.set_enforce(True, DAY)
    assert d.enforcing(DAY + timedelta(days=1))  # turning it back on cancels the switch-off


def test_update_writes_the_ledger_and_decisions_once(tmp_path):
    d = Discipline(tmp_path)
    rows = (
        round_trip("09:20:00", "09:25:00", -3)
        + round_trip("09:40:00", "09:45:00", -3, sid="40002")
        + round_trip("10:00:00", "10:05:00", -3, sid="40003")
    )
    now = MON_1000.replace(hour=10, minute=6)
    _, reason = d.update(now, rows, -600, 2500)
    assert reason == "3 losing trades"
    _, again = d.update(now + timedelta(seconds=15), rows, -600, 2500)
    assert again is None
    ledger = (tmp_path / "discipline" / "ledger.jsonl").read_text("utf-8").splitlines()
    assert len(ledger) == 3
    assert len(Discipline(tmp_path)._ledger_ids) == 3  # survives a restart
    old = round_trip("09:20:00", "09:25:00", 5, day=DAY - timedelta(days=1))
    status, _ = d.update(now, old, 0, 2500)
    assert status["trades_used"] == 0  # yesterday's fills are ignored


# ------------------------------------------------------- loss guard wiring
@pytest.fixture
def wired(tmp_path, logged_in):
    clock = Clock(MON_1000.replace(hour=10, minute=6))
    d = Discipline(tmp_path / "data")
    g = DailyLossGuard(
        tmp_path / "data",
        TokenManager(logged_in),
        {"DHAN_API_BASE_URL": API},
        clock=clock,
        sleep=lambda s: None,
        discipline=d,
    )
    g.enabled = False  # isolate the discipline rules from the loss limit
    return g, d


def three_losses() -> list[dict]:
    return (
        round_trip("09:20:00", "09:25:00", -3)
        + round_trip("09:40:00", "09:45:00", -3, sid="40002")
        + round_trip("10:00:00", "10:05:00", -3, sid="40003")
    )


@responses.activate
def test_shadow_mode_only_logs(wired):
    g, _ = wired  # the profit lock follows the switch (the trade and loss limits do not)
    FakeDhan(pnl_open=0, realized=2400, open_qty=0).install()
    rows = round_trip("09:20:00", "09:25:00", 90) + round_trip(
        "09:40:00", "09:45:00", -52, sid="40002"
    )
    responses.add(responses.GET, f"{API}/trades", json=rows)
    g.tick()
    assert changes() == []  # nothing sent to the account
    msgs = [e["msg"] for e in g.snapshot()["events"]]
    assert any("shadow mode: would stop trading now" in m for m in msgs)


@responses.activate
def test_enforced_mode_runs_the_kill_sequence(wired):
    g, d = wired
    d.set_enforce(True, DAY)
    fake = FakeDhan(pnl_open=0, realized=-600, open_qty=0)
    fake.install()
    responses.add(responses.GET, f"{API}/trades", json=three_losses())
    g.tick()
    assert changes() == ["DELETE /orders/111", "POST /killswitch?killSwitchStatus=ACTIVATE"]
    assert fake.kill == "ACTIVATE" and g.snapshot()["triggered_today"]
    g.clock.now += timedelta(minutes=5)
    n = len(changes())
    g.tick()
    assert len(changes()) == n  # once the kill switch is on, nothing more


@responses.activate
def test_enforced_mode_leaves_the_loss_limit_to_the_guard(wired):
    g, d = wired
    d.set_enforce(True, DAY)
    FakeDhan(pnl_open=0, realized=-2600, open_qty=0).install()
    responses.add(responses.GET, f"{API}/trades", json=round_trip("09:20:00", "09:30:00", -40))
    g.tick()
    assert changes() == []


# ------------------------------------------------------------------ routes
@pytest.fixture
def dc_app(tmp_path, logged_in):
    return create_app(TestConfig, TOKEN_FILE=logged_in, DATA_DIR=tmp_path / "data")


@responses.activate
def test_status_api_reads_the_trade_book(dc_app):
    today = ist_now().date()
    FakeDhan(pnl_open=0, realized=325, open_qty=0).install()
    responses.add(
        responses.GET, f"{API}/trades", json=round_trip("09:20:00", "09:30:00", 5, day=today)
    )
    r = dc_app.test_client().get("/api/discipline")
    d = r.get_json()
    assert r.status_code == 200 and d["status"]["trades_used"] == 1
    assert d["status"]["booked"] == 325 and d["enforce"] is False and d["nifty_lot"] > 0
    assert changes() == []


def test_plan_api_needs_csrf_and_saves_tickets(dc_app):
    c = dc_app.test_client()
    body = {
        "entry": 120,
        "stop": 110,
        "lot_size": 65,
        "risk": 800,
        "symbol": "NIFTY 25850 CE",
        "setup": "5m FVG after sweep",
    }
    assert c.post("/api/discipline/plan", json=body).status_code == 400  # no CSRF
    h = {"X-CSRF-Token": csrf(c)}
    r = c.post("/api/discipline/plan", json=body, headers=h).get_json()
    assert r["plan"]["qty"] == 65 and "ticket" not in r
    r = c.post("/api/discipline/plan", json={**body, "save": True}, headers=h).get_json()
    assert r["ticket"]["symbol"] == "NIFTY 25850 CE" and r["ticket"]["setup"]
    no_setup = c.post("/api/discipline/plan", json={**body, "save": True, "setup": ""}, headers=h)
    assert no_setup.status_code == 400 and "setup" in no_setup.get_json()["error"]
    d = dc_app.extensions["discipline"]
    assert len(d.plans_for(ist_now().date())) == 1
    bad = c.post("/api/discipline/plan", json={**body, "risk": 2000}, headers=h)
    assert bad.status_code == 400 and "can't be above" in bad.get_json()["error"]


def test_enforce_route_needs_confirmation(dc_app):
    c = dc_app.test_client()
    t = csrf(c)
    d = dc_app.extensions["discipline"]
    c.post("/discipline/enforce", data={"_csrf": t, "enforce": "on"})
    assert not d.enforce
    c.post("/discipline/enforce", data={"_csrf": t, "enforce": "on", "confirm": "yes"})
    assert d.enforcing(ist_now().date())
    c.post("/discipline/enforce", data={"_csrf": t})
    assert d.enforcing(ist_now().date())  # off only from tomorrow


@responses.activate
def test_dashboard_has_the_discipline_card(dc_app):
    responses.get(f"{API}/profile", json={"dhanClientId": "1000000001"})
    responses.get(f"{API}/fundlimit", json={})
    responses.get(f"{API}/holdings", json=[])
    responses.get(f"{API}/positions", json=[])
    html = dc_app.test_client().get("/").get_data(as_text=True)
    assert 'id="discipline"' in html and "discipline.js" in html
    assert "Enforce these rules on my Dhan account" in html
