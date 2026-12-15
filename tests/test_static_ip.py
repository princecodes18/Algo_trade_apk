"""Static-IP check for Dhan's order APIs (kill switch), against fakes only."""

from __future__ import annotations

import json
from datetime import datetime

import requests
import responses

from app.dhan import TokenManager
from app.dhan.ip import IpCheck, is_invalid_ip_error
from app.risk_guard import DailyLossGuard
from tests.conftest import API
from tests.test_risk_guard import Clock, FakeDhan

MON_1000 = datetime(2026, 11, 23, 10, 0, 0)
WL = "203.0.113.10"


class Fetch:
    def __init__(self, ip: str = WL) -> None:
        self.ip, self.calls = ip, 0

    def __call__(self) -> str:
        self.calls += 1
        if isinstance(self.ip, Exception):
            raise self.ip
        return self.ip + "\n"


class Ticker:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_match_mismatch_and_not_set():
    st = IpCheck(WL, fetch=Fetch(WL)).status()
    assert (st["whitelisted"], st["public"], st["match"], st["error"]) == (WL, WL, True, "")
    chk = IpCheck(WL, fetch=Fetch("198.51.100.7"))
    st = chk.status()
    assert st["match"] is False and "198.51.100.7 is not the whitelisted" in chk.warning(st)
    none = IpCheck("", fetch=Fetch(WL))
    st = none.status()
    assert st["match"] is None and "No static IP set in the app" in none.warning(st)
    assert IpCheck(WL, fetch=Fetch(WL)).warning(IpCheck(WL, fetch=Fetch(WL)).status()) == ""


def test_bad_setting_lookup_errors_and_garbage():
    assert IpCheck("223.188.x", fetch=Fetch()).status()["error"].startswith("DHAN_STATIC_IP")
    st = IpCheck(WL, fetch=Fetch(requests.ConnectionError())).status()
    assert st["public"] is None and st["match"] is None and "ConnectionError" in st["error"]
    st = IpCheck(WL, fetch=Fetch("<html>blocked</html>")).status()
    assert st["public"] is None and "not an IP address" in st["error"]
    assert IpCheck(WL, url="").status()["error"] == "public IP lookup is turned off"


def test_lookup_is_cached_for_five_minutes():
    f, clock = Fetch(), Ticker()
    chk = IpCheck(WL, fetch=f, clock=clock)
    chk.status()
    clock.t = 299
    chk.status()
    assert f.calls == 1
    clock.t = 301
    chk.status()
    assert f.calls == 2
    chk.status(force=True)
    assert f.calls == 3


def test_invalid_ip_error_detection():
    assert is_invalid_ip_error(Exception("[DH-905] Invalid IP"))
    assert not is_invalid_ip_error(Exception("[DH-905] dhanClientId is required"))


def make_guard(tmp_path, logged_in, fetch):
    g = DailyLossGuard(
        tmp_path / "data",
        TokenManager(logged_in),
        {"DHAN_API_BASE_URL": API},
        clock=Clock(MON_1000),
        sleep=lambda s: None,
        ip_check=IpCheck(WL, fetch=fetch),
    )
    g.enabled, g.loss_limit = True, 2500.0
    return g


@responses.activate
def test_snapshot_shows_the_ip_status(tmp_path, logged_in):
    FakeDhan(pnl_open=-100).install()
    g = make_guard(tmp_path, logged_in, Fetch(WL))
    assert g.snapshot()["ip"] is None  # nothing checked before the first tick
    g.tick()
    s = g.snapshot()
    assert s["ip"]["match"] is True and s["ip_warning"] == ""


@responses.activate
def test_kill_sequence_warns_on_mismatch_without_a_new_lookup(tmp_path, logged_in):
    FakeDhan(pnl_open=-2600).install()
    f = Fetch("198.51.100.7")
    g = make_guard(tmp_path, logged_in, f)
    g.tick()
    looked_up = f.calls
    assert g.request_kill("test", wait=True) is True  # the fake Dhan accepts any IP
    assert f.calls == looked_up  # no network call may delay the exits
    warns = [e["msg"] for e in g.snapshot()["events"] if e["kind"] == "warn"]
    assert warns and "198.51.100.7 is not the whitelisted 203.0.113.10" in warns[0]


@responses.activate
def test_invalid_ip_failure_explains_what_to_do(tmp_path, logged_in):
    fake = FakeDhan(pnl_open=-2600)
    fake.install()
    responses.replace(
        responses.DELETE,
        f"{API}/positions",
        status=400,
        body=json.dumps({"errorCode": "DH-905", "errorMessage": "Invalid IP"}),
        content_type="application/json",
    )
    f = Fetch("198.51.100.7")
    g = make_guard(tmp_path, logged_in, f)
    g.tick()
    before = f.calls
    assert g.request_kill("test", wait=True) is False
    err = g.snapshot()["error"]
    assert "failed at 'exiting open positions'" in err and "Invalid IP" in err
    assert "this computer's IP 198.51.100.7 (whitelisted: 203.0.113.10)" in err
    assert "My Profile -> DhanHQ APIs -> Static IP" in err
    assert f.calls == before + 1  # refreshed only after the failure
    log = (tmp_path / "data" / "risk" / "actions.log").read_text().splitlines()
    assert json.loads(log[-1]) == {
        "time": "2026-11-23T10:00:00",
        "action": "kill_sequence",
        "error": "[DH-905] Invalid IP",
    }


def test_risk_status_api_includes_ip_fields(client):
    body = client.get("/api/risk/status").get_json()
    assert "ip" in body and "ip_warning" in body


@responses.activate
def test_dashboard_shows_the_static_ip_chip(client, logged_in, app):
    from tests.test_routes import _mock_dashboard_apis

    _mock_dashboard_apis()
    guard = app.extensions["risk_guard"]
    guard.ip = IpCheck(WL, fetch=Fetch("198.51.100.7"))
    guard.ip_status = guard.ip.status()
    html = client.get("/").get_data(as_text=True)
    assert "<dt>Static IP<svg" in html and "mismatch</span> this PC 198.51.100.7" in html
    assert 'id="r-ipwarn" class="alert alert-warning alert-ico" >' in html
    guard.ip = IpCheck(WL, fetch=Fetch(WL))
    guard.ip_status = guard.ip.status()
    html = client.get("/").get_data(as_text=True)
    assert (
        "matches</span> 203.0.113.10" in html
        and 'id="r-ipwarn" class="alert alert-warning alert-ico" hidden' in html
    )
