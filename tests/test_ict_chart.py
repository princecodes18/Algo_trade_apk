from datetime import datetime

import numpy as np
import pytest

import app.ict_chart as ic
from app.dhan.auth import IST
from app.ict_chart import ChartData, bars_to_frame, build_overlays, chart_payload
from app.ict_skill import ict
from app.strategy.bars import Bar
from tests.strategy_fixtures import history_minutes, setup_day_minutes

# --------------------------------------------------------------------------- helpers


def _seg(out, a, b, k):
    out.extend(np.linspace(a, b, k + 1)[1:].tolist())


def mmbm_scenario():
    """Same path as the skill's state-machine test: 15m ERL tap -> 1m iFVG -> failed-high target."""
    c = []
    _seg(c, 100, 98, 15)
    _seg(c, 98, 95, 7)
    _seg(c, 95, 97, 8)
    _seg(c, 97, 100.5, 15)
    _seg(c, 100.5, 103, 15)
    _seg(c, 103, 100.5, 5)
    _seg(c, 100.5, 110, 7)
    _seg(c, 110, 108, 3)
    _seg(c, 108, 105, 15)
    px = 105.0
    for step in [-0.2] + [-1.2] * 3 + [-0.2] * 11 + [-0.1] * 4 + [-0.8] * 3 + [-0.02] * 8:
        px += step
        c.append(round(px, 4))
    _seg(c, px, 94.5, 4)
    _seg(c, 94.5, 96.0, 4)
    _seg(c, 96.0, 97.0, 2)
    _seg(c, 97.0, 97.5, 5)
    _seg(c, 97.5, 111, 15)
    rows, prev = [], 100.0
    t0 = datetime(2026, 1, 5, 9, 15)
    for k, close in enumerate(c):
        t = t0.replace(minute=15) + (datetime(2026, 1, 5, 9, 16) - t0) * k
        rows.append(Bar(t, prev, max(prev, close) + 0.2, min(prev, close) - 0.2, close))
        prev = close
    return rows


def _all_times(ov):
    ts = [m["time"] for m in ov["markers"]]
    ts += [b["t1"] for b in ov["boxes"]] + [b["t2"] for b in ov["boxes"]]
    ts += [x["t1"] for x in ov["lines"]] + [x["t2"] for x in ov["lines"]]
    ts += [p["t"] for p in ov["points"]]
    return ts


# --------------------------------------------------------------------------- overlays


def test_payload_marks_every_layer_on_synthetic_data():
    bars = history_minutes() + setup_day_minutes()
    res = chart_payload(bars, "5m")
    assert res["htf"] == "1h" and res["candles"]
    ov = res["overlays"]
    for layer in ("liquidity", "fvg", "htf"):
        assert ov["counts"].get(layer, 0) > 0, layer
    times = [m["time"] for m in ov["markers"]]
    assert times == sorted(times)
    candle_times = {c["time"] for c in res["candles"]}
    assert set(_all_times(ov)) <= candle_times  # every mark anchors to a real candle
    for b in ov["boxes"]:
        assert b["top"] >= b["bottom"] and b["layer"] in ic.LAYERS


def test_market_maker_buy_model_drawn_from_skill_state_machine():
    df = bars_to_frame(mmbm_scenario())
    ov = build_overlays(df, "15min")
    mmbm = [m for m in ov["models"] if m["model"] == "MMBM" and m["entry_time"] is not None]
    assert len(mmbm) == 1
    m = mmbm[0]
    assert m["entry_model"] == "iFVG" and m["status"] == "closed"
    assert m["poi_kind"] == "HTF swing (ERL)" and m["poi_level"] == pytest.approx(94.8)
    assert m["target"] == pytest.approx(110.2) and m["stop"] == pytest.approx(94.3)
    assert m["r"] == pytest.approx((110.2 - 97.0) / (97.0 - 94.3), abs=1e-3)
    assert ov["counts"]["mmm"] >= 1


def test_market_maker_sell_model_is_the_mirror():
    df = ict.mirror(bars_to_frame(mmbm_scenario()))
    ov = build_overlays(df, "15min")
    mmsm = [m for m in ov["models"] if m["model"] == "MMSM" and m["entry_time"] is not None]
    assert len(mmsm) == 1 and mmsm[0]["side"] == "bear"
    assert mmsm[0]["entry"] == pytest.approx(-97.0) and mmsm[0]["target"] == pytest.approx(-110.2)


def test_mss_fvg_and_ifvg_layers_appear():
    ov = build_overlays(bars_to_frame(mmbm_scenario()), "15min")
    assert ov["counts"]["fvg"] > 0 and ov["counts"]["ifvg"] > 0
    ifvg = [b for b in ov["boxes"] if b["layer"] == "ifvg"]
    assert any(b["label"] == "iFVG ▲" for b in ifvg)  # bearish FVGs closed through -> support


def test_forming_candle_is_drawn_but_not_used_for_marks():
    bars = history_minutes() + setup_day_minutes()[:48]  # ends 10:02: the 10:00 5m bar is forming
    res = chart_payload(bars, "5m", {"live": True, "market_open": True, "source": "test"})
    assert res["forming"] is True
    last_t = res["candles"][-1]["time"]
    assert last_t not in set(_all_times(res["overlays"]))


# --------------------------------------------------------------------------- live data


class FakeClient:
    def __init__(self, today_payload=None, ltp=None):
        self.today_payload = today_payload or {}
        self.price = ltp

    def intraday(self, sid, seg, inst, frm, to):
        return self.today_payload if frm.startswith("2026-11-25") else {}

    def ltp(self, instruments):
        if self.price is None:
            return {"data": {"IDX_I": {}}}
        return {"data": {"IDX_I": {"13": {"last_price": self.price}}}}


@pytest.fixture
def fixed_now(monkeypatch):
    now = datetime(2026, 11, 25, 10, 30, 20)
    monkeypatch.setattr(ic, "ist_now", lambda: now)
    return now


def test_live_uses_intraday_candles_for_today(tmp_path, fixed_now):
    ts = [int(datetime(2026, 11, 25, 9, 15 + k, tzinfo=IST).timestamp()) for k in range(3)]
    payload = {
        "timestamp": ts,
        "open": [1, 2, 3],
        "high": [2, 3, 4],
        "low": [0.5, 1.5, 2.5],
        "close": [2, 3, 4],
    }
    bars, meta = ChartData(tmp_path).minutes(FakeClient(payload), "NIFTY", 2, None)
    assert meta["live"] and meta["source"] == "intraday API" and meta["today_bars"] == 3
    assert [b.c for b in bars] == [2, 3, 4]


def test_live_falls_back_to_ltp_bars(tmp_path, fixed_now):
    data = ChartData(tmp_path)
    bars, meta = data.minutes(FakeClient(ltp=26100.5), "NIFTY", 2, None)
    assert meta["source"].startswith("LTP") and len(bars) == 1
    assert bars[0].t == datetime(2026, 11, 25, 10, 30) and bars[0].c == 26100.5


# --------------------------------------------------------------------------- routes


def test_chart_page_renders(client):
    html = client.get("/chart").get_data(as_text=True)
    assert "ict-chart" in html and "lightweight-charts.standalone.production.js" in html
    assert 'id="tv-app"' in html and "Market maker models" in html
    for tool in ("cursor", "trend", "hline", "rect", "measure"):
        assert f'data-tool="{tool}"' in html
    for tf in ("1m", "3m", "5m", "15m", "1h", "4h"):
        assert f'data-tf="{tf}"' in html


def test_chart_api_requires_dhan_login(client):
    assert client.get("/api/ict/chart").status_code == 401


def test_chart_api_returns_payload_and_validates(client, logged_in, app, monkeypatch):
    svc = app.extensions["ict_chart"]
    monkeypatch.setattr(svc, "build", lambda *a, **k: {"candles": [], "overlays": {}})
    assert client.get("/api/ict/chart?symbol=NIFTY&tf=5m").get_json() == {
        "candles": [],
        "overlays": {},
    }
    assert client.get("/api/ict/chart?end=2026-13-40").status_code == 400


def test_day_and_week_timeframes_group_whole_sessions():
    bars = history_minutes() + setup_day_minutes()
    sessions = sorted({b.t.date() for b in bars})
    day = chart_payload(bars, "1D")
    assert day["htf"] == "1W" and len(day["candles"]) == len(sessions)
    assert all(c["time"] % 86400 == 9 * 3600 + 15 * 60 for c in day["candles"])  # 09:15 open
    first = [b for b in bars if b.t.date() == sessions[0]]
    c0 = day["candles"][0]
    assert (c0["open"], c0["close"]) == (first[0].o, first[-1].c)
    assert c0["high"] == max(b.h for b in first) and c0["low"] == min(b.l for b in first)
    week = chart_payload(bars, "1W")
    mondays = {d.toordinal() - d.weekday() for d in sessions}
    assert len(week["candles"]) == len(mondays)
    assert all((c["time"] // 86400 + 3) % 7 == 0 for c in week["candles"])  # Mondays
    assert week["as_of"] == bars[-1].t.strftime("%d %b %Y, %H:%M")
    for res in (day, week):  # one candle = one session: no per-candle breaks, PDH / PDL, gaps
        ov, last = res["overlays"], res["candles"][-1]["time"]
        assert ov["breaks"] == []
        assert all(
            x["t2"] >= last for x in ov["lines"] + ov["boxes"] if x["layer"] in ic.SESSION_LAYERS
        )
    assert not any(m["text"].startswith("PD") for m in week["overlays"]["markers"])


def test_three_minute_chart_is_an_intraday_timeframe():
    res = chart_payload(history_minutes() + setup_day_minutes(), "3m")
    assert res["htf"] == "1h"
    times = [c["time"] % 86400 for c in res["candles"]]
    assert times[0] == 9 * 3600 + 15 * 60 and all((t - times[0]) % 180 == 0 for t in times)
    assert res["overlays"]["bands"]  # killzones are drawn on intraday charts only
