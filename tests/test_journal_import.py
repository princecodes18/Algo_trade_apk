"""Auto-journaling of Dhan trades: mapping, no duplicates, nothing lost, import route."""

from datetime import date, datetime

import responses

from app.discipline import estimate_charges
from app.journal_import import day_trades
from tests.conftest import API, csrf, logged_in  # noqa: F401  (fixture)
from tests.test_journal import day, japp, jc, post, trade  # noqa: F401  (fixtures)

D = date(2026, 12, 4)


def fill(oid, side, price, at, qty=65, sec="40001"):
    return {
        "orderId": oid,
        "securityId": sec,
        "exchangeSegment": "NSE_FNO",
        "customSymbol": "NIFTY 8 DEC 25200 CALL",
        "transactionType": side,
        "tradedQuantity": qty,
        "tradedPrice": price,
        "exchangeTime": f"{D} {at}",
    }


ROWS = [
    fill("1", "BUY", 100.0, "09:41:00"),
    fill("2", "SELL", 130.0, "09:55:00"),
    fill("3", "BUY", 90.0, "13:40:00"),  # still open: not journaled
]
STOP_ORDER = {
    "securityId": "40001",
    "exchangeSegment": "NSE_FNO",
    "transactionType": "SELL",
    "orderType": "STOP_LOSS",
    "triggerPrice": 88.0,
    "createTime": f"{D} 09:42:00",
}


def test_maps_closed_trades_with_stop_from_order_or_plan():
    (t,) = day_trades(ROWS, [STOP_ORDER], [], D)
    assert (t["time"], t["session"], t["direction"]) == ("09:41", "Morning killzone", "Long")
    assert (t["entry"], t["exit"], t["stop"], t["qty"]) == (100.0, 130.0, 88.0, 65.0)
    assert 0 < t["pnl"] < 30 * 65  # net of estimated charges
    assert day_trades(ROWS, [{**STOP_ORDER, "triggerPrice": 110.0}], [], D)[0]["stop"] is None
    plan = {"id": "P", "created": f"{D}T09:35:00", "side": "long", "stop": 85, "target": 145}
    (t,) = day_trades(ROWS, [STOP_ORDER], [{**plan, "qty": 65}], D)
    assert (t["stop"], t["tp1"]) == (85, 145)


def test_the_journal_gets_each_trades_broken_rules(japp, jc):  # noqa: F811
    (t,) = day_trades(ROWS, [STOP_ORDER], [], D)
    assert "entry has no setup, stop loss and target" in t["rules_broken"]
    plan = {"id": "P", "day": str(D), "created": f"{D}T09:35:00", "side": "long", "qty": 65}
    ok = {**plan, "stop": 85, "target": 145, "setup": "5m FVG", "symbol": ""}
    (clean,) = day_trades(ROWS, [], [ok], D)
    assert clean["rules_broken"] == []
    # written into the journal entry, and kept when the user saves the form
    j = japp.extensions["journal"]
    j.add_auto(D.isoformat(), [t])
    entry = j.entries()[0]
    saved = entry["trades"][0]
    assert saved["rules_broken"] == t["rules_broken"]
    post(
        jc, f"/api/journal/{entry['id']}", {**day({**saved, "notes": "x"}), "known": [saved["id"]]}
    )
    assert j.entries()[0]["trades"][0]["rules_broken"] == t["rules_broken"]


def super_order(oid, price, at="09:30:00"):
    return {
        "orderId": oid,
        "securityId": "40001",
        "exchangeSegment": "NSE_FNO",
        "transactionType": "BUY",
        "orderType": "LIMIT",
        "filledQty": 65,
        "createTime": f"{D} {at}",
        "legDetails": [
            {"legName": "STOP_LOSS_LEG", "price": price},
            {"legName": "TARGET_LEG", "price": 140.0},
        ],
    }


def test_stop_from_a_super_order():
    def stop(*orders):
        return day_trades(ROWS, list(orders), [], D)[0]["stop"]

    assert stop(super_order("1", 92.0)) == 92.0  # entry order ID, placed long before the fill
    assert stop(super_order("77", 93.0, "09:41:30")) == 93.0  # own ID, set while in the trade
    assert stop(super_order("77", 93.0)) is None  # own ID, from before the trade
    assert stop(super_order("3", 85.0, "09:50:00")) is None  # belongs to the next trade
    assert stop(super_order("1", 105.0)) is None  # moved past the entry: not the initial risk
    assert stop({**super_order("1", 92.0), "filledQty": 0}) is None


def test_auto_add_once_keeps_user_edits_and_deletions(japp, jc):  # noqa: F811
    j = japp.extensions["journal"]
    found = day_trades(ROWS, [], [], D)
    assert j.add_auto(D.isoformat(), found) == 1 and j.add_auto(D.isoformat(), found) == 0
    entry = j.entries()[0]
    auto = entry["trades"][0]
    edited = {**auto, "strategy": "Obsidian"}
    post(jc, f"/api/journal/{entry['id']}", {**day(edited), "known": [auto["id"]]})
    saved = j.entries()[0]["trades"][0]
    assert saved["strategy"] == "Obsidian" and saved["source_id"] == auto["source_id"]
    j.delete(entry["id"])
    assert j.add_auto(D.isoformat(), found) == 0  # deleted by the user: stays deleted
    assert j.add_auto(D.isoformat(), found, again=True) == 1  # unless they import it again


def test_a_hand_written_trade_is_not_doubled(japp, jc):  # noqa: F811
    j = japp.extensions["journal"]
    post(jc, "/api/journal", day(trade(time="09:43")))
    assert j.add_auto(D.isoformat(), day_trades(ROWS, [], [], D), again=True) == 0
    assert len(j.entries()[0]["trades"]) == 1


def test_saving_a_stale_form_keeps_trades_added_meanwhile(japp, jc):  # noqa: F811
    j = japp.extensions["journal"]
    j.add_auto(D.isoformat(), day_trades(ROWS, [], [], D))
    # a new entry typed before the auto one existed
    r = post(jc, "/api/journal", day(trade(time="11:00")))
    assert r.status_code == 201
    trades = j.entries()[0]["trades"]
    assert len(trades) == 2 and len({t["trade_id"] for t in trades}) == 2
    # an edit form opened before the auto trade arrived
    typed = next(t for t in trades if not t.get("source_id"))
    post(jc, f"/api/journal/{j.entries()[0]['id']}", {**day(typed), "known": [typed["id"]]})
    assert len(j.entries()[0]["trades"]) == 2


@responses.activate
def test_import_route_uses_trade_history_for_a_past_day(jc, logged_in):  # noqa: F811
    base = f"{API}/trades/{D}/{D}"
    responses.get(f"{base}/0", json=ROWS)
    responses.get(f"{base}/1", json=[])
    r = jc.post("/api/journal/import", json={"date": str(D)}, headers={"X-CSRF-Token": csrf(jc)})
    assert r.get_json()["added"] == 1
    assert jc.get("/api/journal").get_json()["entries"][0]["trades"][0]["exit"] == 130.0


def test_guard_journals_closed_trades(japp):  # noqa: F811
    guard = japp.extensions["risk_guard"]

    class Client:
        calls = 0

        def get_trades(self):
            return ROWS

        def get_orders(self):
            Client.calls += 1
            return [STOP_ORDER]

        def get_super_orders(self):
            return []

    now = datetime(2026, 12, 4, 15, 40)
    guard._check_discipline(Client(), now, False)
    guard._check_discipline(Client(), now, False)
    (entry,) = japp.extensions["journal"].entries()
    assert entry["trades"][0]["stop"] == 88.0 and Client.calls == 1  # orders read once


def test_net_pnl_is_realised_less_margin_only_when_flat(japp):  # noqa: F811
    guard = japp.extensions["risk_guard"]
    now = datetime(2026, 12, 4, 15, 0)

    class Client:
        def get_fund_limits(self):
            return {"utilizedAmount": 897.0}

    guard.pnl, guard.realized = -630.5, -630.5
    guard.positions = [{"netQty": 0}]
    guard._refresh_margin(Client(), now)
    s = guard.snapshot()
    assert s["net"] == -1527.5
    assert s["pnl"] == -630.5 and s["buffer"] == 1869.5  # the kill switch figure is Dhan's
    guard.positions = [{"netQty": 65}]
    guard._refresh_margin(Client(), now)
    assert guard.snapshot()["net"] is None  # a position is open: show the current P&L


def test_option_charges_match_dhans_brokerage_calculator():
    # NIFTY options, read off dhan.co/calculators/brokerage-calculator on 7 Dec 2026
    assert estimate_charges("NSE_FNO", 82 * 65, 92 * 65, 2, D) == 61.08
    assert estimate_charges("NSE_FNO", 150 * 650, 180 * 650, 2, D) == 315.77
