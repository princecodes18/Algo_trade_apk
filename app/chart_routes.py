"""ICT chart page and its JSON feed."""

from __future__ import annotations

from datetime import date

from flask import Blueprint, current_app, jsonify, render_template, request

from app.dhan import DhanAPIError, DhanClient, TokenManager
from app.dhan.instruments import InstrumentError, StockMaster, valid_symbol
from app.ict_chart import INSTRUMENTS, LAYER_GROUPS, LAYER_NAMES, LAYERS, TIMEFRAMES, ChartService

bp = Blueprint("chart", __name__)


def _tokens() -> TokenManager:
    return current_app.extensions["dhan_tokens"]


def _service() -> ChartService:
    return current_app.extensions["ict_chart"]


def _stocks() -> StockMaster:
    return current_app.extensions["stocks"]


@bp.get("/chart")
def chart_page():
    return render_template(
        "chart.html",
        instruments=list(INSTRUMENTS),
        timeframes={
            tf: {"htf": v[1], "sessions": v[2], "max": v[3]} for tf, v in TIMEFRAMES.items()
        },
        layers=LAYERS,
        layer_groups=LAYER_GROUPS,
        layer_names=LAYER_NAMES,
        connected=_tokens().load() is not None,
        # ?symbol=RELIANCE opens that chart; ?embed=1 is the pop-up version (no page links,
        # and it does not change the chart settings saved in this browser)
        start_symbol=sym if valid_symbol(sym := request.args.get("symbol", "").upper()) else "",
        embed=request.args.get("embed") == "1",
    )


@bp.get("/api/ict/symbols")
def chart_symbols():
    """NSE stocks the chart can open (Dhan's instrument list), for the symbol search."""
    try:
        return jsonify(stocks=_stocks().search(request.args.get("q", "")))
    except InstrumentError as exc:
        return jsonify(stocks=[], error=str(exc))


@bp.get("/api/ict/chart")
def chart_data():
    session = _tokens().load()
    if session is None:
        return jsonify(error="Sign in to Dhan first (dashboard) to load market data."), 401
    symbol = request.args.get("symbol", "NIFTY").upper()
    if not valid_symbol(symbol):
        return jsonify(error="Bad symbol"), 400
    tf = request.args.get("tf", "5m")
    end_arg = request.args.get("end", "live")
    try:
        sessions = int(request.args["sessions"]) if request.args.get("sessions") else None
        end = None if end_arg in ("", "live") else date.fromisoformat(end_arg)
    except ValueError:
        return jsonify(error="Bad sessions or end date"), 400
    client = DhanClient(session, base_url=current_app.config["DHAN_API_BASE_URL"], timeout=60)
    try:
        models = request.args.get("models", "1") != "0"
        return jsonify(_service().build(client, symbol, tf, sessions, end, models))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except InstrumentError as exc:
        return jsonify(error=str(exc)), 502
    except DhanAPIError as exc:
        if exc.is_auth_error:
            _tokens().clear()
            return jsonify(error="Dhan session expired. Sign in again."), 401
        return jsonify(error=f"Dhan error: {exc}"), 502
