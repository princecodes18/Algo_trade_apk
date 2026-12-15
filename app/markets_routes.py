"""Markets and Research pages and their JSON feeds (NSE public data; read-only, no orders)."""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify, render_template, request

from app.market.context import SECTORS
from app.market.markets import MarketsService
from app.market.nse import NseError
from app.market.research import ResearchService
from app.market.since_open import NO_RECORD

markets_bp = Blueprint("markets", __name__)
research_bp = Blueprint("research", __name__)


def _markets() -> MarketsService:
    return current_app.extensions["markets"]


def _research() -> ResearchService:
    return current_app.extensions["research"]


# ------------------------------------------------------------------ markets
@markets_bp.get("/markets")
def page():
    return render_template("markets.html", sectors=[lab for lab, _ in SECTORS])


@markets_bp.get("/api/markets/sector")
def sector():
    try:
        return jsonify(_markets().sector(request.args.get("name", "Bank")))
    except KeyError:
        return jsonify(error="Unknown sector"), 404


@markets_bp.get("/api/markets/movers")
def movers():
    return jsonify(_markets().movers())


@markets_bp.get("/api/markets/since-open")
def since_open():
    since = request.args.get("since", "0")
    session = request.args.get("session") or None
    feed = current_app.extensions["since_open"].feed(
        since=int(since) if since.isdigit() else 0, session=session
    )
    return jsonify(feed), (404 if feed.get("error") == NO_RECORD else 200)


@markets_bp.get("/api/news/explain")
def news_explain():
    """Plain-language explainer for one headline (rules only, from the headline and prices)."""
    a = request.args
    title = (a.get("title") or "").strip()
    if not title:
        return jsonify(error="No headline given"), 400
    return jsonify(
        current_app.extensions["news_explainer"].explain(
            title,
            source=a.get("source", ""),
            published=a.get("time", ""),
            link=a.get("link", ""),
            context=a.get("context", "market"),
        )
    )


@markets_bp.get("/api/markets/news")
def news():
    # ?refresh=1 fetches the latest headlines now instead of the 15-minute cached copy
    return jsonify(_markets().market_news(fresh=request.args.get("refresh") == "1"))


# ----------------------------------------------------------------- research
@research_bp.get("/research")
def research_page():
    return render_template("research.html", sym=(request.args.get("sym") or "").strip().upper())


@research_bp.get("/api/research/search")
def research_search():
    return jsonify(_research().search(request.args.get("q", "")))


@research_bp.get("/api/research/<sym>")
def research_note(sym: str):
    try:
        return jsonify(_research().note(sym, fresh=request.args.get("fresh") == "1"))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except NseError as exc:
        return jsonify(error=f"Could not load {sym.upper()} from NSE: {exc}"), 502
