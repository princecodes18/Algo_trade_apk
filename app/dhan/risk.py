"""Account-changing Dhan v2 calls used only by the daily loss guard / kill switch.

Kept apart from the read-only `DhanClient` so that nothing else in the app (signals, paper
trading, charts) can cancel orders, exit positions or touch the kill switch.

Endpoints (https://dhanhq.co/docs/v2/traders-control/, /orders/, /portfolio/):
  GET    /orders                          order book of the day
  DELETE /orders/{order-id}               cancel a pending order
  DELETE /positions                       exit all open positions of the day
  GET    /killswitch                      kill switch status
  POST   /killswitch?killSwitchStatus=ACTIVATE
  GET / POST / DELETE /pnlExit            Dhan's server-side P&L based exit

There is deliberately no method to DEACTIVATE the kill switch.
"""

from __future__ import annotations

from typing import Any

import requests

from app.dhan.client import DhanAPIError, DhanClient, _as_list, _looks_like_error

OPEN_ORDER_STATES = {"TRANSIT", "PENDING", "PART_TRADED", "TRIGGERED"}
# Far above any realistic day: the user wants a loss limit only, not a profit exit.
NO_PROFIT_EXIT = 10_000_000.0


def kill_switch_state(value: Any) -> str | None:
    """Normalise Dhan's kill switch status to 'ACTIVATE' / 'DEACTIVATE'.

    The docs list ACTIVATE / DEACTIVATE, but live replies are sentences such as
    "Kill Switch Activated" or "Kill Switch is already activated".
    """
    if value is None:
        return None
    text = str(value).strip().upper()
    if "DEACTIVAT" in text:
        return "DEACTIVATE"
    if "ACTIVAT" in text:
        return "ACTIVATE"
    return str(value)


class DhanRiskClient(DhanClient):
    def _send(self, method: str, path: str, body: dict | None = None) -> Any:
        """Like DhanClient._request, but an OK response with an empty body is a success."""
        try:
            response = self.http.request(
                method, f"{self.base_url}{path}", json=body, timeout=self.timeout
            )
        except requests.RequestException as exc:
            raise DhanAPIError(f"Could not reach Dhan: {exc.__class__.__name__}") from exc
        try:
            data = response.json()
        except ValueError:
            data = None
        if response.ok and not _looks_like_error(data):
            return data if data is not None else {}
        if isinstance(data, dict):
            raise DhanAPIError(
                str(data.get("errorMessage") or data.get("message") or "Request failed"),
                status_code=response.status_code,
                error_code=str(data.get("errorCode") or ""),
            )
        raise DhanAPIError(f"HTTP {response.status_code}", status_code=response.status_code)

    # ------------------------------------------------------------------ read
    def get_orders(self) -> list[dict]:
        return _as_list(self._send("GET", "/orders"))

    def open_orders(self) -> list[dict]:
        return [o for o in self.get_orders() if str(o.get("orderStatus")) in OPEN_ORDER_STATES]

    def kill_switch_status(self) -> str | None:
        """'ACTIVATE' when trading is disabled for the day, 'DEACTIVATE' otherwise."""
        return kill_switch_state((self._send("GET", "/killswitch") or {}).get("killSwitchStatus"))

    def get_pnl_exit(self) -> dict:
        return self._send("GET", "/pnlExit") or {}

    # --------------------------------------------------------------- change
    def cancel_order(self, order_id: str) -> dict:
        return self._send("DELETE", f"/orders/{order_id}")

    def exit_all_positions(self) -> dict:
        return self._send("DELETE", "/positions")

    def activate_kill_switch(self) -> dict:
        return self._send("POST", "/killswitch?killSwitchStatus=ACTIVATE")

    def set_pnl_exit(self, loss_value: float, enable_kill_switch: bool = True) -> dict:
        """Exit everything (and turn on the kill switch) once the day's loss reaches ``loss_value``.

        Dhan rejects the body without dhanClientId ("DH-905 dhanClientId is required"). The loss
        must be sent as a negative number: the docs' example shows a positive value, but the live
        API refused ``2500.0`` with "Loss Amount Cannot Be Greater Than Zero" (2026-12-03).
        """
        return self._send(
            "POST",
            "/pnlExit",
            {
                "dhanClientId": self.client_id,
                "profitValue": NO_PROFIT_EXIT,
                "lossValue": -abs(float(loss_value)),
                "productType": ["INTRADAY", "DELIVERY"],
                "enableKillSwitch": bool(enable_kill_switch),
            },
        )

    def stop_pnl_exit(self) -> dict:
        return self._send("DELETE", "/pnlExit")
