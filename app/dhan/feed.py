"""Dhan live market feed (WebSocket v2): one connection for the whole app.

A background thread keeps ONE connection to ``wss://api-feed.dhan.co`` (Dhan allows 5 per
account), subscribes the indices in Ticker mode and keeps, per index, the last price, the
previous close and today's 1-minute candles built from the ticks. Pages read it through
``FeedHub.snapshot`` (the browser gets it as Server-Sent Events).

Display only: nothing here places orders, and the strategy rules still run on Dhan's
1-minute candles. Tick candles are bucketed by the minute the tick ARRIVED (IST), which
does not depend on how Dhan encodes the tick time; ``ltt_offset_s`` reports that encoding
(about 0 = true UTC epoch, about 19800 = IST wall clock written as UTC) for checking.

The access token is part of the connection URL: it is never logged or shown, and error
texts are scrubbed of it.
"""

from __future__ import annotations

import contextlib
import json
import struct
import threading
import time as _time
from collections.abc import Callable
from datetime import UTC, datetime, time

from app.dhan.auth import IST, TokenManager

FEED_URL = "wss://api-feed.dhan.co"
TICKER = 15  # subscription mode: last price + time

# symbol -> (security id, exchange segment). The chart's indices plus India VIX.
INDICES: dict[str, tuple[str, str]] = {
    "NIFTY": ("13", "IDX_I"),
    "BANKNIFTY": ("25", "IDX_I"),
    "FINNIFTY": ("27", "IDX_I"),
    "MIDCPNIFTY": ("442", "IDX_I"),
    "SENSEX": ("51", "IDX_I"),
    "INDIAVIX": ("21", "IDX_I"),
}

CONNECT_FROM, CONNECT_TO = time(9, 0), time(15, 35)  # IST; outside this the feed sleeps
SESSION_OPEN, SESSION_CLOSE = time(9, 15), time(15, 30)  # candles only inside the session
STALE_S = 30.0  # no packet for this long while connected: reconnect
RECV_TIMEOUT_S = 2.0
TOKEN_CHECK_S = 30.0  # re-read the token file this often (a new sign-in = reconnect)
MAX_BACKOFF_S = 60.0
KEEP_BARS = 400  # a full session is 375 minutes
CLOSED_TEXT = "Market closed: the feed connects 09:00–15:35 IST on trading days"

# Dhan's disconnect reasons (packet code 50)
DISCONNECT = {
    805: ("Too many feed connections open for this Dhan account (limit 5)", 120.0),
    806: ("Dhan Data API plan is not active: renew it in Dhan -> My Profile -> DhanHQ APIs", 600.0),
    807: ("Dhan access token expired: sign in again", 0.0),  # 0 = wait for a new token
    808: ("Invalid Dhan client ID", 600.0),
    809: ("Dhan feed authentication failed: sign in again", 0.0),
}


def ist_now() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


def _epoch(t: datetime) -> int:
    """Naive IST datetime -> 'IST wall clock as UTC' epoch seconds (the charts' time axis)."""
    return int(t.replace(tzinfo=UTC).timestamp())


# ============================================================================ packets
def parse_packet(data: bytes) -> dict | None:
    """Decode one binary feed packet (Dhan v2 layout, little-endian). None if unknown.

    Header: response code (u8), message length (u16), exchange segment (u8), security id (u32).
    """
    if not isinstance(data, bytes | bytearray) or len(data) < 8:
        return None
    code = data[0]
    if code in (2, 6) and len(data) >= 16:  # 2 = ticker, 6 = previous close
        _, _, seg, sid, value, extra = struct.unpack("<BHBIfI", data[:16])
        if code == 2:
            return {"kind": "ticker", "seg": seg, "sid": sid, "ltp": round(value, 2), "ltt": extra}
        return {"kind": "prev_close", "seg": seg, "sid": sid, "prev_close": round(value, 2)}
    if code == 4 and len(data) >= 50:  # quote: also carries the day's open/high/low
        u = struct.unpack("<BHBIfHIfIIIffff", data[:50])
        return {
            "kind": "ticker",
            "seg": u[2],
            "sid": u[3],
            "ltp": round(u[4], 2),
            "ltt": u[6],
            "day_open": round(u[11], 2),
            "day_high": round(u[13], 2),
            "day_low": round(u[14], 2),
        }
    if code == 50 and len(data) >= 10:
        return {"kind": "disconnect", "reason": struct.unpack("<H", data[8:10])[0]}
    return None


def subscribe_message(instruments: list[tuple[str, str]], mode: int = TICKER) -> list[str]:
    """JSON subscribe requests, at most 100 instruments each (Dhan's limit)."""
    out = []
    for i in range(0, len(instruments), 100):
        batch = instruments[i : i + 100]
        out.append(
            json.dumps(
                {
                    "RequestCode": mode,
                    "InstrumentCount": len(batch),
                    "InstrumentList": [
                        {"ExchangeSegment": seg, "SecurityId": sid} for sid, seg in batch
                    ],
                }
            )
        )
    return out


def _default_connect(url: str):
    from websockets.sync.client import connect

    return connect(url, open_timeout=15, close_timeout=3, max_size=2**20)


# ============================================================================== hub
class FeedHub:
    """Owns the one feed connection and the latest prices. Thread-safe."""

    def __init__(
        self,
        tokens: TokenManager,
        url: str = FEED_URL,
        enabled: bool = True,
        connect: Callable[[str], object] = _default_connect,
        clock: Callable[[], datetime] = ist_now,
        is_trading_day: Callable | None = None,
        symbols: dict[str, tuple[str, str]] | None = None,
    ) -> None:
        self.tokens = tokens
        self.url = url
        self.enabled = enabled
        self.connect = connect
        self.clock = clock
        self.is_trading_day = is_trading_day or (lambda d: d.weekday() < 5)
        self.symbols = dict(symbols or INDICES)
        self.by_sid = {(seg, sid): sym for sym, (sid, seg) in self.symbols.items()}
        self.cond = threading.Condition()
        self.seq = 0
        self.stop_evt = threading.Event()
        self.thread: threading.Thread | None = None
        self.state = "off" if not enabled else "idle"
        self.detail = "" if enabled else "Live feed is turned off (FEED_ENABLED=0)"
        self.since: datetime | None = None
        self.last_packet: float | None = None  # monotonic
        self.ltt_offset_s: int | None = None
        self.ticks = 0
        self.connects = 0
        self.quotes: dict[str, dict] = {}
        self.bars: dict[str, list[dict]] = {}  # sym -> today's minute candles, oldest first
        self._ws = None

    # ------------------------------------------------------------------ control
    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self) -> None:
        if not self.enabled or self.running:
            return
        self.stop_evt.clear()
        self.thread = threading.Thread(target=self._run, name="dhan-feed", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_evt.set()
        self._close()
        if self.thread:
            self.thread.join(timeout=10)

    # ------------------------------------------------------------------- reads
    def snapshot(self, symbols: list[str] | None = None) -> dict:
        with self.cond:
            wanted = [s for s in (symbols or list(self.symbols)) if s in self.symbols]
            quotes = {}
            for s in wanted:
                q = self.quotes.get(s)
                if not q:
                    continue
                bars = self.bars.get(s) or []
                quotes[s] = {**q, "bar": dict(bars[-1]) if bars else None}
            age = _time.monotonic() - self.last_packet if self.last_packet else None
            return {
                "state": self.state,
                "detail": self.detail,
                "since": self.since.strftime("%H:%M:%S") if self.since else None,
                "last_tick_age_s": round(age, 1) if age is not None else None,
                "ticks": self.ticks,
                "connects": self.connects,
                "ltt_offset_s": self.ltt_offset_s,
                "seq": self.seq,
                "quotes": quotes,
            }

    def minute_bars(self, symbol: str, day) -> list[dict]:
        """Today's tick-built 1-minute candles for ``symbol`` (copies)."""
        with self.cond:
            return [dict(b) for b in self.bars.get(symbol, []) if b["day"] == day.isoformat()]

    def wait(self, seq: int, timeout: float) -> int:
        """Block until something changes after ``seq`` (or the timeout). Returns the new seq."""
        with self.cond:
            if self.seq == seq:
                self.cond.wait(timeout)
            return self.seq

    # ------------------------------------------------------------------ writes
    def _set_state(self, state: str, detail: str = "") -> None:
        with self.cond:
            if (state, detail) != (self.state, self.detail):
                self.state, self.detail = state, detail
                self.since = self.clock() if state == "live" else self.since
                self.seq += 1
                self.cond.notify_all()

    def handle(self, pkt: dict, now: datetime | None = None) -> None:
        """Apply one parsed packet. ``now`` is the IST arrival time (tests pass it)."""
        now = now or self.clock()
        with self.cond:
            self.last_packet = _time.monotonic()
            sym = self.by_sid.get((self._seg_name(pkt.get("seg")), str(pkt.get("sid"))))
            if pkt["kind"] == "prev_close" and sym:
                q = self.quotes.setdefault(sym, {"symbol": sym})
                q["prev_close"] = pkt["prev_close"]
                self._change(q)
            elif pkt["kind"] == "ticker" and sym and pkt.get("ltp"):
                self.ticks += 1
                px = float(pkt["ltp"])
                q = self.quotes.setdefault(sym, {"symbol": sym})
                q.update(ltp=px, at=now.strftime("%H:%M:%S"))
                for k in ("day_open", "day_high", "day_low"):
                    if pkt.get(k):
                        q[k] = pkt[k]
                self._change(q)
                if pkt.get("ltt"):
                    true_utc = int(datetime.now(UTC).timestamp())
                    self.ltt_offset_s = int(pkt["ltt"]) - true_utc
                self._add_tick(sym, px, now)
            else:
                return
            self.seq += 1
            self.cond.notify_all()

    @staticmethod
    def _seg_name(seg) -> str:
        return {0: "IDX_I", 1: "NSE_EQ", 2: "NSE_FNO", 4: "BSE_EQ", 8: "BSE_FNO"}.get(seg, str(seg))

    @staticmethod
    def _change(q: dict) -> None:
        if q.get("ltp") and q.get("prev_close"):
            q["change"] = round(q["ltp"] - q["prev_close"], 2)
            q["change_pct"] = round(100 * (q["ltp"] / q["prev_close"] - 1), 2)

    def _add_tick(self, sym: str, px: float, now: datetime) -> None:
        if not (SESSION_OPEN <= now.time() < SESSION_CLOSE):
            return
        minute = now.replace(second=0, microsecond=0)
        t = _epoch(minute)
        bars = self.bars.setdefault(sym, [])
        if bars and bars[-1]["day"] != minute.date().isoformat():
            bars.clear()  # a new day
        if bars and bars[-1]["time"] == t:
            b = bars[-1]
            b["high"], b["low"], b["close"] = max(b["high"], px), min(b["low"], px), px
        elif not bars or bars[-1]["time"] < t:
            bars.append(
                {
                    "time": t,
                    "open": px,
                    "high": px,
                    "low": px,
                    "close": px,
                    "day": minute.date().isoformat(),
                }
            )
            del bars[:-KEEP_BARS]

    # -------------------------------------------------------------------- loop
    def _window_open(self, now: datetime) -> bool:
        return self.is_trading_day(now.date()) and CONNECT_FROM <= now.time() <= CONNECT_TO

    def _run(self) -> None:
        backoff = 2.0
        while not self.stop_evt.is_set():
            now = self.clock()
            if not self._window_open(now):
                self._set_state("closed", CLOSED_TEXT)
                self.stop_evt.wait(30)
                continue
            session = self.tokens.load()
            if session is None:
                self._set_state("signed_out", "Sign in to Dhan to start the live feed")
                self.stop_evt.wait(15)
                continue
            wait = self._session(session.client_id, session.access_token)
            if wait is None:  # clean stop
                return
            if wait == 0.0:  # token rejected: wait for a new sign-in
                bad = session.access_token
                while not self.stop_evt.is_set():
                    s = self.tokens.load()
                    if s is not None and s.access_token != bad:
                        break
                    self.stop_evt.wait(15)
                backoff = 2.0
                continue
            if wait < 0:  # dropped after a healthy run: retry soon
                backoff = 2.0
                wait = backoff
            else:
                wait = max(wait, backoff)
                backoff = min(backoff * 2, MAX_BACKOFF_S)
            self.stop_evt.wait(wait)

    def _session(self, client_id: str, token: str) -> float | None:
        """One connection. Returns seconds to wait before the next try (<0: it ran fine,
        0: wait for a new token) or None when stopping."""
        self._set_state("connecting", "Connecting to Dhan's live feed…")
        url = f"{self.url}?version=2&token={token}&clientId={client_id}&authType=2"
        try:
            ws = self.connect(url)
        except Exception as exc:  # noqa: BLE001 - shown to the user, scrubbed of the token
            self._set_state("reconnecting", f"Could not connect: {self._scrub(exc, token)}")
            return 5.0
        self._ws = ws
        healthy = False
        try:
            for msg in subscribe_message([v for v in self.symbols.values()]):
                ws.send(msg)
            with self.cond:
                self.connects += 1
                self.last_packet = _time.monotonic()
            next_token_check = _time.monotonic() + TOKEN_CHECK_S
            while not self.stop_evt.is_set():
                try:
                    data = ws.recv(timeout=RECV_TIMEOUT_S)
                except TimeoutError:
                    data = None
                mono = _time.monotonic()
                if data is not None:
                    pkt = parse_packet(data) if isinstance(data, bytes | bytearray) else None
                    if pkt and pkt["kind"] == "disconnect":
                        text, wait = DISCONNECT.get(
                            pkt["reason"], (f"Dhan closed the feed (code {pkt['reason']})", 10.0)
                        )
                        self._set_state("error" if wait else "signed_out", text)
                        return wait
                    if pkt:
                        self.handle(pkt)
                        if not healthy:
                            healthy = True
                            self._set_state("live", "Ticks from Dhan's live feed")
                if mono - (self.last_packet or mono) > STALE_S:
                    self._set_state("reconnecting", f"No data from Dhan for {STALE_S:.0f} s")
                    return 2.0
                if not self._window_open(self.clock()):
                    self._set_state("closed", CLOSED_TEXT)
                    return 1.0
                if mono >= next_token_check:
                    next_token_check = mono + TOKEN_CHECK_S
                    s = self.tokens.load()
                    if s is None or s.access_token != token:  # signed out or signed in again
                        self._set_state("reconnecting", "Dhan sign-in changed: reconnecting")
                        return 1.0
            return None
        except Exception as exc:  # noqa: BLE001 - connection dropped
            if self.stop_evt.is_set():
                return None
            self._set_state("reconnecting", f"Feed dropped: {self._scrub(exc, token)}")
            return -1.0 if healthy else 5.0
        finally:
            self._close()

    def _close(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            with contextlib.suppress(Exception):  # already gone
                ws.close()

    @staticmethod
    def _scrub(exc: Exception, token: str) -> str:
        text = str(exc) or exc.__class__.__name__
        if token:
            text = text.replace(token, "***")
        return text[:200]


def merge_minutes(rest: list, live: list[dict], bar_cls, now: datetime) -> list:
    """Add the feed's tick candles to Dhan's REST candles for today.

    REST candles are kept as they are (the official record). Feed candles are appended
    only for minutes after the last REST candle; the current minute always comes from the
    feed when it has it, since the REST copy of a forming minute is older.
    """
    if not live:
        return rest
    current = now.replace(second=0, microsecond=0)
    out = list(rest)
    last = out[-1].t if out else None
    for b in live:
        t = datetime.fromtimestamp(b["time"], UTC).replace(tzinfo=None)
        bar = bar_cls(t, b["open"], b["high"], b["low"], b["close"])
        if last is None or t > last:
            out.append(bar)
            last = t
        elif t == last and t == current:  # keep Dhan's open, take the feed's latest
            r = out[-1]
            out[-1] = bar_cls(t, r.o, max(r.h, bar.h), min(r.l, bar.l), bar.c)
    return out


__all__ = [
    "FEED_URL",
    "INDICES",
    "FeedHub",
    "merge_minutes",
    "parse_packet",
    "subscribe_message",
]
