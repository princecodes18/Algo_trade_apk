"""Turns Dhan trade-book rows into journal trades. Pure mapping: nothing here calls the broker.

Trades run flat to flat (app/discipline.py). Filled in: time, session, instrument, direction,
entry, exit, quantity, stop-loss, target and net P&L (after *estimated* charges). The stop and
target come from the saved plan ticket; without one, the stop is the trigger of a stop-loss
order in the order book (today only). Everything else is left for the user.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from app.discipline import Trade, _f, _time, build_trades, evaluate, parse_fills


def _session(t: time) -> str:  # TI killzones (IST)
    if time(9, 30) <= t < time(10, 30):
        return "Morning killzone"
    if time(13, 30) <= t < time(14, 30):
        return "Afternoon killzone"
    return "Mid-day" if time(10, 30) <= t < time(13, 30) else "Other"


def _super_stops(trade: Trade, orders: list[dict], filled: set[str]) -> list[tuple]:
    """(placed, price) of the stop-loss legs of this trade's super orders."""
    side = "BUY" if trade.side == "long" else "SELL"
    mine = [
        o
        for o in orders
        if o.get("legDetails")
        and str(o.get("securityId")) == trade.security_id
        and o.get("exchangeSegment") == trade.segment
        and o.get("transactionType") == side
        and _f(o.get("filledQty")) > 0
    ]
    start = trade.opened - timedelta(minutes=1)
    # Matched by entry order ID. Some are listed under an ID with no fills: match those by time.
    mine = [o for o in mine if str(o.get("orderId")) in trade.orders] or [
        o
        for o in mine
        if str(o.get("orderId")) not in filled
        and start <= (_time({"createTime": o.get("createTime")}) or datetime.min) <= trade.closed
    ]
    return [
        (_time({"createTime": o.get("createTime")}) or trade.opened, _f(leg.get("price")))
        for o in mine
        for leg in o["legDetails"]
        if leg.get("legName") == "STOP_LOSS_LEG"
    ]


def _order_stop(trade: Trade, orders: list[dict], entry: float, filled: set[str]) -> float | None:
    """Price of the first stop-loss set for this trade, if it is on the loss side.

    shortcut: Dhan keeps only the latest price, so a stop that was moved but is still on the
    loss side reads as the moved value; a plan ticket keeps the initial one.
    """
    exit_side = "SELL" if trade.side == "long" else "BUY"
    found = _super_stops(trade, orders, filled)
    for o in orders:
        placed = _time({"createTime": o.get("createTime")})
        if (
            str(o.get("securityId")) == trade.security_id
            and o.get("exchangeSegment") == trade.segment
            and o.get("transactionType") == exit_side
            and str(o.get("orderType", "")).startswith("STOP_LOSS")
            and placed is not None
            and trade.opened - timedelta(minutes=1) <= placed <= trade.closed
        ):
            found.append((placed, _f(o.get("triggerPrice"))))
    for _, trigger in sorted(found):
        if trigger > 0 and (trigger < entry if trade.side == "long" else trigger > entry):
            return trigger
    return None


def closed_trades(trade_rows: list[dict], day: date) -> list[Trade]:
    fills = [f for f in parse_fills(trade_rows) if f.time.date() == day]
    return [t for t in build_trades(fills) if not t.is_open]


def source_id(day: date, trade: Trade) -> str:
    return f"{day.isoformat()}:{trade.id}"


def day_trades(
    trade_rows: list[dict], orders: list[dict], plans: list[dict], day: date
) -> list[dict]:
    """The day's closed trades as journal trade fields. `orders` may include super orders."""
    fills = [f for f in parse_fills(trade_rows) if f.time.date() == day]
    all_trades = build_trades(fills)
    filled = {f.order_id for f in parse_fills(trade_rows)}
    evaluate(all_trades, None, None, plans)  # matches plans and writes each trade's rule breaks
    by_id = {p["id"]: p for p in plans}
    out = []
    for t in (t for t in all_trades if not t.is_open):
        long = t.side == "long"
        buy, sell = t.buy_value / t.buy_qty, t.sell_value / t.sell_qty
        entry, exit_ = (buy, sell) if long else (sell, buy)
        plan = by_id.get(t.plan_id) or {}
        stop = plan.get("stop") if plan.get("side") == t.side else None
        out.append(
            {
                "source_id": source_id(day, t),
                "time": t.opened.strftime("%H:%M"),
                "session": _session(t.opened.time()),
                "instrument": t.symbol[:80],
                "direction": "Long" if long else "Short",
                "entry": round(entry, 2),
                "stop": stop if stop else _order_stop(t, orders, entry, filled),
                "tp1": plan.get("target") if stop else None,
                "tp2": None,
                "qty": float(t.qty),
                "exit": round(exit_, 2),
                "pnl": t.net,
                "rules_broken": list(t.breaks),  # app/trading_rules.py, checked by discipline.py
            }
        )
    return out
