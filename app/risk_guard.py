"""Daily loss guard and kill switch for manual trading on the live Dhan account.

Primary protection (Dhan's own servers, keeps working when this app or the laptop is off):
  Dhan's P&L based exit, set each trading day with lossValue = your limit and
  enableKillSwitch = true. When the day's P&L reaches -limit, Dhan exits all positions and
  turns on the kill switch. Dhan resets the rule after every session, so this guard sets it
  again each trading morning (from 09:00) while the app is running.

Backup (this app, while it runs): positions are polled every few seconds. If the day's P&L
stays below -limit for BACKUP_DELAY with positions still open (Dhan's rule did not act), the
guard runs the kill sequence itself: cancel pending orders, exit all positions, wait until
flat, activate the kill switch. A loss beyond the limit with nothing open only needs the
kill switch, so that is activated directly.

Manual: the dashboard button runs the same kill sequence (after a confirmation).

Day P&L = sum of realizedProfit + unrealizedProfit over the day's positions, as Dhan reports
it (before brokerage and taxes). The app never turns the kill switch off. Every call that
changes the account is written to data/risk/actions.log.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time as _time
import traceback
from collections import deque
from collections.abc import Callable
from datetime import datetime, time, timedelta
from pathlib import Path

from app.dhan.auth import IST, TokenManager
from app.dhan.client import DhanAPIError
from app.dhan.ip import HELP as IP_HELP
from app.dhan.ip import IpCheck, is_invalid_ip_error
from app.dhan.risk import DhanRiskClient
from app.journal_import import closed_trades, day_trades, source_id

DEFAULT_LIMIT = 2500.0
MIN_LIMIT, MAX_LIMIT = 500.0, 100_000.0
# NSE F&O closes at 15:45 since 7 Dec 2026
WATCH_FROM, WATCH_TO = time(9, 0), time(15, 50)  # live polling window (weekdays)
ARM_FROM, ARM_TO = time(9, 0), time(15, 45)  # when Dhan's P&L exit is (re)set
POLL_LIVE = 3.0
POLL_IDLE = 60.0
STATUS_EVERY = timedelta(seconds=30)  # kill switch + P&L exit status
ORDERS_EVERY = timedelta(seconds=15)  # pending orders count
TRADES_EVERY = timedelta(seconds=15)  # trade book for the daily discipline rules
BACKUP_DELAY = timedelta(seconds=20)  # give Dhan's own P&L exit the first go
ARM_RETRY = timedelta(seconds=60)
KILL_RETRY = timedelta(seconds=60)
MAX_AUTO_ATTEMPTS = 3
FLAT_CHECKS, FLAT_GAP = 20, 2.0  # wait up to ~40 s for exit orders to fill


def ist_now() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def day_pnl(positions: list[dict]) -> tuple[float, float, float]:
    realized = sum(_f(p.get("realizedProfit")) for p in positions)
    unrealized = sum(_f(p.get("unrealizedProfit")) for p in positions)
    return round(realized + unrealized, 2), round(realized, 2), round(unrealized, 2)


def inr(x: float) -> str:
    return ("-" if x < 0 else "") + f"₹{abs(x):,.2f}"


def is_open(p: dict) -> bool:
    return int(_f(p.get("netQty"))) != 0


class DailyLossGuard:
    def __init__(
        self,
        data_dir: Path,
        tokens: TokenManager,
        config: dict,
        clock: Callable[[], datetime] = ist_now,
        client_factory: Callable | None = None,
        sleep: Callable[[float], None] = _time.sleep,
        ip_check: IpCheck | None = None,
        discipline=None,
    ) -> None:
        self.dir = Path(data_dir) / "risk"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.tokens = tokens
        base_url = config.get("DHAN_API_BASE_URL", "https://api.dhan.co/v2")
        timeout = config.get("DHAN_REQUEST_TIMEOUT", 15)
        self.client_factory = client_factory or (
            lambda s: DhanRiskClient(s, base_url=base_url, timeout=timeout)
        )
        self.clock = clock
        self.sleep = sleep
        # Dhan only accepts order calls from the whitelisted static IP (advisory check only)
        self.ip = ip_check or IpCheck(
            config.get("DHAN_STATIC_IP", ""), config.get("PUBLIC_IP_URL", "")
        )
        self.ip_status: dict | None = None
        self.lock = threading.RLock()
        self.busy = threading.Lock()  # one kill sequence at a time
        self.arm_lock = threading.Lock()  # one P&L-exit request at a time
        self.thread: threading.Thread | None = None
        self.stop_evt = threading.Event()
        self.events: deque = deque(maxlen=100)

        s = self._read_json("settings.json", {})
        self.enabled: bool = bool(s.get("enabled", False))
        self.loss_limit: float = float(s.get("loss_limit", DEFAULT_LIMIT))
        self.state: dict = self._read_json("state.json", {})

        self.pnl: float | None = None
        self.realized = self.unrealized = 0.0
        self.positions: list[dict] = []
        self.pending_orders: int | None = None
        self.kill_switch: str | None = None
        self.pnl_exit: dict | None = None
        self.updated: datetime | None = None
        self.error = ""
        self.step = ""
        self.breach_since: datetime | None = None
        self._last_status: datetime | None = None
        self._last_orders: datetime | None = None
        self._last_arm: datetime | None = None
        self._last_kill: datetime | None = None
        self._last_trades: datetime | None = None
        self.discipline = discipline  # app.discipline.Discipline: daily trade rules (optional)
        self.margin_used: float | None = None  # read only while flat, for the shown net P&L
        self._last_funds: datetime | None = None
        self.journal = None  # app.journal.Journal: closed trades are journaled (optional)
        self._journal_error = ""

    # ================================================================ control
    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self) -> None:
        if self.running:
            return
        self.stop_evt.clear()
        self.thread = threading.Thread(target=self._run, name="loss-guard", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_evt.set()
        if self.thread:
            self.thread.join(timeout=10)

    def set_settings(self, enabled: bool, loss_limit: float) -> str:
        """Save the settings and update Dhan's P&L exit now. Returns a message for the user."""
        if not (MIN_LIMIT <= loss_limit <= MAX_LIMIT):
            raise ValueError(f"Loss limit must be between ₹{MIN_LIMIT:,.0f} and ₹{MAX_LIMIT:,.0f}.")
        with self.lock:
            was_enabled = self.enabled
            self.enabled, self.loss_limit = enabled, float(loss_limit)
            self._write_json("settings.json", {"enabled": enabled, "loss_limit": self.loss_limit})
        now = self.clock()
        client = self._client()
        if not enabled:
            if was_enabled and client is not None and self.state.get("armed_day"):
                try:
                    self._audit("stop_pnl_exit", client.stop_pnl_exit())
                except DhanAPIError as exc:
                    self._audit("stop_pnl_exit", error=str(exc))
                    return f"Guard turned off, but Dhan's P&L exit could not be stopped: {exc}"
                self.state.pop("armed_day", None)
                self._save_state()
            self._event("info", "Daily loss guard turned off")
            return "Daily loss guard turned off."
        self._event("info", f"Daily loss guard on: limit ₹{self.loss_limit:,.0f}")
        if client is None:
            return "Guard on. It will set Dhan's P&L exit once you are signed in to Dhan."
        if not self._in_arm_window(now):
            return (
                "Guard on. Dhan's P&L exit will be set at 09:00 on the next trading day "
                f"(limit ₹{self.loss_limit:,.0f})."
            )
        self._last_arm = None
        ok = self._ensure_armed(client, now)
        return (
            f"Guard on: Dhan will exit all positions and activate the kill switch if today's "
            f"loss reaches ₹{self.loss_limit:,.0f}."
            if ok
            else f"Guard on, but setting Dhan's P&L exit failed: {self.error}. "
            "The app's backup check is still active."
        )

    def request_kill(self, reason: str, wait: bool = False) -> bool:
        """Manual kill switch. Runs in the background unless wait=True."""
        if self.busy.locked():
            return False
        if wait:
            return self._kill(reason, "manual")
        threading.Thread(target=self._kill, args=(reason, "manual"), daemon=True).start()
        return True

    # =============================================================== snapshot
    def snapshot(self) -> dict:
        with self.lock:
            today = self.clock().date().isoformat()
            open_pos = [
                {
                    "symbol": p.get("tradingSymbol") or p.get("securityId"),
                    "qty": int(_f(p.get("netQty"))),
                    "product": p.get("productType"),
                    "pnl": round(_f(p.get("realizedProfit")) + _f(p.get("unrealizedProfit")), 2),
                }
                for p in self.positions
                if is_open(p)
            ]
            limit = self.loss_limit
            # shown when flat; the loss limit and kill switch stay on Dhan's figure (self.pnl)
            flat = not open_pos and self.realized is not None and self.margin_used is not None
            net = round(self.realized - self.margin_used, 2) if flat else None
            return {
                "enabled": self.enabled,
                "loss_limit": limit,
                "pnl": self.pnl,
                "margin_used": self.margin_used,
                "net": net,  # realised - margin used, only with nothing open
                "realized": self.realized,
                "unrealized": self.unrealized,
                "buffer": round(self.pnl + limit, 2) if self.pnl is not None else None,
                "used_pct": round(min(max(-self.pnl, 0) / limit, 1) * 100, 1)
                if self.pnl is not None
                else 0,
                "open_positions": open_pos,
                "positions_today": len(self.positions),
                "pending_orders": self.pending_orders,
                "kill_switch": self.kill_switch,
                "kill_active": self.kill_switch == "ACTIVATE",
                "pnl_exit": self.pnl_exit,
                "armed_today": self.state.get("armed_day") == today,
                "triggered_today": self.state.get("triggered_day") == today,
                "busy": self.busy.locked(),
                "step": self.step,
                "updated": self.updated.strftime("%H:%M:%S") if self.updated else None,
                "error": self.error,
                "running": self.running,
                "ip": self.ip_status,
                "ip_warning": self.ip.warning(self.ip_status) if self.ip_status else "",
                "events": list(self.events)[::-1][:40],
            }

    # ================================================================== loop
    def _run(self) -> None:
        while not self.stop_evt.is_set():
            wait = POLL_LIVE
            try:
                wait = self.tick()
            except Exception as exc:  # noqa: BLE001 - keep the guard alive, show the error
                traceback.print_exc()
                self.error = f"Unexpected error: {exc}"
                wait = 10
            self.stop_evt.wait(wait)

    def tick(self) -> float:
        now = self.clock()
        live = now.weekday() < 5 and WATCH_FROM <= now.time() <= WATCH_TO
        client = self._client()
        if client is None:
            self.error = "Signed out of Dhan: sign in to track P&L and arm the guard"
            return 15
        try:
            positions = client.get_positions()
        except DhanAPIError as exc:
            self.error = (
                "Dhan session expired: sign in again"
                if exc.is_auth_error
                else f"Could not load positions: {exc}"
            )
            return 15 if live else POLL_IDLE
        with self.lock:
            self.positions = positions
            self.pnl, self.realized, self.unrealized = day_pnl(positions)
            self.updated = now
            self.error = ""
        self._refresh_margin(client, now)
        if self._last_status is None or now - self._last_status >= STATUS_EVERY:
            self._last_status = now
            self._refresh_status(client)
            self.ip_status = self.ip.status()  # cached for 5 minutes inside
        if self._last_orders is None or now - self._last_orders >= ORDERS_EVERY:
            self._last_orders = now
            try:
                self.pending_orders = len(client.open_orders())
            except DhanAPIError:
                self.pending_orders = None
        if live and self.enabled:
            self._ensure_armed(client, now)
            self._backup(now)
        if self.discipline is not None and (
            self._last_trades is None or now - self._last_trades >= TRADES_EVERY
        ):
            self._last_trades = now
            self._check_discipline(client, now, live)
        return POLL_LIVE if live else POLL_IDLE

    def _refresh_margin(self, client, now: datetime) -> None:
        if any(is_open(p) for p in self.positions):
            self.margin_used = self._last_funds = None  # read afresh once flat again
        elif self._last_funds is None or now - self._last_funds >= ORDERS_EVERY:
            self._last_funds = now
            try:
                used = client.get_fund_limits().get("utilizedAmount")
            except DhanAPIError:
                used = None
            self.margin_used = None if used is None else _f(used)

    # ============================================================ discipline
    def _check_discipline(self, client, now: datetime, live: bool) -> None:
        """Apply the daily trade rules (app/discipline.py). Shadow mode only logs."""
        try:
            rows = client.get_trades()
        except DhanAPIError as exc:
            self.discipline.error = f"Could not load the trade book: {exc}"
            return
        try:
            self._apply_discipline(rows, now, live)
        finally:  # journaling comes after the rules so it can never delay a stop
            self._auto_journal(client, rows, now)

    def _auto_journal(self, client, rows: list[dict], now: datetime) -> None:
        if self.journal is None:
            return
        day = now.date()
        try:
            seen = self.journal.imported()
            if all(source_id(day, t) in seen for t in closed_trades(rows, day)):
                return
            orders = client.get_orders() + client.get_super_orders()
            found = day_trades(rows, orders, self.discipline.plans_for(day), day)
            added = self.journal.add_auto(day.isoformat(), found)
            if added:
                self._event("info", f"Journal: {added} trade(s) added from Dhan")
            self._journal_error = ""
        except Exception as exc:  # noqa: BLE001 - the journal must never stop the guard
            if str(exc) != self._journal_error:
                self._journal_error = str(exc)
                self._event("warn", f"Could not journal today's trades: {exc}")

    def _apply_discipline(self, rows: list[dict], now: datetime, live: bool) -> None:
        status, reason = self.discipline.update(now, rows, self.pnl, self.loss_limit)
        if reason is not None:
            mode = "" if status["enforce"] else " (shadow mode: would stop trading now)"
            self._event("warn", f"Discipline: {reason}{mode}")
        stop = status["stop"]
        if not status["enforce"] or not stop or stop["rule"] == "loss_limit":
            return  # the loss limit belongs to the loss guard above
        today = now.date().isoformat()
        if not live or self.kill_switch == "ACTIVATE" or self.state.get("triggered_day") == today:
            return
        if (
            self.state.get("discipline_day") == today
            and self.state.get("discipline_attempts", 0) >= MAX_AUTO_ATTEMPTS
        ):
            return
        if self._last_kill is not None and now - self._last_kill < KILL_RETRY:
            return
        self._last_kill = now
        n = (
            self.state.get("discipline_attempts", 0) + 1
            if self.state.get("discipline_day") == today
            else 1
        )
        self.state.update(discipline_day=today, discipline_attempts=n)
        self._save_state()
        self._kill(f"discipline rule: {stop['reason']}", "discipline")

    # ================================================================ arming
    def _in_arm_window(self, now: datetime) -> bool:
        return now.weekday() < 5 and ARM_FROM <= now.time() < ARM_TO

    def _ensure_armed(self, client, now: datetime) -> bool:
        if not self.arm_lock.acquire(blocking=False):
            return False
        try:
            return self._arm(client, now)
        finally:
            self.arm_lock.release()

    def _arm(self, client, now: datetime) -> bool:
        today = now.date().isoformat()
        if not self._in_arm_window(now) or self.kill_switch == "ACTIVATE":
            return False
        if (
            self.state.get("armed_day") == today
            and self.state.get("armed_limit") == self.loss_limit
        ):
            return True
        if self._last_arm is not None and now - self._last_arm < ARM_RETRY:
            return False
        self._last_arm = now
        try:
            resp = client.set_pnl_exit(self.loss_limit, enable_kill_switch=True)
            self._audit(
                "set_pnl_exit", resp, {"lossValue": -abs(self.loss_limit), "enableKillSwitch": True}
            )
            check = client.get_pnl_exit()
        except DhanAPIError as exc:
            self._audit("set_pnl_exit", error=str(exc))
            self.error = f"Could not set Dhan's P&L exit: {exc}"
            self._event("error", self.error)
            return False
        self.pnl_exit = check
        if str(check.get("pnlExitStatus", "")).upper() != "ACTIVE":
            self.error = f"Dhan did not confirm the P&L exit (status {check.get('pnlExitStatus')})"
            self._event("error", self.error)
            return False
        self.state.update(armed_day=today, armed_limit=self.loss_limit)
        self._save_state()
        self._event(
            "armed",
            "Dhan P&L exit set for today: exit all positions + kill switch at "
            f"-₹{self.loss_limit:,.0f}",
        )
        return True

    def _refresh_status(self, client) -> None:
        with contextlib.suppress(DhanAPIError):
            self.kill_switch = client.kill_switch_status()
        with contextlib.suppress(DhanAPIError):
            self.pnl_exit = client.get_pnl_exit()

    # ================================================================ backup
    def _backup(self, now: datetime) -> None:
        today = now.date().isoformat()
        if self.state.get("triggered_day") == today or self.kill_switch == "ACTIVATE":
            self.breach_since = None
            return
        if self.pnl is None or self.pnl >= -self.loss_limit:
            self.breach_since = None
            return
        if any(is_open(p) for p in self.positions):
            self.breach_since = self.breach_since or now
            if now - self.breach_since < BACKUP_DELAY:
                return
        if (
            self.state.get("attempts_day") == today
            and self.state.get("attempts", 0) >= MAX_AUTO_ATTEMPTS
        ):
            return
        if self._last_kill is not None and now - self._last_kill < KILL_RETRY:
            return
        self._last_kill = now
        n = self.state.get("attempts", 0) + 1 if self.state.get("attempts_day") == today else 1
        self.state.update(attempts_day=today, attempts=n)
        self._save_state()
        self._kill(f"day P&L {inr(self.pnl)} is beyond the -₹{self.loss_limit:,.0f} limit", "auto")

    # ========================================================= kill sequence
    def _kill(self, reason: str, source: str) -> bool:
        if not self.busy.acquire(blocking=False):
            return False
        try:
            client = self._client()
            if client is None:
                self._event("error", "Kill switch not run: signed out of Dhan")
                return False
            self._event("kill", f"Kill switch sequence started ({source}): {reason}")
            # last known IP status only: no network call may delay the exits
            warning = self.ip.warning(self.ip_status) if self.ip_status else ""
            if warning:
                self._event("warn", warning)
            self.step = "cancelling pending orders"
            for o in client.open_orders():
                oid = o.get("orderId")
                try:
                    self._audit("cancel_order", client.cancel_order(oid), {"orderId": oid})
                except DhanAPIError as exc:
                    self._audit("cancel_order", error=str(exc), request={"orderId": oid})
            self.step = "exiting open positions"
            if any(is_open(p) for p in client.get_positions()):
                self._audit("exit_all_positions", client.exit_all_positions())
            self.step = "waiting for exits to fill"
            for _ in range(FLAT_CHECKS):
                positions = client.get_positions()
                with self.lock:
                    self.positions = positions
                    self.pnl, self.realized, self.unrealized = day_pnl(positions)
                if not any(is_open(p) for p in positions):
                    break
                self.sleep(FLAT_GAP)
            else:
                msg = (
                    "Positions are still open after the exit request, so Dhan will not accept "
                    "the kill switch yet. Close them in the Dhan app and press the kill switch "
                    "again."
                )
                self.error = msg
                self._event("error", msg)
                return False
            for o in client.open_orders():  # Dhan needs zero pending orders
                oid = o.get("orderId")
                self._audit("cancel_order", client.cancel_order(oid), {"orderId": oid})
            self.step = "activating kill switch"
            self._audit("activate_kill_switch", client.activate_kill_switch())
            self.kill_switch = client.kill_switch_status()
            if self.kill_switch != "ACTIVATE":
                self.error = f"Dhan reports kill switch status {self.kill_switch!r}"
                self._event("error", self.error)
                return False
            self.state["triggered_day"] = self.clock().date().isoformat()
            self._save_state()
            self._event(
                "kill",
                f"Kill switch ON: positions closed, trading disabled for the rest of today "
                f"(day P&L {inr(self.pnl)})",
            )
            return True
        except DhanAPIError as exc:
            self._audit("kill_sequence", error=str(exc))
            self.error = f"Kill switch sequence failed at '{self.step}': {exc}"
            if is_invalid_ip_error(exc):
                self.ip_status = self.ip.status(force=True)  # after the failure: no rush
                here = self.ip_status.get("public") or "unknown"
                listed = self.ip_status.get("whitelisted") or "not set in the app"
                self.error += (
                    f". Dhan rejected the call from this computer's IP {here} "
                    f"(whitelisted: {listed}). {IP_HELP}"
                )
            self._event("error", self.error)
            return False
        finally:
            self.step = ""
            self.busy.release()

    # =============================================================== helpers
    def _client(self):
        session = self.tokens.load()
        return self.client_factory(session) if session is not None else None

    def _event(self, kind: str, msg: str) -> None:
        with self.lock:
            self.events.append(
                {"time": self.clock().strftime("%d %b %H:%M:%S"), "kind": kind, "msg": msg}
            )

    def _audit(self, action: str, response=None, request=None, error: str | None = None) -> None:
        row = {"time": self.clock().isoformat(timespec="seconds"), "action": action}
        if request is not None:
            row["request"] = request
        if error is not None:
            row["error"] = error
        else:
            row["response"] = response
        with (self.dir / "actions.log").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")

    def _save_state(self) -> None:
        self._write_json("state.json", self.state)

    def _read_json(self, name: str, default):
        try:
            return json.loads((self.dir / name).read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            return default

    def _write_json(self, name: str, data) -> None:
        tmp = self.dir / f"{name}.tmp"
        tmp.write_text(json.dumps(data, indent=1), "utf-8")
        tmp.replace(self.dir / name)
