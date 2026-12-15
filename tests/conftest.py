import json
from datetime import datetime, timedelta

import pytest

from app import create_app
from app.config import TestConfig
from app.dhan.auth import IST

AUTH_URL = "https://auth.dhan.co/app/generateAccessToken"
API = "https://api.dhan.co/v2"


@pytest.fixture
def token_file(tmp_path):
    return tmp_path / "dhan_token.json"


@pytest.fixture
def app(token_file):
    # a temporary data folder, so tests never read or change the real data/ (journal, guard state)
    return create_app(TestConfig, TOKEN_FILE=token_file, DATA_DIR=token_file.parent / "data")


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def logged_in(token_file):
    """Write a valid cached token, as if the user had signed in earlier."""
    token_file.write_text(
        json.dumps(
            {
                "client_id": "1000000001",
                "client_name": "TEST USER",
                "ucc": "ABCD12345E",
                "access_token": "tok-123",
                "expiry_time": (datetime.now(IST) + timedelta(hours=20)).isoformat(),
                "given_power_of_attorney": True,
            }
        )
    )
    return token_file


def csrf(client) -> str:
    """Put a known CSRF token in the client's session and return it."""
    with client.session_transaction() as sess:
        sess["_csrf"] = "test-csrf-token"
    return "test-csrf-token"
