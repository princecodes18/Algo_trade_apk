"""Starts the Flask app inside the Android process (called by MainActivity)."""

import os
import secrets
import threading

_key = None
_lock = threading.Lock()  # Android can recreate the screen while the first start still runs


def start(files_dir: str, port: int) -> str:
    """Start the server once per process; return the key every request must carry."""
    with _lock:
        return _start(files_dir, port)


def _start(files_dir: str, port: int) -> str:
    global _key
    if _key is None:
        data = os.path.join(files_dir, "data")  # the app's private storage
        os.environ.update(
            DATA_DIR=data,
            DHAN_TOKEN_FILE=os.path.join(data, "dhan_token.json"),
            MONITOR_ONLY="1",
        )
        from werkzeug.serving import make_server

        from app import create_app
        from app.phone import require_key

        app = create_app()
        key = secrets.token_urlsafe(32)
        app.wsgi_app = require_key(app.wsgi_app, key)
        server = make_server("127.0.0.1", port, app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        _key = key
    return _key
