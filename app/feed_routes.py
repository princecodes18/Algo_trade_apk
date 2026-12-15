"""Live feed for the browser: a status endpoint (navbar badge) and a Server-Sent Events stream."""

from __future__ import annotations

import json
import time as _time

from flask import Blueprint, Response, current_app, jsonify, request, stream_with_context

from app.dhan.feed import FeedHub

bp = Blueprint("feed", __name__)

STREAM_FOR_S = 300  # each stream ends after 5 minutes; the browser reconnects by itself
KEEPALIVE_S = 15
MIN_GAP_S = 0.25  # at most 4 updates a second


def _hub() -> FeedHub:
    return current_app.extensions["feed"]


def _symbols() -> list[str]:
    raw = request.args.get("symbols", "NIFTY")
    return [s.strip().upper() for s in raw.split(",") if s.strip()][:10]


@bp.get("/api/feed/status")
def feed_status():
    snap = _hub().snapshot([])
    snap.pop("quotes", None)
    return jsonify(snap)


@bp.get("/api/feed/stream")
def feed_stream():
    hub, symbols = _hub(), _symbols()

    def events():
        yield "retry: 3000\n\n"
        seq, end = -1, _time.monotonic() + STREAM_FOR_S
        while _time.monotonic() < end:
            new = hub.wait(seq, KEEPALIVE_S)
            if new == seq:
                yield ": keep-alive\n\n"
                continue
            seq = new
            yield f"data: {json.dumps(hub.snapshot(symbols))}\n\n"
            _time.sleep(MIN_GAP_S)

    return Response(
        stream_with_context(events()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
