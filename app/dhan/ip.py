"""Static-IP check for Dhan's order APIs.

Dhan accepts order calls (cancel order, exit all positions) only from the static IP whitelisted
in Dhan -> My Profile -> DhanHQ APIs -> Static IP; from any other address they fail with
"DH-905 Invalid IP". Dhan checks the address a request comes FROM, so the app sends nothing
extra. This module only compares this computer's public IP (from a plain "what is my IP" page,
no data sent) with the whitelisted one from the DHAN_STATIC_IP setting, so the dashboard and the
kill switch can warn before an order call is rejected.
"""

from __future__ import annotations

import ipaddress
import threading
import time as _time
from collections.abc import Callable
from datetime import datetime

import requests

from app.dhan.auth import IST

DEFAULT_PUBLIC_IP_URL = "https://api.ipify.org"
CACHE_SECONDS = 300.0

HELP = (
    "Whitelist this computer's IP in Dhan -> My Profile -> DhanHQ APIs -> Static IP (it can "
    "be changed once every 7 days), then set DHAN_STATIC_IP in .env to the same address."
)


def _valid_ip(text: str) -> str | None:
    try:
        return str(ipaddress.ip_address(text.strip()))
    except ValueError:
        return None


class IpCheck:
    """Compares the public IP with the whitelisted one; caches the lookup for 5 minutes."""

    def __init__(
        self,
        whitelisted: str = "",
        url: str = DEFAULT_PUBLIC_IP_URL,
        timeout: float = 4.0,
        fetch: Callable[[], str] | None = None,
        clock: Callable[[], float] = _time.monotonic,
    ) -> None:
        self.whitelisted = _valid_ip(whitelisted) if whitelisted else None
        self.bad_setting = bool(whitelisted) and self.whitelisted is None
        self.url = url
        self.timeout = timeout
        self.fetch = fetch or self._fetch
        self.clock = clock
        self.lock = threading.Lock()
        self._at: float | None = None
        self._status: dict | None = None

    def _fetch(self) -> str:
        r = requests.get(self.url, timeout=self.timeout, headers={"Accept": "text/plain"})
        r.raise_for_status()
        return r.text

    def status(self, force: bool = False) -> dict:
        with self.lock:
            fresh = self._at is not None and self.clock() - self._at < CACHE_SECONDS
            if self._status is not None and fresh and not force:
                return dict(self._status)
        public, error = None, ""
        if not self.url and self.fetch == self._fetch:
            error = "public IP lookup is turned off"
        else:
            try:
                public = _valid_ip(self.fetch())
                if public is None:
                    error = "the IP lookup returned something that is not an IP address"
            except (requests.RequestException, OSError) as exc:
                error = f"could not look up this computer's public IP ({exc.__class__.__name__})"
        match = None if public is None or self.whitelisted is None else public == self.whitelisted
        st = {
            "whitelisted": self.whitelisted,
            "public": public,
            "match": match,
            "error": "DHAN_STATIC_IP in .env is not a valid IP address"
            if self.bad_setting
            else error,
            "checked": datetime.now(IST).strftime("%H:%M:%S"),
        }
        with self.lock:
            self._status, self._at = st, self.clock()
        return dict(st)

    def warning(self, st: dict) -> str:
        """A one-line warning when order calls would be rejected, else ''."""
        if st.get("whitelisted") is None:
            return (
                "No static IP set in the app (DHAN_STATIC_IP): Dhan rejects order calls from "
                "an IP it has not whitelisted. " + HELP
            )
        if st.get("match") is False:
            return (
                f"This computer's public IP {st['public']} is not the whitelisted "
                f"{st['whitelisted']}: Dhan will reject cancel and exit calls (DH-905). " + HELP
            )
        return ""


def is_invalid_ip_error(exc: Exception) -> bool:
    return "invalid ip" in str(exc).lower()
