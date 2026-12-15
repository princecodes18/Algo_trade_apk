"""Trading discipline: daily trade limits, a pre-trade planner and a trade ledger.

Version 1 of concepts_brief.md. Everything here reads the account; nothing places orders.

Trades come from Dhan's trade book (GET /trades). One trade runs flat to flat: it starts when a
contract's position leaves zero and ends when it is back at zero, so adding to it or scaling
out is still the same trade.

Rules: every number is in app/trading_rules.py (nothing is read from data/). Day-ending rules
(all after charges): daily loss limit, profit lock (once up X, stop at Y), trade count, losing
trades. Entry rules (see `entry_breaks`): max open qty, no adding, cooldowns, call + put, time
window, setup / stop / target, expiry-day size. The gross loss limit belongs to the daily loss
guard (risk_guard.py). `check_entry` is the pre-trade gate for any future order path.

Shadow mode (the default): when a rule ends the day the app shows it and logs what it would
have done, and touches nothing. Enforced mode: the daily loss guard runs its kill sequence
(exit positions, cancel orders, Dhan's kill switch). Turning enforcement on works at once;
turning it off only takes effect from the next day, so it can't be undone in the heat of the
moment.

Charges are estimates from published rates (verify the rates before relying on them).
"""

from __future__ import annotations

import json
import math
import re
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

from app.dhan.contracts import weekly_expiry_weekday
from app.strategy.options import option_charges
from app.trading_rules import RULES

DEFAULT_RULES = RULES
# Rules that end the day whatever the shadow / enforced switch says: the trade limit (its 3rd
# losing trade is the same event) and the net daily loss limit. Others follow the switch.
HARD_RULES = {"trades", "losses", "net_loss"}
PLAN_WINDOW = timedelta(minutes=20)  # a plan ticket covers a trade opened this soon after it
OVERSIZED_LOSS = 1.10  # a loss above max_risk x this is flagged
OPTION_SEGMENTS = {"NSE_FNO", "BSE_FNO"}
TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
    "%d-%m-%Y %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
)


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _time(row: dict) -> datetime | None:
    for key in ("exchangeTime", "createTime", "updateTime"):
        raw = str(row.get(key) or "").strip()
        if not raw or raw.upper() == "NA":
            continue
        for fmt in TIME_FORMATS:
            try:
                return datetime.strptime(raw, fmt)
            except ValueError:
                continue
    return None


# ================================================================== trades
@dataclass
class Fill:
    time: datetime
    order_id: str
    security_id: str
    symbol: str
    segment: str
    side: str  # BUY / SELL
    qty: int
    price: float


def parse_fills(rows: list[dict]) -> list[Fill]:
    """Dhan trade book rows -> fills in time order (rows without a time or quantity are skipped)."""
    fills = []
    for r in rows or []:
        t = _time(r)
        qty = int(_f(r.get("tradedQuantity") or r.get("quantity")))
        side = str(r.get("transactionType") or "").upper()
        if t is None or qty <= 0 or side not in {"BUY", "SELL"}:
            continue
        fills.append(
            Fill(
                time=t,
                order_id=str(r.get("orderId") or ""),
                security_id=str(r.get("securityId") or ""),
                symbol=str(r.get("customSymbol") or r.get("tradingSymbol") or r.get("securityId")),
                segment=str(r.get("exchangeSegment") or ""),
                side=side,
                qty=qty,
                price=_f(r.get("tradedPrice") or r.get("price")),
            )
        )
    fills.sort(key=lambda f: (f.time, f.order_id))
    return fills


@dataclass
class Trade:
    id: str
    symbol: str
    security_id: str
    segment: str
    opened: datetime
    side: str  # long / short
    closed: datetime | None = None
    qty: int = 0  # largest position held
    buy_qty: int = 0
    sell_qty: int = 0
    buy_value: float = 0.0
    sell_value: float = 0.0
    orders: set = field(default_factory=set)
    n: int = 0  # 1-based, by open time
    plan_id: str | None = None
    plan: dict | None = None  # the matched plan ticket
    breaks: list = field(default_factory=list)
    entry_orders: set = field(default_factory=set)  # orders on the opening side
    added_loser: bool = False  # an add made below (long) / above (short) the average entry
    peak_total: int = 0  # most qty open across all contracts while this trade took fills

    @property
    def kind(self) -> str | None:
        """CE (call) or PE (put), read from the contract name."""
        words = set(re.split(r"[\s-]+", self.symbol.upper()))
        return "CE" if words & {"CE", "CALL"} else "PE" if words & {"PE", "PUT"} else None

    @property
    def is_open(self) -> bool:
        return self.closed is None

    @property
    def pnl(self) -> float | None:
        """Gross P&L (before charges) of a closed trade."""
        return None if self.is_open else round(self.sell_value - self.buy_value, 2)

    @property
    def charges(self) -> float | None:
        if self.is_open:
            return None
        return estimate_charges(
            self.segment, self.buy_value, self.sell_value, len(self.orders), self.opened.date()
        )

    @property
    def net(self) -> float | None:
        return None if self.is_open else round(self.pnl - self.charges, 2)

    def as_dict(self) -> dict:
        avg_buy = self.buy_value / self.buy_qty if self.buy_qty else None
        avg_sell = self.sell_value / self.sell_qty if self.sell_qty else None
        return {
            "id": self.id,
            "n": self.n,
            "symbol": self.symbol,
            "segment": self.segment,
            "side": self.side,
            "opened": self.opened.strftime("%H:%M:%S"),
            "closed": self.closed.strftime("%H:%M:%S") if self.closed else None,
            "qty": self.qty,
            "avg_buy": round(avg_buy, 2) if avg_buy is not None else None,
            "avg_sell": round(avg_sell, 2) if avg_sell is not None else None,
            "orders": len(self.orders),
            "pnl": self.pnl,
            "charges": self.charges,
            "net": self.net,
            "plan_id": self.plan_id,
            "breaks": list(self.breaks),
        }


def build_trades(fills: list[Fill]) -> list[Trade]:
    """Group fills into flat-to-flat trades per contract, numbered by open time."""
    pos: dict[tuple, int] = {}
    current: dict[tuple, Trade] = {}
    trades: list[Trade] = []
    for f in fills:
        key = (f.segment, f.security_id)
        remaining = f.qty
        sign = 1 if f.side == "BUY" else -1
        while remaining:
            held = pos.get(key, 0)
            t = current.get(key)
            if held == 0:
                t = Trade(
                    id=f"{f.order_id}-{f.security_id}",
                    symbol=f.symbol,
                    security_id=f.security_id,
                    segment=f.segment,
                    opened=f.time,
                    side="long" if sign > 0 else "short",
                )
                current[key] = t
                trades.append(t)
            # a fill that reverses the position closes this trade first, then opens the next
            step = remaining if held == 0 or (held > 0) == (sign > 0) else min(remaining, abs(held))
            if sign > 0:
                t.buy_qty += step
                t.buy_value += step * f.price
            else:
                t.sell_qty += step
                t.sell_value += step * f.price
            t.orders.add(f.order_id)
            if (sign > 0) == (t.side == "long"):
                if held:  # an add: is it below (long) / above (short) the average entry?
                    qty, value = (
                        (t.buy_qty, t.buy_value) if sign > 0 else (t.sell_qty, t.sell_value)
                    )
                    avg = (value - step * f.price) / (qty - step) if qty > step else f.price
                    t.added_loser |= f.price < avg if sign > 0 else f.price > avg
                t.entry_orders.add(f.order_id)
            held += sign * step
            pos[key] = held
            t.qty = max(t.qty, abs(held))
            t.peak_total = max(t.peak_total, sum(abs(v) for v in pos.values()))
            remaining -= step
            if held == 0:
                t.closed = f.time
                current.pop(key, None)
    trades.sort(key=lambda t: t.opened)
    for i, t in enumerate(trades, 1):
        t.n = i
    return trades


# ================================================================= charges
def estimate_charges(
    segment: str, buy_value: float, sell_value: float, orders: int, day: date
) -> float:
    """Rough round-trip charges in rupees (brokerage Rs 20 an order, statutory rates; verify)."""
    orders = max(orders, 1)
    if segment in OPTION_SEGMENTS:
        c = option_charges(buy_value, sell_value, 1, day, brokerage_per_order=0.0)
        brokerage = 20.0 * orders
        # matches dhan.co/calculators/brokerage-calculator, which leaves SEBI fees out of GST
        return round(c.total - c.gst + brokerage + 0.18 * (brokerage + c.exchange), 2)
    # equity intraday: brokerage the lower of Rs 20 and 0.03% an order
    turnover = buy_value + sell_value
    brokerage = min(20.0, 0.0003 * turnover / orders) * orders
    exchange = turnover * 0.0000297
    sebi = turnover * 10 / 1e7
    stt = sell_value * 0.00025
    stamp = buy_value * 0.00003
    return round(
        brokerage + exchange + sebi + stt + stamp + 0.18 * (brokerage + exchange + sebi), 2
    )


# ================================================================= planner
def plan_trade(
    entry: float,
    stop: float,
    lot_size: int,
    rules: dict | None = None,
    risk: float | None = None,
    loss_limit: float = 2500.0,
    day: date | None = None,
) -> dict:
    """Size a trade from a fixed rupee risk: whole lots, rounded down, target at reward_r x risk."""
    rules = {**DEFAULT_RULES, **(rules or {})}
    risk = float(risk if risk is not None else rules["risk_per_trade"])
    max_risk = float(rules["max_risk"])
    if entry <= 0 or stop <= 0 or lot_size <= 0:
        raise ValueError("Entry, stop and lot size must be above zero.")
    if entry == stop:
        raise ValueError("The stop must differ from the entry.")
    if risk > max_risk:
        raise ValueError(f"Risk per trade can't be above ₹{max_risk:,.0f}.")
    side = "long" if stop < entry else "short"
    per_unit = abs(entry - stop)
    per_lot = per_unit * lot_size
    lots = math.floor(risk / per_lot)
    warnings = []
    if lots == 0:
        if per_lot <= max_risk:
            lots = 1
            warnings.append(
                f"One lot risks ₹{per_lot:,.0f}, more than ₹{risk:,.0f} but within the "
                f"₹{max_risk:,.0f} maximum."
            )
        else:
            warnings.append(
                f"One lot risks ₹{per_lot:,.0f}, above the ₹{max_risk:,.0f} maximum: move the "
                "stop closer or skip this trade."
            )
    qty = lots * lot_size
    reward_r = float(rules["reward_r"])
    target = entry + reward_r * per_unit if side == "long" else entry - reward_r * per_unit
    risk_rs = round(qty * per_unit, 2)
    reward_rs = round(qty * per_unit * reward_r, 2)
    charges = None
    if qty:
        buy, sell = (entry, target) if side == "long" else (target, entry)
        charges = estimate_charges("NSE_FNO", buy * qty, sell * qty, 2, day or date.today())
        if 3 * (risk_rs + charges) > loss_limit:
            warnings.append(
                f"Three losses at this size (about ₹{3 * (risk_rs + charges):,.0f} with charges) "
                f"would pass the ₹{loss_limit:,.0f} daily loss limit before the 3rd loss ends."
            )
    return {
        "side": side,
        "entry": round(entry, 2),
        "stop": round(stop, 2),
        "target": round(target, 2),
        "lot_size": lot_size,
        "lots": lots,
        "qty": qty,
        "risk": risk_rs,
        "reward": reward_rs,
        "charges": charges,
        "reward_r": reward_r,
        "ok": qty > 0,
        "warnings": warnings,
    }


# ============================================================== day rules
def _hm(s: str) -> time:
    h, m = str(s).split(":")
    return time(int(h), int(m))


def is_expiry_day(day: date, rules: dict | None = None) -> bool:
    r = {**DEFAULT_RULES, **(rules or {})}
    return day.weekday() == weekly_expiry_weekday(day) or day.isoformat() in r["extra_expiry_dates"]


def _sym(s) -> str:
    return str(s or "").replace(" ", "").replace("-", "").upper()


def _match_plans(trades: list[Trade], plans: list[dict]) -> None:
    used: set[str] = set()
    for t in trades:
        best = None
        for p in plans:
            created = datetime.fromisoformat(p["created"])
            if p["id"] in used or not (t.opened - PLAN_WINDOW <= created <= t.opened):
                continue
            sym = _sym(p.get("symbol"))
            if sym and sym not in _sym(t.symbol):
                continue
            if best is None or created > datetime.fromisoformat(best["created"]):
                best = p
        if best is None:
            t.breaks.append("no plan ticket before entry")
            continue
        used.add(best["id"])
        t.plan_id, t.plan = best["id"], best
        if t.qty > int(best.get("qty") or 0):
            t.breaks.append(f"size {t.qty} is above the plan's {best.get('qty')}")


def _cooldown(prior: list[Trade], rules: dict, at: datetime) -> tuple[datetime, int, int] | None:
    """(ends, minutes, losses in a row) after the latest trade closed by ``at``, if a loss."""
    done = sorted((t for t in prior if t.closed and t.closed <= at), key=lambda t: t.closed)
    if not done or done[-1].net >= 0:
        return None
    streak = 0
    for t in reversed(done):
        if t.net >= 0:
            break
        streak += 1
    mins = int(rules["cooldown_after_two_losses_min" if streak >= 2 else "cooldown_after_loss_min"])
    return done[-1].closed + timedelta(minutes=mins), mins, streak


def entry_breaks(
    t: Trade, prior: list[Trade], plan: dict | None, plans: list[dict], rules: dict
) -> list[str]:
    """Entry rules for trade ``t`` against the trades opened before it. ``plan`` carries the
    setup, stop and target the entry was planned with (None = no plan)."""
    out: list[str] = []
    at, day = t.opened.time(), t.opened.date()
    if not (plan and plan.get("setup") and plan.get("stop") and plan.get("target")):
        out.append("entry has no setup, stop loss and target")
    if at > _hm(rules["last_entry"]):
        out.append(f"entered after {rules['last_entry']}")
    if at < _hm(rules["earliest_entry"]):
        pre_open = any(
            p.get("day") == day.isoformat()
            and datetime.fromisoformat(p["created"]).time() < _hm(rules["market_open"])
            and (not _sym(p.get("symbol")) or _sym(p["symbol"]) in _sym(t.symbol))
            for p in plans
        )
        if not pre_open:
            out.append(f"entered before {rules['earliest_entry']} without a setup planned pre-open")
    if len(t.entry_orders) > 1:
        out.append(f"added to the position ({len(t.entry_orders)} entry orders)")
        if t.added_loser:
            out.append("added to a losing position")
    expiry = is_expiry_day(day, rules)
    cap = int(rules["expiry_max_qty"] if expiry else rules["max_open_qty"])
    if t.peak_total > cap:
        out.append(
            f"{t.peak_total} qty {'on an expiry day' if expiry else 'open at once'} "
            f"is above the {cap} maximum"
        )
    cd = _cooldown(prior, rules, t.opened)
    if cd and t.opened < cd[0]:
        out.append(f"entered inside the {cd[1]}-minute cooldown after {cd[2]} loss(es) in a row")
    if t.kind and any(
        u.kind and u.kind != t.kind and (u.closed is None or u.closed > t.opened) for u in prior
    ):
        out.append("held a call and a put at the same time")
    return out


def check_entry(
    order: dict,
    trades: list[Trade],
    now: datetime,
    plans: list[dict] | None = None,
    day_pnl: float | None = None,
    rules: dict | None = None,
) -> list[str]:
    """Pre-trade gate: the reasons this entry must not be placed ([] = allowed).

    ``order``: symbol, security_id, segment, side (BUY/SELL), qty, setup, stop, target.
    Pure check. The app places no orders; any order path built later must call this first.
    """
    rules = {**DEFAULT_RULES, **(rules or {})}
    plans = plans or []
    status = evaluate(trades, day_pnl, rules, plans, now=now)
    out = [f"the day is over: {status['stop']['reason']}"] if status["stop"] else []
    if status["trades_used"] >= status["trades_allowed"]:
        out.append(f"trade limit reached ({status['trades_used']} of {status['trades_allowed']})")
    qty = int(order.get("qty") or 0)
    key = (str(order.get("segment") or ""), str(order.get("security_id") or ""))
    if any(u.is_open and (u.segment, u.security_id) == key for u in trades):
        out.append("no adding to an open position: one entry order per trade")
    hyp = Trade(
        id="new",
        symbol=str(order.get("symbol") or ""),
        security_id=key[1],
        segment=key[0],
        opened=now,
        side="long" if str(order.get("side")).upper() == "BUY" else "short",
        qty=qty,
        peak_total=qty + sum(abs(u.buy_qty - u.sell_qty) for u in trades if u.is_open),
        entry_orders={"new"},
    )
    out += entry_breaks(hyp, trades, order, plans, rules)
    return list(dict.fromkeys(out))


def evaluate(
    trades: list[Trade],
    day_pnl: float | None,
    rules: dict | None = None,
    plans: list[dict] | None = None,
    loss_limit: float = 2500.0,
    now: datetime | None = None,
    peak_hint: float = 0.0,
) -> dict:
    """Apply the day's rules to the trades so far. Returns a JSON-ready status.

    All loss / profit figures are after charges. ``peak_hint``: the best net day P&L seen so
    far (open trades included), so a profit that came and went inside one trade still locks.
    """
    rules = {**DEFAULT_RULES, **(rules or {})}
    plans = plans or []
    _match_plans(trades, plans)
    base, hard = int(rules["max_trades"]), int(rules["hard_max_trades"])
    lock, floor_at = float(rules["profit_lock_at"]), float(rules["profit_floor"])
    max_loss_day = float(rules["daily_loss_limit"])
    closed = sorted((t for t in trades if not t.is_open), key=lambda t: t.closed)
    booked = net = peak = 0.0  # booked: gross; net: after charges
    losses = 0
    allowed = base
    stop = None  # {"rule", "reason", "time"}
    for k, t in enumerate(closed, 1):
        booked += t.pnl
        net += t.net
        peak = max(peak, net)
        losses += t.net < 0
        if k == base and rules["extra_trade_if_positive"] and net > 0:
            allowed = min(hard, base + 1)
        if stop is None:
            rule = reason = None
            if net <= -max_loss_day:
                rule, reason = (
                    "net_loss",
                    f"daily loss limit of ₹{max_loss_day:,.0f} (after charges)",
                )
            elif peak >= lock and net <= floor_at:
                rule = "floor"
                reason = f"profit fell back to ₹{floor_at:,.0f} after reaching ₹{peak:,.0f}"
            elif losses >= int(rules["max_losses"]):
                rule, reason = "losses", f"{losses} losing trades"
            elif k >= allowed:
                rule, reason = "trades", f"trade limit reached ({k} trades)"
            if reason:
                stop = {"rule": rule, "reason": reason, "time": t.closed}
    if stop is None and len(trades) > hard:  # trades opened together, before any rule closes
        stop = {
            "rule": "trades",
            "reason": f"trade {hard + 1} opened, above the hard maximum of {hard}",
            "time": trades[hard].opened,
        }
    charges = round(sum(t.charges for t in closed), 2)
    day_net = round(day_pnl - charges, 2) if day_pnl is not None else None
    peak = max(peak, peak_hint, day_net or 0.0)
    floor = floor_at if peak >= lock else None
    if stop is None and floor is not None and day_net is not None and day_net <= floor:
        stop = {
            "rule": "floor",
            "reason": f"day P&L fell back to the ₹{floor:,.0f} profit floor (peak ₹{peak:,.0f})",
            "time": None,
        }
    if stop is None and day_net is not None and day_net <= -max_loss_day:
        stop = {
            "rule": "net_loss",
            "reason": f"daily loss limit of ₹{max_loss_day:,.0f} reached (after charges)",
            "time": None,
        }
    if stop is None and day_pnl is not None and day_pnl <= -loss_limit:
        # shown here, but acted on by the daily loss guard (risk_guard.py), never by this module
        stop = {
            "rule": "loss_limit",
            "reason": f"daily loss limit of ₹{loss_limit:,.0f} reached",
            "time": None,
        }

    max_loss = float(rules["max_risk"]) * OVERSIZED_LOSS
    for i, t in enumerate(trades):
        if t.n > hard:
            t.breaks.append(f"trade {t.n}: above the hard maximum of {hard}")
        if stop and stop["time"] is not None and t.opened > stop["time"]:
            t.breaks.append(f"opened after the day ended ({stop['reason']})")
        if t.pnl is not None and -t.pnl > max_loss:
            t.breaks.append(
                f"loss ₹{-t.pnl:,.0f} is above the ₹{rules['max_risk']:,.0f} maximum risk"
            )
        t.breaks += entry_breaks(t, trades[:i], t.plan, plans, rules)

    wait = None  # why no entry right now (for the planner), when the day itself is not over
    if now is not None and not stop:
        cd = _cooldown(trades, rules, now)
        if now.time() > _hm(rules["last_entry"]):
            wait = f"no new trades after {rules['last_entry']}"
        elif cd and now < cd[0]:
            wait = f"cooldown until {cd[0].strftime('%H:%M')} ({cd[1]} min after a loss)"
    used = len(trades)
    return {
        "rules": rules,
        "trades": [t.as_dict() for t in trades],
        "trades_used": used,
        "trades_allowed": allowed,
        "open_trades": sum(t.is_open for t in trades),
        "losses": losses,
        "wins": sum(t.net > 0 for t in closed),
        "booked": round(booked, 2),
        "charges": charges,
        "booked_net": round(net, 2),
        "day_net": day_net,
        "peak": round(peak, 2),
        "floor": floor,
        "day_pnl": day_pnl,
        "stop": {
            "rule": stop["rule"],
            "reason": stop["reason"],
            "time": stop["time"].strftime("%H:%M:%S") if stop["time"] else None,
        }
        if stop
        else None,
        "wait": wait,
        "breaks": sum(len(t.breaks) for t in trades),
        "can_trade": stop is None and used < allowed and wait is None,
    }


# ================================================================ service
class Discipline:
    """Stores the rules, plan tickets, ledger and shadow decisions under data/discipline/."""

    def __init__(self, data_dir: Path) -> None:
        self.dir = Path(data_dir) / "discipline"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        s = self._read_json("settings.json", {})
        self.rules: dict = dict(DEFAULT_RULES)  # numbers live in app/trading_rules.py only
        self.enforce: bool = bool(s.get("enforce", False))
        self.enforce_off_from: str | None = s.get("enforce_off_from")
        self.status: dict | None = None
        self.updated: datetime | None = None
        self.error = ""
        self._ledger_ids: set[str] = {r.get("key") for r in self._read_jsonl("ledger.jsonl")}
        self._decided: set[str] = {r.get("key") for r in self._read_jsonl("decisions.jsonl")}

    # ------------------------------------------------------------- settings
    def enforcing(self, today: date) -> bool:
        if not self.enforce:
            return False
        return not (self.enforce_off_from and today.isoformat() >= self.enforce_off_from)

    def set_enforce(self, on: bool, today: date) -> str:
        with self.lock:
            if on:
                self.enforce, self.enforce_off_from = True, None
                msg = (
                    "Enforcement on: when a daily rule ends the day, the app exits positions, "
                    "cancels orders and turns on Dhan's kill switch."
                )
            elif not self.enforcing(today):
                self.enforce, self.enforce_off_from = False, None
                msg = "Enforcement is already off (shadow mode)."
            else:
                self.enforce_off_from = (today + timedelta(days=1)).isoformat()
                msg = "Enforcement stays on for the rest of today and goes off tomorrow."
            self._save_settings()
        return msg

    def _save_settings(self) -> None:
        self._write_json(
            "settings.json",
            {
                "enforce": self.enforce,
                "enforce_off_from": self.enforce_off_from,
            },
        )

    # ----------------------------------------------------------------- plans
    def plans_for(self, day: date) -> list[dict]:
        return [p for p in self._read_jsonl("plans.jsonl") if p.get("day") == day.isoformat()]

    def save_plan(self, plan: dict, symbol: str, now: datetime, setup: str = "") -> dict:
        if not setup.strip():
            raise ValueError("Name the setup before saving: every entry needs a setup.")
        ticket = {
            "setup": setup.strip(),
            "id": now.strftime("P%Y%m%d%H%M%S%f")[:-3],
            "day": now.date().isoformat(),
            "created": now.isoformat(timespec="seconds"),
            "symbol": symbol.strip(),
            **{
                k: plan[k]
                for k in ("side", "entry", "stop", "target", "lots", "qty", "risk", "reward")
            },
        }
        self._append("plans.jsonl", ticket)
        return ticket

    # ---------------------------------------------------------------- update
    def update(
        self, now: datetime, trade_rows: list[dict], day_pnl: float | None, loss_limit: float
    ) -> tuple[dict, str | None]:
        """Evaluate today's trades.

        Returns (status, reason): reason is set the first time a rule this module enforces ends
        the day (the loss limit is left to the daily loss guard).
        """
        today = now.date()
        fills = [f for f in parse_fills(trade_rows) if f.time.date() == today]
        trades = build_trades(fills)
        charges = sum(t.charges for t in trades if not t.is_open)
        peak = self._bump_peak(today, day_pnl - charges if day_pnl is not None else 0.0)
        status = evaluate(trades, day_pnl, self.rules, self.plans_for(today), loss_limit, now, peak)
        hard = bool(status["stop"] and status["stop"]["rule"] in HARD_RULES)
        status["enforce"] = self.enforcing(today) or hard
        status["enforce_off_from"] = self.enforce_off_from
        with self.lock:
            for t in status["trades"]:
                key = f"{today.isoformat()}:{t['id']}"
                if t["closed"] and key not in self._ledger_ids:
                    self._ledger_ids.add(key)
                    self._append("ledger.jsonl", {"key": key, "day": today.isoformat(), **t})
            new = None
            if status["stop"] and status["stop"]["rule"] != "loss_limit":
                key = f"{today.isoformat()}:{status['stop']['reason']}"
                if key not in self._decided:
                    self._decided.add(key)
                    new = status["stop"]["reason"]
                    self._append(
                        "decisions.jsonl",
                        {
                            "key": key,
                            "time": now.isoformat(timespec="seconds"),
                            "reason": new,
                            "mode": "enforced" if status["enforce"] else "shadow",
                        },
                    )
            self.status, self.updated, self.error = status, now, ""
        return status, new

    def _bump_peak(self, day: date, net: float) -> float:
        """Best net day P&L seen today, kept on disk so a restart can't forget it."""
        saved = self._read_json("peak.json", {})
        peak = saved.get("peak", 0.0) if saved.get("day") == day.isoformat() else 0.0
        if net > peak:
            peak = round(net, 2)
            self._write_json("peak.json", {"day": day.isoformat(), "peak": peak})
        return peak

    def snapshot(self, today: date) -> dict:
        with self.lock:
            return {
                "status": self.status,
                "updated": self.updated.strftime("%H:%M:%S") if self.updated else None,
                "error": self.error,
                "rules": self.rules,
                "enforce": self.enforcing(today),
                "enforce_off_from": self.enforce_off_from,
            }

    # --------------------------------------------------------------- storage
    def _append(self, name: str, row: dict) -> None:
        with (self.dir / name).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")

    def _read_jsonl(self, name: str) -> list[dict]:
        try:
            lines = (self.dir / name).read_text("utf-8").splitlines()
        except FileNotFoundError:
            return []
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def _read_json(self, name: str, default):
        try:
            return json.loads((self.dir / name).read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            return default

    def _write_json(self, name: str, data) -> None:
        tmp = self.dir / f"{name}.tmp"
        tmp.write_text(json.dumps(data, indent=1), "utf-8")
        tmp.replace(self.dir / name)
