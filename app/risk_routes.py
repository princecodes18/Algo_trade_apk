"""Dashboard risk controls: daily loss guard settings, manual kill switch, live status."""

from __future__ import annotations

from flask import Blueprint, current_app, flash, jsonify, redirect, request, url_for

from app.dhan import DhanAPIError
from app.risk_guard import DailyLossGuard

bp = Blueprint("risk", __name__)


def _guard() -> DailyLossGuard:
    return current_app.extensions["risk_guard"]


@bp.get("/api/risk/status")
def risk_status():
    return jsonify(_guard().snapshot())


@bp.post("/risk/settings")
def risk_settings():
    enabled = request.form.get("enabled") == "on"
    try:
        limit = float(request.form.get("loss_limit", ""))
        msg = _guard().set_settings(enabled, limit)
        flash(msg, "success" if "failed" not in msg and "could not" not in msg else "warning")
    except ValueError as exc:
        flash(str(exc) if "between" in str(exc) else "Enter the loss limit in rupees.", "error")
    except DhanAPIError as exc:
        flash(f"Dhan error: {exc}", "error")
    return redirect(url_for("main.dashboard") + "#risk")


@bp.post("/risk/kill")
def risk_kill():
    if request.form.get("confirm") != "yes":
        flash("Kill switch not activated: confirmation missing.", "warning")
    elif _guard().request_kill("your trading rules for the day are met"):
        flash(
            "Kill switch sequence started: cancelling pending orders, exiting positions, "
            "then turning on Dhan's kill switch. Watch the status below.",
            "info",
        )
    else:
        flash("A kill switch sequence is already running.", "warning")
    return redirect(url_for("main.dashboard") + "#risk")
