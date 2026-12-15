import responses

from app import create_app
from app.config import TestConfig
from app.formatting import format_inr, format_segments
from tests.conftest import API, AUTH_URL, csrf

PROFILE = {
    "dhanClientId": "1000000001",
    "tokenValidity": "30/12/2099 15:37",
    "activeSegment": "Equity, Derivative",
    "ddpi": "Active",
    "mtf": "Deactive",
    "dataPlan": "Active",
    "dataValidity": "2099-12-05 09:37:52.0",
}
FUNDS = {
    "dhanClientId": "1000000001",
    "availabelBalance": 98440.0,
    "sodLimit": 113642,
    "collateralAmount": 0.0,
    "receiveableAmount": 0.0,
    "utilizedAmount": 15202.0,
    "blockedPayoutAmount": 0.0,
    "withdrawableBalance": 98310.0,
}


def _mock_dashboard_apis(holdings=None, positions=None):
    responses.get(f"{API}/profile", json=PROFILE)
    responses.get(f"{API}/fundlimit", json=FUNDS)
    responses.get(f"{API}/holdings", json=holdings or [])
    responses.get(f"{API}/positions", json=positions or [])


def test_dashboard_redirects_to_login_without_token(client):
    resp = client.get("/")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")


def test_login_page_asks_for_pin_and_totp(client):
    html = client.get("/login").get_data(as_text=True)
    assert 'name="pin"' in html
    assert 'name="totp"' in html
    assert "1000000001" in html  # client id from config


def test_post_without_csrf_is_rejected(client):
    resp = client.post("/login", data={"pin": "123456", "totp": "123456"})
    assert resp.status_code == 400


@responses.activate
def test_login_then_dashboard_shows_profile_and_funds(client):
    responses.post(
        AUTH_URL,
        json={
            "dhanClientId": "1000000001",
            "dhanClientName": "TEST USER",
            "dhanClientUcc": "ABCD12345E",
            "givenPowerOfAttorney": False,
            "accessToken": "tok-xyz",
            "expiryTime": "2099-01-01T00:00:00.000",
        },
    )
    _mock_dashboard_apis(
        holdings=[
            {
                "exchange": "NSE",
                "tradingSymbol": "HDFCBANK",
                "totalQty": 10,
                "availableQty": 10,
                "t1Qty": 0,
                "avgCostPrice": 1500.5,
            }
        ],
        positions=[
            {
                "tradingSymbol": "NIFTY-Dec2099-24000-CE",
                "exchangeSegment": "NSE_FNO",
                "productType": "INTRADAY",
                "netQty": 75,
                "buyQty": 75,
                "buyAvg": 100,
                "sellQty": 0,
                "sellAvg": 0,
                "realizedProfit": 0,
                "unrealizedProfit": -250.5,
            }
        ],
    )

    resp = client.post(
        "/login",
        data={"_csrf": csrf(client), "pin": "123456", "totp": "654321"},
        follow_redirects=True,
    )

    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "TEST USER" in html
    assert "₹98,440.00" in html  # available balance
    assert "₹1,13,642.00" in html  # SOD limit, Indian grouping
    assert "HDFCBANK" in html
    assert "₹15,005.00" in html  # invested = 10 * 1500.5
    assert "NIFTY-Dec2099-24000-CE" in html
    assert "-₹250.50" in html
    # every API call carried the token
    assert all(c.request.headers.get("access-token") == "tok-xyz" for c in responses.calls[1:])


@responses.activate
def test_failed_login_shows_error(client):
    responses.post(AUTH_URL, json={"message": "Invalid TOTP"}, status=400)
    resp = client.post("/login", data={"_csrf": csrf(client), "pin": "123456", "totp": "000000"})
    assert resp.status_code == 401
    assert "Invalid TOTP" in resp.get_data(as_text=True)


@responses.activate
def test_login_uses_totp_secret_from_env(token_file):
    import pyotp

    secret = pyotp.random_base32()
    app = create_app(TestConfig, TOKEN_FILE=token_file, DHAN_PIN="123456", DHAN_TOTP_SECRET=secret)
    client = app.test_client()
    responses.post(
        AUTH_URL,
        json={"accessToken": "tok", "dhanClientName": "T", "expiryTime": "2099-01-01T00:00:00"},
    )

    html = client.get("/login").get_data(as_text=True)
    assert 'name="totp"' not in html and 'name="pin"' not in html

    client.post("/login", data={"_csrf": csrf(client)})
    assert "totp=" in responses.calls[0].request.url
    assert token_file.exists()


@responses.activate
def test_expired_token_on_dhan_side_logs_out(client, logged_in):
    responses.get(
        f"{API}/profile",
        json={"errorType": "Invalid_Authentication", "errorCode": "DH-901", "errorMessage": "x"},
        status=401,
    )
    resp = client.get("/")
    assert resp.status_code == 302
    assert not logged_in.exists()


@responses.activate
def test_empty_holdings_error_shows_as_empty(client, logged_in):
    responses.get(f"{API}/profile", json=PROFILE)
    responses.get(f"{API}/fundlimit", json=FUNDS)
    responses.get(
        f"{API}/holdings",
        json={"errorType": "x", "errorCode": "DH-1111", "errorMessage": "No holdings available"},
        status=500,
    )
    responses.get(f"{API}/positions", json=[])
    html = client.get("/").get_data(as_text=True)
    assert "No holdings in your demat account." in html


@responses.activate
def test_json_api(client, logged_in):
    responses.get(f"{API}/fundlimit", json=FUNDS)
    assert client.get("/api/funds").get_json()["availabelBalance"] == 98440.0
    assert client.get("/api/nope").status_code == 404
    assert client.get("/api/session").get_json()["connected"] is True


def test_logout_clears_token(client, logged_in):
    resp = client.post("/logout", data={"_csrf": csrf(client)})
    assert resp.status_code == 302
    assert not logged_in.exists()


def test_format_segments():
    assert format_segments("E, D, C, M,") == "Equity, Derivative, Currency, Commodity"
    assert format_segments("Equity, Derivative") == "Equity, Derivative"
    assert format_segments(None) == "—"


def test_format_inr_indian_grouping():
    assert format_inr(12345678.5) == "₹1,23,45,678.50"
    assert format_inr(-999) == "-₹999.00"
    assert format_inr(None) == "—"
