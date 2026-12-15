"""Dhan live feed hub. The WebSocket is faked: nothing here connects to Dhan."""

from __future__ import annotations

import json
import struct
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.dhan import feed as feedmod
from app.dhan.feed import FeedHub, merge_minutes, parse_packet, subscribe_message
from app.ict_chart import ChartData
from app.strategy.bars import Bar

NOW = datetime(2026, 12, 7, 10, 30, 20)  # a Monday, IST


def ticker(sid, ltp, seg=0, ltt=1_765_000_000):
    return struct.pack("<BHBIfI", 2, 16, seg, sid, ltp, ltt)


def prev_close(sid, px, seg=0):
    return struct.pack("<BHBIfI", 6, 16, seg, sid, px, 0)


def disconnect(code):
    return struct.pack("<BHBIH", 50, 10, 0, 0, code)


def epoch(hm, day="2026-12-07"):
    return int(datetime.fromisoformat(f"{day}T{hm}").replace(tzinfo=UTC).timestamp())


class Tokens:
    def __init__(self, token="tok-SECRET-123"):  # noqa: S107 - a fake token
        self.token = token

    def load(self):
        return (
            SimpleNamespace(client_id="1000000001", access_token=self.token) if self.token else None
        )


class FakeWS:
    def __init__(self, packets, on_empty="timeout"):
        self.packets, self.sent, self.closed, self.on_empty = list(packets), [], False, on_empty

    def send(self, msg):
        self.sent.append(msg)

    def recv(self, timeout=None):
        if self.packets:
            return self.packets.pop(0)
        if self.on_empty == "drop":
            raise ConnectionError("connection reset")
        raise TimeoutError

    def close(self):
        self.closed = True


def hub(**kw):
    kw.setdefault("clock", lambda: NOW)
    return FeedHub(Tokens(), **kw)


def test_packets_decode_like_dhans_v2_layout():
    assert parse_packet(ticker(13, 25612.35)) == {
        "kind": "ticker",
        "seg": 0,
        "sid": 13,
        "ltp": 25612.35,
        "ltt": 1_765_000_000,
    }
    assert parse_packet(prev_close(13, 25480.0))["prev_close"] == 25480.0
    assert parse_packet(disconnect(806)) == {"kind": "disconnect", "reason": 806}
    assert parse_packet(b"\x02\x00") is None and parse_packet(b"\x63" + bytes(20)) is None
    msgs = [json.loads(m) for m in subscribe_message([(str(i), "NSE_EQ") for i in range(230)])]
    assert [m["InstrumentCount"] for m in msgs] == [100, 100, 30]  # Dhan: 100 per message
    assert msgs[0]["RequestCode"] == 15 and msgs[0]["InstrumentList"][0] == {
        "ExchangeSegment": "NSE_EQ",
        "SecurityId": "0",
    }


def test_ticks_build_minute_candles_and_the_days_change():
    h = hub()
    h.handle(parse_packet(prev_close(13, 25000.0)), NOW)
    for sec, px in ((5, 25100.0), (20, 25140.0), (40, 25090.0)):
        h.handle(parse_packet(ticker(13, px)), NOW.replace(second=sec))
    h.handle(parse_packet(ticker(13, 25120.0)), NOW.replace(minute=31, second=2))
    h.handle(parse_packet(ticker(99, 1.0)), NOW)  # not subscribed: ignored
    q = h.snapshot(["NIFTY"])["quotes"]["NIFTY"]
    assert q["ltp"] == 25120.0 and q["change_pct"] == 0.48 and q["prev_close"] == 25000.0
    bars = h.minute_bars("NIFTY", NOW.date())
    assert [(b["time"], b["open"], b["high"], b["low"], b["close"]) for b in bars] == [
        (epoch("10:30"), 25100.0, 25140.0, 25090.0, 25090.0),
        (epoch("10:31"), 25120.0, 25120.0, 25120.0, 25120.0),
    ]
    assert q["bar"]["time"] == epoch("10:31")
    h.handle(parse_packet(ticker(13, 25200.0)), NOW.replace(hour=15, minute=31))  # after the close
    assert len(h.minute_bars("NIFTY", NOW.date())) == 2


def test_merge_keeps_dhans_candles_and_adds_the_live_minutes():
    t = lambda hm: datetime.fromisoformat(f"2026-12-07T{hm}")  # noqa: E731
    rest = [Bar(t("10:29"), 10, 12, 9, 11), Bar(t("10:30"), 11, 13, 10, 12)]
    live = [
        {"time": epoch("10:29"), "open": 99, "high": 99, "low": 99, "close": 99},
        {"time": epoch("10:30"), "open": 12, "high": 14, "low": 11.5, "close": 13.5},
        {"time": epoch("10:31"), "open": 13.5, "high": 13.6, "low": 13.4, "close": 13.4},
    ]
    out = merge_minutes(rest, live, Bar, now=t("10:30:40"))
    assert [(b.t.strftime("%H:%M"), b.o, b.h, b.l, b.c) for b in out] == [
        ("10:29", 10, 12, 9, 11),  # a closed minute stays Dhan's
        ("10:30", 11, 14, 10, 13.5),  # the forming minute: Dhan's open, the feed's latest
        ("10:31", 13.5, 13.6, 13.4, 13.4),
    ]
    assert merge_minutes(rest, [], Bar, now=t("10:31")) == rest


def test_session_goes_live_then_reports_dhans_disconnect_reason():
    ws = FakeWS([prev_close(13, 25000.0), ticker(13, 25010.0), disconnect(806)])
    h = hub(connect=lambda url: ws)
    seen = []
    orig = h._set_state
    h._set_state = lambda s, d="": (seen.append(s), orig(s, d))[1]
    assert h._session("1000000001", "tok-SECRET-123") == 600.0
    assert seen == ["connecting", "live", "error"] and "Data API plan" in h.detail
    sub = json.loads(ws.sent[0])
    assert {"ExchangeSegment": "IDX_I", "SecurityId": "13"} in sub["InstrumentList"]
    assert ws.closed and h.snapshot(["NIFTY"])["quotes"]["NIFTY"]["ltp"] == 25010.0


def test_expired_token_waits_for_a_new_sign_in_and_errors_hide_the_token():
    h = hub(connect=lambda url: FakeWS([disconnect(807)]))
    assert h._session("1000000001", "tok-SECRET-123") == 0.0 and h.state == "signed_out"

    def boom(url):
        raise OSError(f"failed to open {url}")

    h = hub(connect=boom)
    assert h._session("1000000001", "tok-SECRET-123") == 5.0
    assert "tok-SECRET-123" not in h.detail and "***" in h.detail


def test_silent_or_dropped_connections_reconnect(monkeypatch):
    monkeypatch.setattr(feedmod, "STALE_S", -1.0)  # any silence counts as stale
    h = hub(connect=lambda url: FakeWS([]))
    assert h._session("1000000001", "tok") == 2.0 and h.state == "reconnecting"
    monkeypatch.setattr(feedmod, "STALE_S", 30.0)
    h = hub(connect=lambda url: FakeWS([ticker(13, 1.0)], on_empty="drop"))
    assert h._session("1000000001", "tok") == -1.0  # it had been live: retry soon
    assert "connection reset" in h.detail


def test_outside_market_hours_the_feed_does_not_connect():
    calls = []
    sunday = datetime(2026, 12, 6, 10, 0)
    h = FeedHub(Tokens(), clock=lambda: sunday, connect=lambda u: calls.append(u))
    h.start()
    for _ in range(100):
        if h.state == "closed":
            break
        h.stop_evt.wait(0.02)
    h.stop()
    assert h.state == "closed" and calls == []


def test_the_chart_adds_live_ticks_to_todays_candles(tmp_path):
    class Client:
        def intraday(self, *a):
            ts = [epoch("04:59", "2026-12-07"), epoch("05:00", "2026-12-07")]  # 10:29, 10:30 IST
            return {"timestamp": ts, "open": [1, 2], "high": [1, 2], "low": [1, 2], "close": [1, 2]}

    data = ChartData(tmp_path)
    data.feed = SimpleNamespace(
        minute_bars=lambda sym, day: [
            {"time": epoch("10:31"), "open": 3, "high": 3, "low": 3, "close": 3},
        ]
    )
    bars, src, is_open = data._today_bars(Client(), "NIFTY", datetime(2026, 12, 7, 10, 31, 30))
    assert [b.t.strftime("%H:%M") for b in bars] == ["10:29", "10:30", "10:31"]
    assert src == "intraday API + Dhan live feed" and is_open


@pytest.fixture
def fed(app):
    h = app.extensions["feed"]
    h.handle(parse_packet(prev_close(13, 25000.0)), NOW)
    h.handle(parse_packet(ticker(13, 25050.0)), NOW)
    return h


def test_status_and_stream_endpoints(client, fed):
    s = client.get("/api/feed/status").get_json()
    assert s["state"] == "off" and "quotes" not in s  # tests run with FEED_ENABLED off
    r = client.get("/api/feed/stream?symbols=nifty")
    assert r.mimetype == "text/event-stream"
    chunks = (c.decode() for c in r.response)
    assert next(chunks).startswith("retry:")
    data = json.loads(next(chunks).split("data: ", 1)[1])
    nifty = data["quotes"]["NIFTY"]
    assert nifty["ltp"] == 25050.0 and nifty["change_pct"] == 0.2
    r.close()


def test_every_page_shows_the_feed_badge(client):
    for path in ("/login", "/chart"):
        html = client.get(path).get_data(as_text=True)
        assert html.count("data-feed-badge") == 1 and "feed-badge.js" in html, path
