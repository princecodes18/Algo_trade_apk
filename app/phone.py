"""The Android build's extra lock: any app on a phone can reach 127.0.0.1, so require a key."""

from __future__ import annotations

import secrets

from werkzeug.http import parse_cookie


def require_key(wsgi_app, key: str):
    """Answer 403 unless the request carries the ``app_key`` cookie only our WebView has."""

    def wrapped(environ, start_response):
        sent = parse_cookie(environ).get("app_key", "")
        if not secrets.compare_digest(sent.encode(), key.encode()):
            start_response("403 FORBIDDEN", [("Content-Type", "text/plain")])
            return [b"Forbidden"]
        return wsgi_app(environ, start_response)

    return wrapped
