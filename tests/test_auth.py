import json
from datetime import datetime, timedelta

import pyotp
import pytest
import responses

from app.dhan.auth import IST, DhanAuthError, DhanSession, TokenManager, current_totp
from tests.conftest import AUTH_URL


@responses.activate
def test_generate_token_success_caches_session(token_file):
    responses.post(
        AUTH_URL,
        json={
            "dhanClientId": "1000000001",
            "dhanClientName": "TEST USER",
            "dhanClientUcc": "ABCD12345E",
            "givenPowerOfAttorney": True,
            "accessToken": "eyJ.token",
            "expiryTime": "2099-01-01T09:15:00.000",
        },
    )
    tm = TokenManager(token_file)

    session = tm.generate("1000000001", "123456", "654321")

    assert session.access_token == "eyJ.token"
    assert session.client_name == "TEST USER"
    assert session.expires_at == datetime(2099, 1, 1, 9, 15, tzinfo=IST)
    # credentials go in the query string, as Dhan documents
    sent = responses.calls[0].request
    assert "dhanClientId=1000000001" in sent.url
    assert "pin=123456" in sent.url
    assert "totp=654321" in sent.url
    # cached for reuse after restart
    assert tm.load() == session
    assert json.loads(token_file.read_text())["access_token"] == "eyJ.token"


@responses.activate
def test_generate_token_failure_raises_with_dhan_message(token_file):
    responses.post(AUTH_URL, json={"status": "error", "message": "Invalid TOTP"}, status=400)

    with pytest.raises(DhanAuthError, match="Invalid TOTP"):
        TokenManager(token_file).generate("1000000001", "123456", "000000")
    assert not token_file.exists()


@pytest.mark.parametrize(
    ("client_id", "pin", "totp"),
    [("", "123456", "123456"), ("1", "12ab", "123456"), ("1", "123456", "12345")],
)
def test_generate_validates_input_before_calling_dhan(token_file, client_id, pin, totp):
    with responses.RequestsMock() as rsps, pytest.raises(DhanAuthError):
        TokenManager(token_file).generate(client_id, pin, totp)
    assert len(rsps.calls) == 0


def test_expired_token_is_not_loaded(token_file):
    tm = TokenManager(token_file)
    tm.save(
        DhanSession(
            client_id="1",
            client_name="X",
            ucc="U",
            access_token="old",
            expiry_time=(datetime.now(IST) - timedelta(minutes=1)).isoformat(),
        )
    )
    assert tm.load() is None


def test_corrupt_token_file_is_ignored(token_file):
    token_file.write_text("not json")
    assert TokenManager(token_file).load() is None


def test_current_totp_matches_pyotp():
    secret = pyotp.random_base32()
    assert current_totp(secret, min_seconds_left=0) == pyotp.TOTP(secret).now()
