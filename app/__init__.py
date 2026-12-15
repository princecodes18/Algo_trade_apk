"""Flask application factory."""

from __future__ import annotations

import secrets
from pathlib import Path

from flask import Flask, abort, request, session

from app.config import Config
from app.dhan import TokenManager
from app.formatting import format_inr, format_number, format_segments, format_when, pnl_class


def create_app(config_class: type[Config] = Config, **overrides) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_class)
    app.config.update(overrides)

    tokens = TokenManager(
        token_file=app.config["TOKEN_FILE"],
        auth_base_url=app.config["DHAN_AUTH_BASE_URL"],
        timeout=app.config["DHAN_REQUEST_TIMEOUT"],
    )
    app.extensions["dhan_tokens"] = tokens

    data_dir = Path(app.config["DATA_DIR"])

    from app.discipline import Discipline
    from app.risk_guard import DailyLossGuard

    discipline = Discipline(data_dir)  # daily trade rules, planner, trade ledger
    app.extensions["discipline"] = discipline
    guard = DailyLossGuard(data_dir, tokens, app.config, discipline=discipline)
    app.extensions["risk_guard"] = guard

    from app.ict_chart import ChartService

    chart = ChartService(data_dir)
    app.extensions["ict_chart"] = chart

    from app.dhan.instruments import StockMaster

    # NSE stock symbol -> Dhan security ID, so the ICT chart can open any stock
    stocks = StockMaster(data_dir, enabled=bool(app.config.get("DHAN_INSTRUMENTS_ENABLED", True)))
    app.extensions["stocks"] = stocks
    chart.data.stocks = stocks

    from app.market.context import MarketContext

    nse_on = app.config.get("NSE_ENABLED", True)
    market = MarketContext(data_dir, enabled=nse_on)
    app.extensions["market"] = market

    from app.market.markets import MarketsService
    from app.market.research import ResearchService
    from app.market.since_open import SinceOpen

    markets = MarketsService(data_dir, market, enabled=nse_on)
    app.extensions["markets"] = markets
    app.extensions["since_open"] = SinceOpen(data_dir, markets, enabled=nse_on)
    app.extensions["research"] = ResearchService(
        data_dir, nse=market.nse, news=markets.news, enabled=nse_on
    )
    from app.market.explain import NewsExplainer

    app.extensions["news_explainer"] = NewsExplainer(
        markets, app.extensions["research"], app.extensions["since_open"]
    )

    from app.dhan.feed import FeedHub

    def _trading_day(d) -> bool:
        try:
            return market.calendar.is_trading_day(d)
        except Exception:  # noqa: BLE001 - holiday list unavailable: weekdays
            return d.weekday() < 5

    feed = FeedHub(
        tokens,
        url=app.config.get("DHAN_FEED_URL", "wss://api-feed.dhan.co"),
        enabled=bool(app.config.get("FEED_ENABLED", True)),
        is_trading_day=_trading_day,
    )
    app.extensions["feed"] = feed
    chart.data.feed = feed  # the ICT chart's live candles include the feed's ticks

    from app.journal import Journal

    app.extensions["journal"] = guard.journal = Journal(data_dir)

    if app.config.get("SERVICES_AUTOSTART"):

        @app.before_request
        def _start_background_services() -> None:
            # Runs in the process that serves requests (not the debug reloader's watcher).
            if not guard.running:  # live P&L tracking; acts only when enabled
                guard.start()
            if not feed.running:  # one live-feed connection for the whole app
                feed.start()

    app.jinja_env.filters["inr"] = format_inr
    app.jinja_env.filters["num"] = format_number
    app.jinja_env.filters["pnl_class"] = pnl_class
    app.jinja_env.filters["segments"] = format_segments
    app.jinja_env.filters["when"] = format_when

    _install_csrf(app)
    if app.config.get("MONITOR_ONLY"):
        _install_monitor_only(app)

    from app.chart_routes import bp as chart_bp
    from app.discipline_routes import bp as discipline_bp
    from app.feed_routes import bp as feed_bp
    from app.journal_routes import bp as journal_bp
    from app.market_routes import bp as market_bp
    from app.markets_routes import markets_bp, research_bp
    from app.risk_routes import bp as risk_bp
    from app.routes import bp

    app.register_blueprint(bp)
    app.register_blueprint(chart_bp)
    app.register_blueprint(feed_bp)
    app.register_blueprint(risk_bp)
    app.register_blueprint(discipline_bp)
    app.register_blueprint(journal_bp)
    app.register_blueprint(market_bp)
    app.register_blueprint(markets_bp)
    app.register_blueprint(research_bp)
    return app


def _install_monitor_only(app: Flask) -> None:
    """Refuse every request that could make the guard act on the Dhan account."""
    guard = app.extensions["risk_guard"]
    guard.enabled = False
    app.extensions["discipline"].enforce = False
    # The hard daily rules switch enforcement on by themselves, and then call this: make it a no-op.
    guard._kill = lambda reason, source: False  # noqa: SLF001

    @app.before_request
    def _refuse() -> None:
        if request.method == "POST" and (
            request.blueprint == "risk" or request.endpoint == "discipline.discipline_enforce"
        ):
            abort(403, description="Monitor only: change the guard on the PC or in Dhan's app.")


def _install_csrf(app: Flask) -> None:
    """Minimal CSRF protection: every POST must echo the per-session token.

    This matters for a trading app — without it any website you visit could
    submit forms to your local server.
    """

    def csrf_token() -> str:
        if "_csrf" not in session:
            session["_csrf"] = secrets.token_urlsafe(32)
        return session["_csrf"]

    @app.before_request
    def _check_csrf() -> None:
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            sent = request.form.get("_csrf") or request.headers.get("X-CSRF-Token", "")
            expected = session.get("_csrf", "")
            if not expected or not secrets.compare_digest(sent, expected):
                abort(400, description="Invalid or missing CSRF token. Reload the page and retry.")

    app.jinja_env.globals["csrf_token"] = csrf_token
