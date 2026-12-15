"""Daily loss guard + kill switch, against a mocked Dhan API (never the real account)."""

import json
import time as _time
from datetime import datetime, timedelta

import pytest
import responses

from app import create_app
from app.config import TestConfig
from app.dhan import DhanAPIError, TokenManager
from app.dhan.client import _looks_like_error
from app.dhan.risk import NO_PROFIT_EXIT, DhanRiskClient, kill_switch_state
from app.risk_guard import BACKUP_DELAY, POLL_LIVE, DailyLossGuard
from tests.conftest import API, csrf

MON_1000 = datetime(2026, 11, 23, 10, 0, 0)  # a Monday, market open


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


# Dhan's real answer to a positive lossValue (data/risk/actions.log, 2026-12-03).
LIVE_POSITIVE_LOSS_REPLY = {
    "strategyId": "0",
    "message": "Invalid Request, Loss Amount Cannot Be Greater Than Zero",
    "status": "ERROR",
}


class FakeDhan:
    """Stateful mock: positions go flat after DELETE /positions; records every call."""

    def __init__(self, pnl_open: float = -2600.0, realized: float = 0.0, open_qty: int = 65):
        self.open_qty = open_qty
        self.unrealized = pnl_open
        self.realized = realized
        self.orders = [
            {"orderId": "111", "orderStatus": "PENDING"},
            {"orderId": "222", "orderStatus": "TRADED"},
        ]
        self.kill = "DEACTIVATE"
        self.pnl_exit = {"pnlExitStatus": "INACTIVE"}
        self.flatten_on_exit = True

    def install(self) -> None:
        responses.add_callback(responses.GET, f"{API}/positions", self._positions)
        responses.add_callback(responses.DELETE, f"{API}/positions", self._exit_all)
        responses.add_callback(responses.GET, f"{API}/orders", self._orders)
        responses.add_callback(responses.DELETE, f"{API}/orders/111", self._cancel)
        responses.add_callback(responses.GET, f"{API}/killswitch", self._kill_status)
        responses.add_callback(responses.POST, f"{API}/killswitch", self._kill_set)
        responses.add_callback(responses.GET, f"{API}/pnlExit", self._pnl_get)
        responses.add_callback(responses.POST, f"{API}/pnlExit", self._pnl_set)
        responses.add_callback(responses.DELETE, f"{API}/pnlExit", self._pnl_stop)

    def _json(self, body):
        return 200, {}, json.dumps(body)

    def _positions(self, req):
        return self._json(
            [
                {
                    "tradingSymbol": "NIFTY-Dec2026-25150-CE",
                    "securityId": "40001",
                    "productType": "INTRADAY",
                    "netQty": self.open_qty,
                    "realizedProfit": self.realized,
                    "unrealizedProfit": self.unrealized if self.open_qty else 0.0,
                }
            ]
        )

    def _exit_all(self, req):
        if self.flatten_on_exit:
            self.realized += self.unrealized
            self.unrealized, self.open_qty = 0.0, 0
        return self._json({"status": "SUCCESS", "message": "All positions exited"})

    def _orders(self, req):
        return self._json(self.orders)

    def _cancel(self, req):
        self.orders[0]["orderStatus"] = "CANCELLED"
        return self._json({"orderId": "111", "orderStatus": "CANCELLED"})

    def _kill_status(self, req):
        return self._json({"dhanClientId": "1000000001", "killSwitchStatus": self.kill})

    def _kill_set(self, req):
        assert "killSwitchStatus=ACTIVATE" in req.url
        if self.open_qty or any(o["orderStatus"] == "PENDING" for o in self.orders):
            return 400, {}, json.dumps({"errorCode": "DH-906", "errorMessage": "Open positions"})
        already = self.kill == "ACTIVATE"
        self.kill = "ACTIVATE"
        # live replies (data/risk/actions.log): sentences, not the documented ACTIVATE value
        msg = "Kill Switch is already activated" if already else "Kill Switch Activated"
        return self._json({"dhanClientId": "1000000001", "killSwitchStatus": msg})

    def _pnl_get(self, req):
        return self._json(self.pnl_exit)

    def _pnl_set(self, req):
        body = json.loads(req.body)
        if not body.get("dhanClientId"):  # the real API refuses this (seen live: DH-905)
            return (
                400,
                {"Content-Type": "application/json"},
                json.dumps({"errorCode": "DH-905", "errorMessage": "dhanClientId is required"}),
            )
        if body["lossValue"] > 0:  # live reply on 2026-12-03, HTTP 200 with status ERROR
            return self._json(LIVE_POSITIVE_LOSS_REPLY)
        self.pnl_exit = {
            "pnlExitStatus": "ACTIVE",
            "loss": body["lossValue"],
            "profit": body["profitValue"],
            "enable_kill_switch": body["enableKillSwitch"],
        }
        return self._json({"pnlExitStatus": "ACTIVE", "message": "configured"})

    def _pnl_stop(self, req):
        self.pnl_exit = {"pnlExitStatus": "DISABLED"}
        return self._json({"pnlExitStatus": "DISABLED"})


def calls(method: str | None = None) -> list[str]:
    out = []
    for c in responses.calls:
        path = c.request.url.replace(API, "")
        if method is None or c.request.method == method:
            out.append(f"{c.request.method} {path}")
    return out


def changes() -> list[str]:
    return [c for c in calls() if not c.startswith("GET")]


@pytest.fixture
def guard_env(tmp_path, logged_in):
    clock = Clock(MON_1000)

    def make(enabled=True, limit=2500.0):
        g = DailyLossGuard(
            tmp_path / "data",
            TokenManager(logged_in),
            {"DHAN_API_BASE_URL": API},
            clock=clock,
            sleep=lambda s: None,
        )
        g.enabled, g.loss_limit = enabled, limit
        return g

    return clock, make


# ------------------------------------------------------------------ client
@responses.activate
def test_risk_client_endpoints(logged_in):
    fake = FakeDhan()
    fake.install()
    c = DhanRiskClient(TokenManager(logged_in).load(), base_url=API)
    assert [o["orderId"] for o in c.open_orders()] == ["111"]
    c.set_pnl_exit(2500)
    body = json.loads(responses.calls[-1].request.body)
    assert body == {
        "dhanClientId": "1000000001",
        "profitValue": NO_PROFIT_EXIT,
        "lossValue": -2500.0,
        "productType": ["INTRADAY", "DELIVERY"],
        "enableKillSwitch": True,
    }
    c.exit_all_positions()
    assert c.kill_switch_status() == "DEACTIVATE"
    assert changes() == ["POST /pnlExit", "DELETE /positions"]
    assert not hasattr(c, "deactivate_kill_switch")


@responses.activate
def test_pnl_exit_without_client_id_is_refused_like_live_dhan(logged_in):
    # Regression: until 2026-11-28 the body had no dhanClientId and Dhan refused every call.
    fake = FakeDhan()
    fake.install()
    session = TokenManager(logged_in).load()
    c = DhanRiskClient(session, base_url=API)
    c.client_id = ""
    with pytest.raises(DhanAPIError, match="dhanClientId is required"):
        c.set_pnl_exit(2500)
    c.client_id = session.client_id
    assert c.set_pnl_exit(2500)["pnlExitStatus"] == "ACTIVE"


@responses.activate
def test_positive_loss_value_is_an_error_not_a_reply(logged_in):
    # Regression: on 2026-12-03 Dhan refused 149 positive lossValues with HTTP 200 and
    # status ERROR, and the client logged each refusal as a normal response.
    FakeDhan().install()
    c = DhanRiskClient(TokenManager(logged_in).load(), base_url=API)
    body = {
        "dhanClientId": c.client_id,
        "profitValue": NO_PROFIT_EXIT,
        "lossValue": 2500.0,
        "productType": ["INTRADAY"],
        "enableKillSwitch": True,
    }
    with pytest.raises(DhanAPIError, match="Loss Amount Cannot Be Greater Than Zero"):
        c._send("POST", "/pnlExit", body)
    assert c.set_pnl_exit(2500)["pnlExitStatus"] == "ACTIVE"  # sent as -2500
    assert c.set_pnl_exit(-2500)["pnlExitStatus"] == "ACTIVE"  # either sign is accepted


def test_status_error_bodies_count_as_errors():
    assert _looks_like_error(LIVE_POSITIVE_LOSS_REPLY)
    assert _looks_like_error({"status": "failure", "remarks": "x"})
    assert _looks_like_error({"errorCode": "DH-905", "errorMessage": "Invalid IP"})
    assert not _looks_like_error({"status": "SUCCESS", "message": "All positions exited"})
    assert not _looks_like_error({"pnlExitStatus": "ACTIVE", "message": "configured"})
    assert not _looks_like_error([{"status": "ERROR"}])


@pytest.mark.parametrize(
    ("raw", "state"),
    [
        ("ACTIVATE", "ACTIVATE"),
        ("Kill Switch Activated", "ACTIVATE"),
        ("Kill Switch is already activated", "ACTIVATE"),
        ("DEACTIVATE", "DEACTIVATE"),
        ("Kill Switch Deactivated", "DEACTIVATE"),
        (None, None),
    ],
)
def test_kill_switch_state_reads_live_sentences(raw, state):
    assert kill_switch_state(raw) == state


# ------------------------------------------------------------------ guard
@responses.activate
def test_disabled_guard_only_tracks_pnl(guard_env):
    clock, make = guard_env
    FakeDhan(pnl_open=-5000).install()
    g = make(enabled=False)
    for _ in range(20):
        g.tick()
        clock.now += timedelta(seconds=3)
    s = g.snapshot()
    assert s["pnl"] == -5000 and s["open_positions"][0]["qty"] == 65
    assert changes() == []  # read-only when off


@responses.activate
def test_arms_dhan_pnl_exit_once_per_day_in_market_hours(guard_env):
    clock, make = guard_env
    fake = FakeDhan(pnl_open=-100)
    fake.install()
    clock.now = MON_1000.replace(hour=8, minute=59)
    g = make()
    g.tick()
    assert changes() == []  # before 09:00
    clock.now = MON_1000
    g.tick()
    g.tick()
    assert changes() == ["POST /pnlExit"]
    assert g.snapshot()["armed_today"] and fake.pnl_exit["loss"] == -2500.0
    clock.now = MON_1000 + timedelta(days=1)
    g.tick()
    assert changes() == ["POST /pnlExit", "POST /pnlExit"]  # Dhan resets it daily
    clock.now = MON_1000 + timedelta(days=5)  # Saturday
    g.tick()
    assert len(changes()) == 2


@responses.activate
def test_guard_stays_live_until_the_1545_fno_close(guard_env):
    clock, make = guard_env
    FakeDhan(pnl_open=-100).install()
    clock.now = MON_1000.replace(hour=15, minute=44)
    g = make()
    assert g.tick() == POLL_LIVE  # live: the backup check runs
    assert changes() == ["POST /pnlExit"]


@responses.activate
def test_backup_waits_then_exits_and_activates_kill_switch(guard_env):
    clock, make = guard_env
    fake = FakeDhan(pnl_open=-2600)
    fake.pnl_exit = {"pnlExitStatus": "ACTIVE"}
    fake.install()
    g = make()
    g.state.update(armed_day=MON_1000.date().isoformat(), armed_limit=2500.0)
    g.tick()
    assert changes() == []  # breach noticed, Dhan's own rule gets the first go
    clock.now += BACKUP_DELAY - timedelta(seconds=1)
    g.tick()
    assert changes() == []
    clock.now += timedelta(seconds=2)
    g.tick()
    assert changes() == [
        "DELETE /orders/111",
        "DELETE /positions",
        "POST /killswitch?killSwitchStatus=ACTIVATE",
    ]
    s = g.snapshot()
    assert s["kill_active"] and s["triggered_today"] and s["pnl"] == -2600
    assert s["open_positions"] == []
    clock.now += timedelta(minutes=5)
    g.tick()
    assert len(changes()) == 3  # never runs twice in a day
    log = [json.loads(x) for x in (g.dir / "actions.log").read_text().splitlines()]
    assert [r["action"] for r in log] == [
        "cancel_order",
        "exit_all_positions",
        "activate_kill_switch",
    ]


@responses.activate
def test_loss_exactly_at_limit_does_not_trigger(guard_env):
    clock, make = guard_env
    FakeDhan(pnl_open=-2500).install()
    g = make()
    g.state.update(armed_day=MON_1000.date().isoformat(), armed_limit=2500.0)
    for _ in range(15):
        g.tick()
        clock.now += timedelta(seconds=3)
    assert changes() == []


@responses.activate
def test_realised_loss_with_nothing_open_just_activates_kill_switch(guard_env):
    clock, make = guard_env
    fake = FakeDhan(pnl_open=0, realized=-2700, open_qty=0)
    fake.orders = []
    fake.install()
    g = make()
    g.state.update(armed_day=MON_1000.date().isoformat(), armed_limit=2500.0)
    g.tick()
    assert changes() == ["POST /killswitch?killSwitchStatus=ACTIVATE"]


@responses.activate
def test_positions_still_open_means_no_kill_switch_call(guard_env):
    clock, make = guard_env
    fake = FakeDhan(pnl_open=-3000)
    fake.flatten_on_exit = False  # exit orders not filled
    fake.install()
    g = make()
    g.state.update(armed_day=MON_1000.date().isoformat(), armed_limit=2500.0)
    g.tick()
    clock.now += BACKUP_DELAY + timedelta(seconds=1)
    g.tick()
    assert "POST /killswitch?killSwitchStatus=ACTIVATE" not in changes()
    assert "still open" in g.snapshot()["error"]
    assert not g.snapshot()["kill_active"]


@responses.activate
def test_turning_guard_off_stops_dhan_pnl_exit(guard_env):
    clock, make = guard_env
    FakeDhan(pnl_open=-100).install()
    g = make(enabled=False)
    msg = g.set_settings(True, 2500)
    assert "Dhan will exit all positions" in msg and changes() == ["POST /pnlExit"]
    msg = g.set_settings(False, 2500)
    assert changes() == ["POST /pnlExit", "DELETE /pnlExit"]
    with pytest.raises(ValueError):
        g.set_settings(True, 100)


# ------------------------------------------------------------------ routes
@pytest.fixture
def risk_app(tmp_path, logged_in):
    app = create_app(TestConfig, TOKEN_FILE=logged_in, DATA_DIR=tmp_path / "data")
    guard = app.extensions["risk_guard"]
    guard.clock = Clock(MON_1000)
    guard.sleep = lambda s: None
    return app


@responses.activate
def test_manual_kill_needs_csrf_and_confirmation(risk_app):
    FakeDhan(pnl_open=-400).install()
    client = risk_app.test_client()
    assert client.post("/risk/kill", data={"confirm": "yes"}).status_code == 400  # no CSRF
    token = csrf(client)
    client.post("/risk/kill", data={"_csrf": token})
    assert changes() == []  # no confirmation, nothing sent
    r = client.post("/risk/kill", data={"_csrf": token, "confirm": "yes"})
    assert r.status_code == 302
    guard = risk_app.extensions["risk_guard"]
    for _ in range(100):  # the sequence runs in a background thread
        if guard.snapshot()["kill_active"]:
            break
        _time.sleep(0.05)
    assert changes() == [
        "DELETE /orders/111",
        "DELETE /positions",
        "POST /killswitch?killSwitchStatus=ACTIVATE",
    ]
    assert all("DEACTIVATE" not in c for c in calls())


@responses.activate
def test_settings_route_and_status_api(risk_app):
    FakeDhan(pnl_open=-100).install()
    client = risk_app.test_client()
    token = csrf(client)
    r = client.post("/risk/settings", data={"_csrf": token, "enabled": "on", "loss_limit": "2500"})
    assert r.status_code == 302 and changes() == ["POST /pnlExit"]
    s = client.get("/api/risk/status").get_json()
    assert s["enabled"] is True and s["loss_limit"] == 2500 and s["armed_today"] is True
    saved = json.loads((risk_app.config["DATA_DIR"] / "risk" / "settings.json").read_text())
    assert saved == {"enabled": True, "loss_limit": 2500.0}
    client.post("/risk/settings", data={"_csrf": token, "enabled": "on", "loss_limit": "50"})
    assert client.get("/api/risk/status").get_json()["loss_limit"] == 2500  # rejected


@responses.activate
def test_dashboard_shows_risk_card(risk_app):
    responses.get(f"{API}/profile", json={"dhanClientId": "1000000001"})
    responses.get(f"{API}/fundlimit", json={})
    responses.get(f"{API}/holdings", json=[])
    responses.get(f"{API}/positions", json=[])
    html = risk_app.test_client().get("/").get_data(as_text=True)
    assert "Kill switch: stop trading for today" in html
    assert "Yes, exit everything and stop trading today" in html
    assert 'name="loss_limit"' in html and 'value="2500"' in html


@responses.activate
def test_guard_reports_a_refused_pnl_exit_instead_of_arming(guard_env):
    clock, make = guard_env
    fake = FakeDhan(pnl_open=-100)
    fake._pnl_set = lambda req: fake._json(LIVE_POSITIVE_LOSS_REPLY)  # Dhan refuses every set
    fake.install()
    g = make()
    g.tick()
    s = g.snapshot()
    assert not s["armed_today"]
    assert "Loss Amount Cannot Be Greater Than Zero" in s["error"]
    assert fake.pnl_exit["pnlExitStatus"] == "INACTIVE"
