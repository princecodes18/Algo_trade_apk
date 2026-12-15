"""Trading journal API used by the dashboard's journal tile and pop-up.

One journal entry covers one trading day and holds that day's trades. A save sends the whole
day as multipart form data: ``payload`` is the day as JSON, and each trade's new screenshots
come as ``images-<upload key>`` files.

All writes are POST (CSRF-protected by the app's before_request hook; the JS sends the
token in the X-CSRF-Token header). Screenshots are served only by their random file name.
"""

from __future__ import annotations

import json
from datetime import date

from flask import Blueprint, abort, current_app, jsonify, request, send_file

from app.analytics import RANGES, analyse, journal_trades
from app.dhan import DhanAPIError
from app.dhan.client import DhanClient
from app.journal import DuplicateDay, Journal, JournalError
from app.journal_import import day_trades
from app.risk_guard import ist_now

bp = Blueprint("journal", __name__)


def _journal() -> Journal:
    return current_app.extensions["journal"]


def _payload() -> dict:
    try:
        data = json.loads(request.form.get("payload") or "")
    except ValueError:
        raise JournalError("The entry could not be read. Reload the page and retry.") from None
    if not isinstance(data, dict):
        raise JournalError("The entry could not be read. Reload the page and retry.")
    return data


def _files(key: str) -> list:
    return request.files.getlist(f"images-{key}")


@bp.get("/api/journal")
def journal_list():
    j = _journal()
    return jsonify(entries=j.entries(), summary=j.summary(), checklist=j.checklist())


@bp.post("/api/journal")
def journal_create():
    try:
        entry = _journal().create(_payload(), _files)
    except DuplicateDay as exc:
        return jsonify(error=str(exc), id=exc.entry_id), 409
    except JournalError as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(entry=entry, summary=_journal().summary()), 201


@bp.post("/api/journal/checklist")
def journal_checklist():
    body = request.get_json(silent=True) or {}
    try:
        items = _journal().set_checklist(body.get("items"))
    except JournalError as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(checklist=items)


@bp.post("/api/journal/import")
def journal_import():
    """Add a day's closed trades from Dhan (read-only calls) to that day's entry."""
    try:
        day = date.fromisoformat(str((request.get_json(silent=True) or {}).get("date")))
    except ValueError:
        return jsonify(error="Choose the day to import."), 400
    today = ist_now().date()
    if day > today:
        return jsonify(error="That day has not happened yet."), 400
    session = current_app.extensions["dhan_tokens"].load()
    if session is None:
        return jsonify(error="Sign in to Dhan to import trades."), 400
    client = DhanClient(
        session,
        base_url=current_app.config["DHAN_API_BASE_URL"],
        timeout=current_app.config["DHAN_REQUEST_TIMEOUT"],
    )
    try:
        if day == today:
            rows = client.get_trades()
            orders = client.get_orders() + client.get_super_orders()
        else:  # Dhan keeps no order book for past days
            rows, orders = client.get_trade_history(day.isoformat(), day.isoformat()), []
    except DhanAPIError as exc:
        return jsonify(error=f"Could not load the trades: {exc}"), 502
    plans = current_app.extensions["discipline"].plans_for(day)
    found = day_trades(rows, orders, plans, day)
    added = _journal().add_auto(day.isoformat(), found, again=True)
    entry = next((e for e in _journal().entries() if e["date"] == day.isoformat()), None)
    return jsonify(found=len(found), added=added, id=entry["id"] if entry else None)


@bp.post("/api/journal/<entry_id>")
def journal_update(entry_id: str):
    try:
        entry = _journal().update(entry_id, _payload(), _files)
    except DuplicateDay as exc:
        return jsonify(error=str(exc), id=exc.entry_id), 409
    except JournalError as exc:
        return jsonify(error=str(exc)), 400
    except KeyError:
        return jsonify(error="That journal entry no longer exists."), 404
    return jsonify(entry=entry, summary=_journal().summary())


@bp.post("/api/journal/<entry_id>/delete")
def journal_delete(entry_id: str):
    if not _journal().delete(entry_id):
        return jsonify(error="That journal entry no longer exists."), 404
    return jsonify(ok=True, summary=_journal().summary())


@bp.get("/journal/image/<name>")
def journal_image(name: str):
    path = _journal().image_path(name)
    if path is None:
        abort(404)
    resp = send_file(path, max_age=86400)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@bp.get("/api/journal/analytics")
def journal_analytics():
    """Performance and risk statistics of the journaled trades (?range=7d|30d|all, ?capital=)."""
    range_key = request.args.get("range", "30d")
    if range_key not in RANGES:
        range_key = "30d"
    try:
        capital = float(request.args.get("capital") or 0) or None
    except ValueError:
        capital = None
    rules = current_app.extensions["discipline"].rules
    return jsonify(
        analyse(
            journal_trades(_journal().entries()),
            ist_now().date(),
            range_key,
            capital=capital,
            risk_per_trade=float(rules["risk_per_trade"]),
            loss_limit=current_app.extensions["risk_guard"].loss_limit,
        )
    )
