"""Market context feed for the dashboard (NSE public data + Dhan daily candles; read-only)."""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify

from app.dhan import DhanClient, TokenManager
from app.market.context import MarketContext

bp = Blueprint("market", __name__)


@bp.get("/api/market/context")
def context():
    tokens: TokenManager = current_app.extensions["dhan_tokens"]
    svc: MarketContext = current_app.extensions["market"]
    session = tokens.load()
    client = (
        DhanClient(session, base_url=current_app.config["DHAN_API_BASE_URL"], timeout=60)
        if session is not None
        else None
    )
    return jsonify(svc.snapshot(client))
