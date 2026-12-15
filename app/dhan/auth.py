"""Dhan TOTP sign-in.

Flow (https://dhanhq.co/docs/v2/authentication/):
    POST https://auth.dhan.co/app/generateAccessToken?dhanClientId=..&pin=..&totp=..
    -> {"dhanClientId", "dhanClientName", "dhanClientUcc", "givenPowerOfAttorney",
        "accessToken", "expiryTime"}

The access token is valid for 24 hours. We cache it in a local JSON file so the
app (and future strategy scripts) can reuse it until it expires.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyotp
import requests

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
# Treat a token as expired a little early so a request never races the real expiry.
EXPIRY_BUFFER = timedelta(minutes=5)


class DhanAuthError(Exception):
    """Raised when Dhan refuses to issue an access token."""


@dataclass
class DhanSession:
    client_id: str
    client_name: str
    ucc: str
    access_token: str
    expiry_time: str  # ISO-8601, IST
    given_power_of_attorney: bool = False

    @property
    def expires_at(self) -> datetime:
        return datetime.fromisoformat(self.expiry_time)

    def is_valid(self, now: datetime | None = None) -> bool:
        now = now or datetime.now(IST)
        return bool(self.access_token) and now < self.expires_at - EXPIRY_BUFFER

    @classmethod
    def from_api(cls, data: dict) -> DhanSession:
        return cls(
            client_id=str(data.get("dhanClientId", "")),
            client_name=str(data.get("dhanClientName", "")),
            ucc=str(data.get("dhanClientUcc", "")),
            access_token=str(data["accessToken"]),
            expiry_time=_parse_expiry(data.get("expiryTime")).isoformat(),
            given_power_of_attorney=bool(data.get("givenPowerOfAttorney", False)),
        )


def _parse_expiry(raw: str | None) -> datetime:
    """Dhan returns e.g. '2026-01-01T00:00:00.000' (IST, no offset)."""
    if raw:
        try:
            parsed = datetime.fromisoformat(raw)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)
        except ValueError:
            pass
    return datetime.now(IST) + timedelta(hours=24)


def current_totp(secret: str, min_seconds_left: int = 3) -> str:
    """Return the current 6-digit TOTP for `secret`.

    If the current code is about to roll over, wait for the next one so it is
    still valid when Dhan checks it.
    """
    totp = pyotp.TOTP(secret)
    seconds_left = totp.interval - (int(time.time()) % totp.interval)
    if seconds_left < min_seconds_left:
        time.sleep(seconds_left + 0.5)
    return totp.now()


def _error_message(response: requests.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        text = response.text.strip()
        return text[:300] or f"HTTP {response.status_code}"
    if isinstance(body, dict):
        for key in ("errorMessage", "message", "remarks", "error", "errorCode", "status"):
            if body.get(key):
                return str(body[key])
    return f"HTTP {response.status_code}"


class TokenManager:
    """Generates, caches and clears the Dhan access token."""

    def __init__(
        self,
        token_file: Path,
        auth_base_url: str = "https://auth.dhan.co",
        timeout: float = 15,
    ) -> None:
        self.token_file = Path(token_file)
        self.auth_base_url = auth_base_url.rstrip("/")
        self.timeout = timeout
        self._lock = threading.Lock()

    # ---- cache -----------------------------------------------------------
    def load(self) -> DhanSession | None:
        """Return the cached session if it exists and has not expired."""
        with self._lock:
            if not self.token_file.exists():
                return None
            try:
                session = DhanSession(**json.loads(self.token_file.read_text("utf-8")))
            except (ValueError, TypeError):
                return None
        return session if session.is_valid() else None

    def save(self, session: DhanSession) -> None:
        with self._lock:
            self.token_file.parent.mkdir(parents=True, exist_ok=True)
            self.token_file.write_text(json.dumps(asdict(session), indent=2), "utf-8")

    def clear(self) -> None:
        with self._lock:
            self.token_file.unlink(missing_ok=True)

    # ---- login -----------------------------------------------------------
    def generate(self, client_id: str, pin: str, totp: str) -> DhanSession:
        """Exchange client id + PIN + TOTP for a 24h access token, and cache it."""
        client_id, pin, totp = client_id.strip(), pin.strip(), totp.strip()
        if not client_id:
            raise DhanAuthError("Dhan Client ID is required.")
        if not pin.isdigit():
            raise DhanAuthError("PIN must be your numeric Dhan PIN.")
        if not (totp.isdigit() and len(totp) == 6):
            raise DhanAuthError("TOTP must be the 6-digit code from your authenticator app.")

        try:
            response = requests.post(
                f"{self.auth_base_url}/app/generateAccessToken",
                params={"dhanClientId": client_id, "pin": pin, "totp": totp},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise DhanAuthError(f"Could not reach Dhan: {exc.__class__.__name__}") from exc

        try:
            data = response.json()
        except ValueError:
            data = None

        if response.ok and isinstance(data, dict) and data.get("accessToken"):
            session = DhanSession.from_api(data)
            if not session.client_id:
                session.client_id = client_id
            self.save(session)
            return session

        raise DhanAuthError(f"Dhan rejected the login: {_error_message(response)}")


_RENEW_LOCK = threading.Lock()


def renew_if_expiring(
    tokens: TokenManager, cfg: dict, min_left: timedelta = timedelta(minutes=20)
) -> str | None:
    """Renew the cached token with TOTP when it is missing or about to expire.

    Shared by the background traders so two of them never log in at the same moment:
    the second caller waits for the lock, sees the fresh token and does nothing.
    Returns a short message when a renewal was attempted, else None.
    """
    if not (cfg.get("DHAN_CLIENT_ID") and cfg.get("DHAN_PIN") and cfg.get("DHAN_TOTP_SECRET")):
        return None
    with _RENEW_LOCK:
        session = tokens.load()
        if session is not None and session.expires_at - datetime.now(IST) >= min_left:
            return None
        try:
            tokens.generate(
                cfg["DHAN_CLIENT_ID"], cfg["DHAN_PIN"], current_totp(cfg["DHAN_TOTP_SECRET"])
            )
            return "Renewed Dhan access token automatically (TOTP)"
        except DhanAuthError as exc:
            return f"Automatic login failed: {exc}"
