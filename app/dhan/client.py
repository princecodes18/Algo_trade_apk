"""Minimal read-only Dhan v2 REST client used by the dashboard.

For order placement and market data in strategies, use the official `dhanhq`
SDK via `app.dhan.client.get_sdk(session)` — it is already installed.
"""

from __future__ import annotations

from typing import Any

import requests

from app.dhan.auth import DhanSession


class DhanAPIError(Exception):
    def __init__(self, message: str, status_code: int = 0, error_code: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code

    @property
    def is_auth_error(self) -> bool:
        return self.status_code == 401 or self.error_code == "DH-901"

    def __str__(self) -> str:
        prefix = f"[{self.error_code}] " if self.error_code else ""
        return f"{prefix}{self.args[0]}"


class DhanClient:
    def __init__(
        self,
        session: DhanSession,
        base_url: str = "https://api.dhan.co/v2",
        timeout: float = 15,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.client_id = session.client_id  # some POST bodies must repeat it (e.g. /pnlExit)
        self.http = requests.Session()
        self.http.headers.update(
            {
                "access-token": session.access_token,
                "client-id": session.client_id,
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
        )

    def _get(self, path: str) -> Any:
        return self._request("GET", path)

    def _post(self, path: str, body: dict) -> Any:
        return self._request("POST", path, body)

    def _request(self, method: str, path: str, body: dict | None = None) -> Any:
        try:
            response = self.http.request(
                method, f"{self.base_url}{path}", json=body, timeout=self.timeout
            )
        except requests.RequestException as exc:
            raise DhanAPIError(f"Could not reach Dhan: {exc.__class__.__name__}") from exc

        try:
            body = response.json()
        except ValueError:
            body = None

        if response.ok and body is not None and not _looks_like_error(body):
            return body

        if isinstance(body, dict):
            raise DhanAPIError(
                str(body.get("errorMessage") or body.get("message") or "Request failed"),
                status_code=response.status_code,
                error_code=str(body.get("errorCode") or ""),
            )
        raise DhanAPIError(f"HTTP {response.status_code}", status_code=response.status_code)

    # ---- endpoints -------------------------------------------------------
    def get_profile(self) -> dict:
        """Token validity, active segments, DDPI/MTF status, data plan."""
        return self._get("/profile")

    def get_fund_limits(self) -> dict:
        """Available balance, SOD limit, utilised amount, etc."""
        return self._get("/fundlimit")

    def get_holdings(self) -> list[dict]:
        return self._get_list("/holdings")

    def get_positions(self) -> list[dict]:
        return self._get_list("/positions")

    def get_trades(self) -> list[dict]:
        """Today's trade book: one row per fill (order ID, side, quantity, price, time)."""
        return self._get_list("/trades")

    def get_orders(self) -> list[dict]:
        """Today's order book."""
        return self._get_list("/orders")

    def get_super_orders(self) -> list[dict]:
        """Today's super orders. Their stop-loss legs are not in the order book."""
        return self._get_list("/super/orders")

    def get_trade_history(self, from_date: str, to_date: str) -> list[dict]:
        """Past trade fills (YYYY-MM-DD, paged from 0). Today's are in get_trades()."""
        rows: list[dict] = []
        for page in range(20):
            batch = self._get_list(f"/trades/{from_date}/{to_date}/{page}")
            if not batch:
                break
            rows += batch
        return rows

    # ---- market data (needs an active Dhan Data API plan) ---------------
    def intraday(
        self,
        security_id: str,
        segment: str,
        instrument: str,
        from_dt: str,
        to_dt: str,
        interval: int = 1,
        oi: bool = False,
    ) -> dict:
        """Minute candles (max 90 days per call). Dates as 'YYYY-MM-DD HH:MM:SS' (IST)."""
        return self._post(
            "/charts/intraday",
            {
                "securityId": str(security_id),
                "exchangeSegment": segment,
                "instrument": instrument,
                "interval": str(interval),
                "oi": oi,
                "fromDate": from_dt,
                "toDate": to_dt,
            },
        )

    def daily(
        self, security_id: str, segment: str, instrument: str, from_date: str, to_date: str
    ) -> dict:
        """Daily candles. Dates as 'YYYY-MM-DD'; ``to_date`` itself is not included."""
        return self._post(
            "/charts/historical",
            {
                "securityId": str(security_id),
                "exchangeSegment": segment,
                "instrument": instrument,
                "expiryCode": 0,
                "oi": False,
                "fromDate": from_date,
                "toDate": to_date,
            },
        )

    def ltp(self, instruments: dict[str, list[int]]) -> dict:
        """Last traded prices, e.g. {"IDX_I": [13]} (max 1 request/second)."""
        return self._post("/marketfeed/ltp", instruments)

    def expiry_list(self, underlying: int = 13, segment: str = "IDX_I") -> list[str]:
        body = self._post(
            "/optionchain/expirylist", {"UnderlyingScrip": underlying, "UnderlyingSeg": segment}
        )
        return list(body.get("data") or [])

    def option_chain(self, expiry: str, underlying: int = 13, segment: str = "IDX_I") -> dict:
        """Returns {"last_price": spot, "oc": {"<strike>": {"ce": {...}, "pe": {...}}}}.

        Dhan allows 1 unique option-chain request per 3 seconds.
        """
        body = self._post(
            "/optionchain",
            {"UnderlyingScrip": underlying, "UnderlyingSeg": segment, "Expiry": expiry},
        )
        return body.get("data") or {}

    def _get_list(self, path: str) -> list[dict]:
        try:
            return _as_list(self._get(path))
        except DhanAPIError as exc:
            # Dhan answers an empty portfolio with an error such as "No holdings available".
            message = str(exc.args[0]).lower()
            if not exc.is_auth_error and any(
                phrase in message for phrase in ("no holding", "no position", "no trade", "no data")
            ):
                return []
            raise


def _looks_like_error(body: Any) -> bool:
    if not isinstance(body, dict):
        return False
    if "errorCode" in body and "errorMessage" in body:
        return True
    # Some endpoints refuse with HTTP 200 and {"status": "ERROR", "message": ...} instead
    # (seen live on POST /pnlExit, 2026-12-03). Treat that as a failure, not a reply.
    return str(body.get("status", "")).strip().upper() in {"ERROR", "FAILURE", "FAILED"}


def _as_list(body: Any) -> list[dict]:
    if isinstance(body, list):
        return body
    if isinstance(body, dict) and isinstance(body.get("data"), list):
        return body["data"]
    return []


def get_sdk(session: DhanSession):
    """Return an official `dhanhq` SDK client bound to this session's token."""
    from dhanhq import DhanContext, dhanhq

    return dhanhq(DhanContext(session.client_id, session.access_token))
