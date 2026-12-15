"""Dashboard trading discipline: today's rules status, the pre-trade planner, enforcement."""

from __future__ import annotations

from datetime import timedelta

from flask import Blueprint, current_app, flash, jsonify, redirect, request, url_for

from app.dhan import DhanAPIError
from app.dhan.client import DhanClient
from app.discipline import Discipline, plan_trade
from app.risk_guard import day_pnl, ist_now
from app.strategy.options import nifty_lot_size

bp = Blueprint("discipline", __name__)
STALE = timedelta(seconds=30)  # refresh on request when the loss guard hasn't updated lately


def _discipline() -> Discipline:
    return current_app.extensions["discipline"]


def _refresh() -> None:
    """Read today's trade book and positions when the background guard hasn't (read-only)."""
    d = _discipline()
    now = ist_now()
    guard = current_app.extensions["risk_guard"]
    if guard.running or (d.updated is not None and now - d.updated < STALE):
        return  # the running guard records decisions and logs their events itself
    session = guard.tokens.load()
    if session is None:
        d.error = "Sign in to Dhan to see today's trades."
        return
    client = DhanClient(
        session,
        base_url=current_app.config["DHAN_API_BASE_URL"],
        timeout=current_app.config["DHAN_REQUEST_TIMEOUT"],
    )
    try:
        rows = client.get_trades()
        pnl = guard.pnl if guard.pnl is not None else day_pnl(client.get_positions())[0]
    except DhanAPIError as exc:
        d.error = f"Could not load the trade book: {exc}"
        return
    d.update(now, rows, pnl, guard.loss_limit)


@bp.get("/api/discipline")
def discipline_status():
    _refresh()
    today = ist_now().date()
    # current NIFTY lot size as the planner's default (check it before trading)
    return jsonify({**_discipline().snapshot(today), "nifty_lot": nifty_lot_size(today)})


@bp.post("/api/discipline/plan")
def discipline_plan():
    body = request.get_json(silent=True) or {}
    d = _discipline()
    guard = current_app.extensions["risk_guard"]
    try:
        entry = float(body.get("entry"))
        stop = float(body.get("stop"))
        lot_size = int(body.get("lot_size"))
        risk = float(body["risk"]) if body.get("risk") not in (None, "") else None
        plan = plan_trade(entry, stop, lot_size, d.rules, risk, guard.loss_limit, ist_now().date())
    except (TypeError, ValueError) as exc:
        msg = (
            str(exc)
            if "must" in str(exc) or "can't" in str(exc)
            else "Enter numbers for entry, stop and lot size."
        )
        return jsonify({"error": msg}), 400
    out = {"plan": plan}
    if body.get("save"):
        status = d.status or {}
        if status and not status.get("can_trade", True):
            out["blocked"] = (
                f"Today's rules say stop: {status['stop']['reason']}."
                if status.get("stop")
                else f"Not now: {status['wait']}."
                if status.get("wait")
                else "Today's trade limit is used up."
            )
        if not plan["ok"]:
            return jsonify({**out, "error": "This plan has no size to trade."}), 400
        try:
            out["ticket"] = d.save_plan(
                plan, str(body.get("symbol") or ""), ist_now(), str(body.get("setup") or "")
            )
        except ValueError as exc:
            return jsonify({**out, "error": str(exc)}), 400
    return jsonify(out)


@bp.post("/discipline/enforce")
def discipline_enforce():
    on = request.form.get("enforce") == "on"
    if on and request.form.get("confirm") != "yes":
        flash("Enforcement not changed: confirmation missing.", "warning")
    else:
        flash(_discipline().set_enforce(on, ist_now().date()), "info")
    return redirect(url_for("main.dashboard") + "#discipline")
