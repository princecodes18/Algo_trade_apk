"""ICT engine: trading-intelligence rules (preferred) + the session lifetime rule."""

from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

import app.ict_engine as E

QUIET = (100.0, 100.5, 99.5, 100.0)


def frame(sessions: list[list[tuple]], start=datetime(2026, 11, 2, 9, 15)) -> pd.DataFrame:
    """5-minute bars from 09:15 on consecutive weekdays, one list of OHLC tuples per session."""
    rows, idx = [], []
    day = start
    for bars in sessions:
        for k, b in enumerate(bars):
            idx.append(day + timedelta(minutes=5 * k))
            rows.append(b)
        day += timedelta(days=1)
        while day.weekday() >= 5:
            day += timedelta(days=1)
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=pd.DatetimeIndex(idx))
    df["volume"] = 0.0
    return df


def flat(px: float, n: int) -> list[tuple]:
    return [(px, px + 0.5, px - 0.5, px)] * n


FVG_UP = [
    (100.0, 100.5, 99.5, 100.0),  # candle 1: high 100.5
    (100.0, 103.0, 99.8, 102.8),  # candle 2: up-close displacement
    (102.8, 103.5, 101.5, 103.0),  # candle 3: low 101.5 -> gap 100.5..101.5, CE 101.0
]


def boxes(out, layer):
    return [b for b in out["boxes"] if b["layer"] == layer]


# ------------------------------------------------------------------------ FVG rules (TI)
def test_fvg_needs_up_close_middle_candle_and_half_atr_gap():
    df = frame([[QUIET] * 16 + FVG_UP + flat(103.5, 10)])
    fv = boxes(E.build(df, "1h", "5m"), "fvg")
    assert [(b["top"], b["bottom"], b["side"]) for b in fv] == [(101.5, 100.5, "bull")]
    down_mid = FVG_UP.copy()
    down_mid[1] = (102.8, 103.0, 99.8, 100.9)  # same gap, but the middle candle closes down
    assert (
        boxes(E.build(frame([[QUIET] * 16 + down_mid + flat(103.5, 10)]), "1h", "5m"), "fvg") == []
    )
    tiny = [QUIET, (100.0, 100.9, 99.8, 100.8), (100.8, 101.2, 100.6, 101.0)]  # 0.1 gap < 0.5 ATR
    assert boxes(E.build(frame([[QUIET] * 16 + tiny + flat(101, 10)]), "1h", "5m"), "fvg") == []


def test_wick_through_ce_keeps_fvg_body_close_beyond_ce_ends_it_then_inversion():
    probe = (103.0, 103.2, 100.9, 102.5)  # wick below CE 101.0, body holds
    under_ce = (102.5, 102.6, 100.7, 100.8)  # body closes below CE (still above the bottom)
    through = (100.8, 100.9, 99.9, 100.2)  # close below the bottom -> inversion
    df = frame([[QUIET] * 16 + FVG_UP + [probe, under_ce, through] + flat(100.0, 6)])
    out = E.build(df, "1h", "5m")
    f = boxes(out, "fvg")[0]
    t = [E.epoch(x) for x in df.index]
    assert f["state"] == "violated" and f["t2"] == t[20]  # ended by the body close, not the wick
    inv = boxes(out, "ifvg")[0]
    assert inv["side"] == "bear" and inv["t1"] == t[21] and inv["label"] == "iFVG ▼"


# --------------------------------------------------------------------- lifetime rule
def test_zones_never_outlive_the_next_session():
    s0 = [QUIET] * 16 + FVG_UP + flat(103.5, 20)
    s1 = flat(103.5, 39)
    s2 = flat(103.5, 39)
    df = frame([s0, s1, s2])
    out = E.build(df, "1h", "5m")
    f = boxes(out, "fvg")[0]
    last_of_s1 = E.epoch(df.index[len(s0) + len(s1) - 1])
    assert f["t2"] == last_of_s1 and f["extend"] is False and f["state"] == "expired"
    for item in out["boxes"] + out["lines"]:
        if item["layer"] in ("fvg", "ifvg", "liquidity", "ob", "breaker", "bpr", "vi", "rejection"):
            start_day = datetime.fromtimestamp(item["t1"], UTC).date()
            end_day = datetime.fromtimestamp(item["t2"], UTC).date()
            days = sorted({d.date() for d in df.index})
            assert days.index(end_day) - days.index(start_day) <= 1, item


def test_zone_in_the_latest_session_extends_to_the_right_edge():
    df = frame([flat(100, 39), [QUIET] * 16 + FVG_UP + flat(103.5, 10)])
    f = boxes(E.build(df, "1h", "5m"), "fvg")[0]
    assert f["extend"] is True and f["state"] == "open"


# --------------------------------------------------------------- sweeps, MSS, OB (TI)
MSS_UP = [
    (100.0, 100.4, 99.0, 99.2),  # 16: fractal low 99.0
    (99.2, 99.9, 99.1, 99.8),  # 17
    (99.8, 101.0, 99.7, 100.8),  # 18
    (100.8, 101.5, 100.5, 101.2),  # 19: fractal high 101.5
    (101.2, 101.3, 100.2, 100.3),  # 20
    (100.3, 100.4, 99.3, 99.5),  # 21
    (
        99.5,
        99.6,
        98.7,
        99.3,
    ),  # 22: wick below 99.0, close back above -> SSL sweep; lowest down-close
    (99.3, 101.2, 99.2, 101.1),  # 23: displacement, FVG middle candle
    (101.1, 102.2, 100.6, 102.0),  # 24: FVG candle 3 + close above 101.5 -> MSS
]


def test_sweep_mss_order_block_and_displacement():
    df = frame([[QUIET] * 16 + MSS_UP + flat(102.2, 10)])
    out = E.build(df, "1h", "5m")
    t = [E.epoch(x) for x in df.index]
    swept = [x for x in out["lines"] if x["layer"] == "liquidity" and x["state"] == "swept"]
    assert any(x["price"] == 99.0 and x["t2"] == t[22] for x in swept)
    mss = [x for x in out["lines"] if x["layer"] == "mss"]
    assert [(x["price"], x["t2"], x["side"]) for x in mss] == [(101.5, t[24], "bull")]
    ob = boxes(out, "ob")
    assert [(b["top"], b["bottom"], b["ce"], b["t1"]) for b in ob] == [(99.6, 98.7, 99.4, t[22])]
    assert out["disp"].get(str(t[23])) == "bull"


def test_sweep_is_close_based():
    # opens above the swing high, wicks higher, closes back below it: TI sweep (SA's body
    # rule would reject it because the open is above the level)
    bars = (
        [QUIET] * 16
        + [
            (100, 101.0, 99.8, 100.6),
            (100.6, 101.5, 100.4, 101.0),
            (101.0, 101.2, 100.2, 100.4),
            (100.4, 100.8, 100.1, 100.5),
            (101.6, 101.9, 101.0, 101.3),
        ]
        + flat(101, 6)
    )
    out = E.build(frame([bars]), "1h", "5m")
    hit = [x for x in out["lines"] if x["layer"] == "liquidity" and x["price"] == 101.5]
    assert hit and hit[0]["state"] == "swept"


def test_equal_highs_become_one_eqh_pool():
    bars = (
        [QUIET] * 16
        + [
            (100, 101.0, 99.8, 100.8),
            (100.8, 102.0, 100.6, 101.5),
            (101.5, 101.6, 100.9, 101.0),
            (101.0, 101.5, 100.8, 101.4),
            (101.4, 102.02, 101.2, 101.6),
            (101.6, 101.7, 100.9, 101.0),
        ]
        + flat(100.5, 8)
    )
    out = E.build(frame([bars]), "1h", "5m")
    eq = [x for x in out["lines"] if x["kind"] == "EQH"]
    assert len(eq) == 1 and eq[0]["price"] == pytest.approx(102.02)


# -------------------------------------------------------------- sessions, killzones
def test_session_breaks_and_killzones():
    df = frame([flat(100, 75), flat(100, 75), flat(100, 75)])
    out = E.build(df, "1h", "5m")
    assert out["breaks"] == [E.epoch(df.index[75]), E.epoch(df.index[150])]
    morning = [b for b in out["bands"] if b["kind"] == "morning"]
    assert len(morning) == 3
    assert morning[0]["t1"] == E.epoch(datetime(2026, 11, 2, 9, 30))
    assert morning[0]["t2"] == E.epoch(datetime(2026, 11, 2, 10, 30))


def test_previous_day_levels_and_opening_range():
    df = frame([[(100, 105, 95, 100)] + flat(100, 20), flat(101, 20)])
    out = E.build(df, "1h", "5m")
    lv = {x["kind"]: x for x in out["lines"] if x["layer"] == "levels"}
    assert lv["PDH"]["price"] == 105 and lv["PDL"]["price"] == 95
    assert lv["PDH"]["t1"] == E.epoch(df.index[21])  # drawn from the next session's open
    assert lv["ORH"]["price"] == 101.5 and lv["ORL"]["price"] == 100.5


# ----------------------------------------------------------------------- lookahead
def test_no_lookahead_fvgs_known_by_a_bar_are_identical_on_a_prefix():
    df = frame([[QUIET] * 16 + MSS_UP + FVG_UP + flat(103.5, 12)])
    full = boxes(E.build(df, "1h", "5m"), "fvg")
    for k in range(24, len(df)):
        part = boxes(E.build(df.iloc[: k + 1], "1h", "5m"), "fvg")
        cut = E.epoch(df.index[k - 2])  # FVGs whose third candle closed by bar k
        a = {(b["t1"], b["top"], b["bottom"]) for b in full if b["t1"] <= cut}
        b_ = {(b["t1"], b["top"], b["bottom"]) for b in part if b["t1"] <= cut}
        assert a == b_, k
