"""The Android build: monitor only, and locked to its own WebView."""

from __future__ import annotations

import pytest
import responses

from app import create_app
from app.config import TestConfig
from app.phone import require_key
from tests.conftest import API, csrf
from tests.test_discipline import three_losses
from tests.test_risk_guard import MON_1000, Clock, FakeDhan, calls


@pytest.fixture
def phone(token_file):
    return create_app(
        TestConfig,
        TOKEN_FILE=token_file,
        DATA_DIR=token_file.parent / "data",
        MONITOR_ONLY=True,
    )


@pytest.mark.parametrize(
    ("path", "form"),
    [
        ("/risk/kill", {"confirm": "yes"}),
        ("/risk/settings", {"enabled": "on", "loss_limit": "2500"}),
        ("/discipline/enforce", {"enforce": "on", "confirm": "yes"}),
    ],
)
def test_monitor_only_refuses_account_controls(phone, path, form):
    client = phone.test_client()
    res = client.post(path, data={**form, "_csrf": csrf(client)})
    assert res.status_code == 403
    assert phone.extensions["risk_guard"].enabled is False
    assert phone.extensions["discipline"].enforce is False


def test_pc_build_still_accepts_them(client):
    res = client.post("/risk/kill", data={"_csrf": csrf(client)})
    assert res.status_code == 302


def test_server_needs_the_webview_key(phone):
    phone.wsgi_app = require_key(phone.wsgi_app, "s3cret")
    client = phone.test_client()
    assert client.get("/login").status_code == 403
    client.set_cookie("app_key", "wrong")
    assert client.get("/login").status_code == 403
    client.set_cookie("app_key", "s3cret")
    assert client.get("/login").status_code == 200


@responses.activate
@pytest.mark.parametrize("open_qty", [0, 65])
def test_monitor_only_guard_never_changes_the_account(token_file, logged_in, open_qty):
    """The hard daily rules switch enforcement on by themselves: the phone must still not act."""
    phone = create_app(
        TestConfig, TOKEN_FILE=logged_in, DATA_DIR=token_file.parent / "data", MONITOR_ONLY=True
    )
    guard = phone.extensions["risk_guard"]
    guard.clock, guard.sleep = Clock(MON_1000.replace(hour=10, minute=6)), lambda s: None
    FakeDhan(pnl_open=-600, realized=0, open_qty=open_qty).install()
    responses.add(responses.GET, f"{API}/trades", json=three_losses())
    guard.tick()
    assert [c for c in calls() if not c.startswith("GET")] == []
    assert any(
        "Discipline" in e["msg"] for e in guard.snapshot()["events"]
    )  # it still shows the rule
