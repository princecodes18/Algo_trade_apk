"""Application configuration, loaded from environment variables / the .env file."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


class Config:
    # Flask
    # Falls back to a random per-process key (you just get a fresh browser session on restart).
    SECRET_KEY = _env("FLASK_SECRET_KEY") or secrets.token_hex(32)
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_HTTPONLY = True

    # Dhan credentials (never hard-code these; keep them in .env)
    DHAN_CLIENT_ID = _env("DHAN_CLIENT_ID")
    DHAN_PIN = _env("DHAN_PIN")
    # Base32 secret shown when you set up TOTP on Dhan (the text under the QR code).
    # Optional: if empty, you type the 6-digit code from your authenticator app instead.
    DHAN_TOTP_SECRET = _env("DHAN_TOTP_SECRET").replace(" ", "").upper()

    # Dhan endpoints
    DHAN_AUTH_BASE_URL = "https://auth.dhan.co"
    DHAN_API_BASE_URL = "https://api.dhan.co/v2"
    DHAN_REQUEST_TIMEOUT = float(_env("DHAN_REQUEST_TIMEOUT", "15"))
    # Static IP whitelisted in Dhan -> My Profile -> DhanHQ APIs. Dhan rejects order calls
    # (the kill switch's cancel / exit steps) from any other IP with DH-905 "Invalid IP".
    DHAN_STATIC_IP = _env("DHAN_STATIC_IP")
    # Where the app looks up this computer's public IP to compare (empty = no lookup)
    PUBLIC_IP_URL = _env("PUBLIC_IP_URL", "https://api.ipify.org")
    # Market context panel: NSE's public index and holiday pages (no account data is sent)
    NSE_ENABLED = _env("NSE_ENABLED", "1") not in ("0", "false", "no")
    # Dhan live market feed (WebSocket): one connection for live index prices on the charts.
    # Display only. It uses your Dhan data plan and one of Dhan's 5 feed connections.
    FEED_ENABLED = _env("FEED_ENABLED", "1") not in ("0", "false", "no")
    DHAN_FEED_URL = _env("DHAN_FEED_URL", "wss://api-feed.dhan.co")
    # Dhan's instrument list (NSE stock -> security ID) so the ICT chart can open any stock
    DHAN_INSTRUMENTS_ENABLED = _env("DHAN_INSTRUMENTS_ENABLED", "1") not in ("0", "false", "no")

    # Where the 24-hour access token is cached between restarts (git-ignored)
    TOKEN_FILE = Path(_env("DHAN_TOKEN_FILE") or BASE_DIR / "data" / "dhan_token.json")
    # Market-data cache, risk-guard state and other local data (git-ignored)
    DATA_DIR = Path(_env("DATA_DIR") or BASE_DIR / "data")
    # Watch only (the Android build sets it): no kill switch, guard or enforcement changes
    MONITOR_ONLY = _env("MONITOR_ONLY") in ("1", "true", "yes")
    # Start background services (the live daily-loss guard) with the first request
    SERVICES_AUTOSTART = True
    # Re-read page templates when they change, so UI edits show without a restart
    TEMPLATES_AUTO_RELOAD = True
    # Largest request accepted (trading journal: up to 8 screenshots of 10 MB each + fields)
    MAX_CONTENT_LENGTH = 100 * 1024 * 1024


class TestConfig(Config):
    TESTING = True
    SERVICES_AUTOSTART = False
    MONITOR_ONLY = False
    DHAN_STATIC_IP = ""
    PUBLIC_IP_URL = ""  # tests never look up the real public IP
    NSE_ENABLED = False  # tests never call NSE
    FEED_ENABLED = False  # tests never open Dhan's live feed
    DHAN_INSTRUMENTS_ENABLED = False  # tests never download Dhan's instrument list
    SECRET_KEY = "test-secret"  # noqa: S105
    DHAN_CLIENT_ID = "1000000001"
    DHAN_PIN = ""
    DHAN_TOTP_SECRET = ""
