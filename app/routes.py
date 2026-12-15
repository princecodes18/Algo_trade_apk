"""Web routes: TOTP login, dashboard and small JSON API."""

from __future__ import annotations

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from app.dhan import DhanAPIError, DhanAuthError, DhanClient, DhanSession, TokenManager
from app.dhan.auth import current_totp
from app.journal import journal_options

bp = Blueprint("main", __name__)


def _tokens() -> TokenManager:
    return current_app.extensions["dhan_tokens"]


def _client(session: DhanSession) -> DhanClient:
    return DhanClient(
        session,
        base_url=current_app.config["DHAN_API_BASE_URL"],
        timeout=current_app.config["DHAN_REQUEST_TIMEOUT"],
    )


def _login_needs() -> dict[str, bool]:
    cfg = current_app.config
    return {
        "client_id": not cfg["DHAN_CLIENT_ID"],
        "pin": not cfg["DHAN_PIN"],
        "totp": not cfg["DHAN_TOTP_SECRET"],
    }


# ---------------------------------------------------------------- pages ---
@bp.get("/")
def dashboard():
    session = _tokens().load()
    if session is None:
        return redirect(url_for("main.login"))

    client = _client(session)
    sections = {
        "profile": client.get_profile,
        "funds": client.get_fund_limits,
        "holdings": client.get_holdings,
        "positions": client.get_positions,
    }
    data: dict = {}
    errors: dict[str, str] = {}
    for name, fetch in sections.items():
        try:
            data[name] = fetch()
        except DhanAPIError as exc:
            if exc.is_auth_error:
                _tokens().clear()
                flash("Your Dhan session has expired. Please sign in again.", "warning")
                return redirect(url_for("main.login"))
            errors[name] = str(exc)

    holdings = data.get("holdings") or []
    positions = data.get("positions") or []
    totals = {
        "invested": sum(
            float(h.get("totalQty") or 0) * float(h.get("avgCostPrice") or 0) for h in holdings
        ),
        "realized": sum(float(p.get("realizedProfit") or 0) for p in positions),
        "unrealized": sum(float(p.get("unrealizedProfit") or 0) for p in positions),
    }

    return render_template(
        "dashboard.html",
        dhan=session,
        profile=data.get("profile") or {},
        funds=data.get("funds") or {},
        holdings=holdings,
        positions=positions,
        totals=totals,
        errors=errors,
        risk=current_app.extensions["risk_guard"].snapshot(),
        journal=current_app.extensions["journal"].summary(),
        journal_opts=journal_options(),
    )


@bp.route("/login", methods=["GET", "POST"])
def login():
    cfg = current_app.config
    needs = _login_needs()

    if request.method == "GET":
        if _tokens().load() is not None:
            return redirect(url_for("main.dashboard"))
        return render_template("login.html", needs=needs, client_id=cfg["DHAN_CLIENT_ID"])

    client_id = cfg["DHAN_CLIENT_ID"] or request.form.get("client_id", "")
    pin = cfg["DHAN_PIN"] or request.form.get("pin", "")
    try:
        totp = (
            current_totp(cfg["DHAN_TOTP_SECRET"])
            if cfg["DHAN_TOTP_SECRET"]
            else request.form.get("totp", "")
        )
        session = _tokens().generate(client_id, pin, totp)
    except (DhanAuthError, ValueError) as exc:
        # ValueError: malformed DHAN_TOTP_SECRET in .env
        current_app.logger.warning("Dhan login failed: %s", exc)
        return (
            render_template("login.html", needs=needs, client_id=client_id, error=str(exc)),
            401,
        )

    flash(f"Connected to Dhan as {session.client_name or session.client_id}.", "success")
    return redirect(url_for("main.dashboard"))


@bp.post("/logout")
def logout():
    _tokens().clear()
    flash("Disconnected. The cached access token was removed from this computer.", "info")
    return redirect(url_for("main.login"))


# ------------------------------------------------------------------ API ---
@bp.get("/api/<resource>")
def api(resource: str):
    fetchers = {
        "profile": DhanClient.get_profile,
        "funds": DhanClient.get_fund_limits,
        "holdings": DhanClient.get_holdings,
        "positions": DhanClient.get_positions,
    }
    if resource not in fetchers:
        return jsonify(error="Unknown resource"), 404

    session = _tokens().load()
    if session is None:
        return jsonify(error="Not connected to Dhan"), 401
    try:
        return jsonify(fetchers[resource](_client(session)))
    except DhanAPIError as exc:
        if exc.is_auth_error:
            _tokens().clear()
        status = exc.status_code if exc.status_code >= 400 else 502
        return jsonify(error=str(exc), code=exc.error_code), status


@bp.get("/api/session")
def api_session():
    session = _tokens().load()
    if session is None:
        return jsonify(connected=False)
    return jsonify(
        connected=True,
        client_id=session.client_id,
        client_name=session.client_name,
        expires_at=session.expiry_time,
    )
