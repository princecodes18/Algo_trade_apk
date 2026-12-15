"""ict_transfer_nse_index Version A on synthetic bars: spec tests NT-*, inherited U-* and N-R*."""

import json
from dataclasses import replace
from datetime import date, datetime, time, timedelta

import pandas as pd
import pytest

from app.ict_skill import ict
from app.strategy.ict_transfer.collect import merge_rows, save_contracts
from app.strategy.ict_transfer.config import Params
from app.strategy.ict_transfer.levels import basis, build_levels, gift_log, sigma
from app.strategy.ict_transfer.run import DayInput, replay, replay_day
from app.strategy.ict_transfer.setup import (
    _run_origin,
    big_enough,
    entry_price,
    equilibrium,
    find_setup,
    is_mss,
    is_sweep,
    session_bars,
)
from app.strategy.ict_transfer.trade import (
    Order,
    affordable,
    order_gate,
    passes,
    pick_target,
    rr_after_costs,
    simulate,
    stop_price,
)

P = Params(equity=2_000_000)
D = date(2026, 11, 10)  # Tuesday, CAS1 regime
PREV = date(2026, 11, 9)
EXPIRY = date(2026, 11, 24)
TICK = 0.1


def at(hhmm: str, d: date = D) -> datetime:
    return datetime.combine(d, time.fromisoformat(hhmm))


def minutes(five: list[tuple], start: str = "09:15", d: date = D) -> pd.DataFrame:
    """One-minute bars that rebuild the given 5-minute (o, h, l, c) bars."""
    rows, index, t = [], [], at(start, d)
    for o, h, low, c in five:
        parts = [(o, o, o, o), (o, h, o, h), (h, h, low, low), (low, c, low, c), (c, c, c, c)]
        for part in parts:
            index.append(t)
            rows.append(part)
            t += timedelta(minutes=1)
    return pd.DataFrame(
        rows, index=pd.DatetimeIndex(index), columns=["open", "high", "low", "close"]
    )


OPENING = [
    (25100, 25120, 25090, 25110),
    (25110, 25125, 25100, 25120),
    (25120, 25130, 25105, 25115),  # opening range 25090-25130
]
SETUP = [
    (25115, 25120, 25095, 25118),  # 09:30 swing low 25095
    (25118, 25128, 25110, 25125),
    (25125, 25200, 25122, 25190),  # 09:40 sweeps ORH and PDH
    (25190, 25195, 25170, 25172),
    (25172, 25188, 25090, 25092),  # 09:50 closes under the swing: MSS
    (25092, 25150, 25060, 25065),  # 09:55 completes the gap 25150-25170
]
AFTER = [(25065, 25155, 25060, 25100), (25100, 25100, 24840, 24845)]  # fill, then TP2


def day(five: list[tuple] | None = None, **kw) -> DayInput:
    fut = minutes(five or OPENING + SETUP + AFTER)
    prev_fut = minutes([(25060,) * 4], "15:10", PREV)  # includes the 15:14 bar
    base = DayInput(
        d=D,
        fut=fut,
        spot=fut - 50,
        fut_prev=prev_fut,
        spot_prev=prev_fut - 50,
        pdh=25100.0,  # 25150 on the future
        pdl=24800.0,  # 24850
        vix_prev=13.0,
        lot=65,
        tick=TICK,
        expiry=EXPIRY,
    )
    return replace(base, **kw)


# ------------------------------------------------------------------ spec tests
def test_nt01_gap_above_pdh_is_not_a_sweep():
    gap = [(25200, 25210, 25180, 25185)] * 3 + [(25185, 25190, 25100, 25110)] * 3
    rec = replay_day(day(gap), P)
    assert rec["crossed_before_0930"] == ["PDH"] and "PDH" not in rec["levels"]
    assert "swept" not in rec["sides"]["short"]
    assert rec["spot_future_disagree"] == []


def test_nt02_pdh_sweep_mss_fvg_arms():
    short = replay_day(day(), P)["sides"]["short"]
    assert set(short["swept"]) == {"ORH", "PDH"} and short["sweep_time"].endswith("09:40:00")
    assert short["mss_time"].endswith("09:50:00") and short["signal_time"].endswith("10:00:00")
    assert short["gap"] == [25150, 25170]
    assert short["eq"] == 25145
    assert short["order"] == {
        "entry": 25150.1,
        "stop": 25188.1,
        "tp1": None,
        "tp2": 24850.0,  # ORL already traded through, so PDL
        "cost_pts": 15.78,
    }
    result = short["result"]
    assert result["status"] == "TARGET" and result["fill_time"].startswith("2026-11-10T10:0")
    assert result["r"] == pytest.approx(5.29, abs=0.01)


def test_nt03_same_setup_at_1140_rejected():
    quiet = [(25115, 25120, 25110, 25115)] * 24  # 09:30 to 11:30
    rec = replay_day(day(OPENING + quiet + SETUP + AFTER), P)
    assert rec["sides"]["short"]["rejects"] == ["WINDOW"] and rec["status"] == "NO_SETUP"


def test_nt04_no_fvg_across_sessions():
    last = minutes([(100, 101, 100, 101)], "15:25", PREV)
    first = minutes([(110, 112, 110, 111), (111, 113, 111, 112)])
    both = pd.concat([last, first])
    assert ict.find_fvgs(ict.resample_htf(both, "5min")).shape[0] == 1  # a naive series sees one
    assert ict.find_fvgs(session_bars(both, D, 5)).empty


def test_nt05_expiring_contract_after_1430_rejected():
    assert order_gate(at("14:45"), expiry=D, mpc_day=False, p=P) == "EXPIRY_CUTOFF"


def test_nt07_cas_regime():
    # held into the close: no cash-derived trigger is left by then, and N-R21 flattens at 15:15
    order = Order(at("11:20"), 100.0, 110.0, None, 50.0, 101.0, 0.0, 0.0)
    flat = [(99.0, 100.2, 98.0, 99.0)] + [(99.0, 99.5, 98.5, 99.0)] * 47
    res = simulate(order, minutes(flat, "11:20"), TICK, EXPIRY, False, P)
    assert res.status == "TIME" and res.end_time == at("15:15")


def test_nt08_missing_vix_blocks_new_trades():
    rec = replay_day(day(vix_prev=None), P)
    assert rec["status"] == "NO_VIX" and not rec["sides"]


def test_nt09_stop_too_wide_for_budget_skips():
    p = Params(equity=2 * 77 * 65 / 0.005)  # 77 points a lot
    assert not affordable(25000, 25120, 0.0, 65, p)
    assert affordable(25000, 25077, 0.0, 65, p)


def test_nt10_cost_floor_rejects():
    assert not passes(25000, 25005, 24960, 16.0, P)
    assert passes(25000, 25005, 24950, 16.0, replace(P, min_rr=1.0))


def test_nt11_one_lot_budget_skips():
    p = Params(equity=50 * 65 / 0.005)  # one lot with a 50 point stop
    assert affordable(25000, 25050, 0.0, 65, replace(p, lots=1))
    assert not affordable(25000, 25050, 0.0, 65, p)


def test_nt12_tight_stop_moved_to_minimum():
    sig = 31 / (0.15 * 25000)
    assert stop_price(25000, 25011.9, sig, TICK, P) == 25031.0


# ------------------------------------------------------------------ N-R rules
def test_nr03_levels():
    d = day()
    bsl, ssl, crossed = build_levels(d.pdh, d.pdl, 50.04, d.spot, d.fut, TICK)
    assert bsl == {"ORH": 25130, "PDH": 25150.1}  # off-grid levels move away from price
    assert ssl == {"ORL": 25090, "PDL": 24850.0}
    assert not crossed


def test_nr03b_crossed_level_and_second_sweep():
    five = list(OPENING + SETUP + AFTER)
    five[5] = (25125, 25140, 25122, 25135)  # ORH only
    five[6] = (25175, 25200, 25170, 25172)  # then PDH: same setup, new extreme
    short = replay_day(day(five), P)["sides"]["short"]
    assert short["swept"] == ("ORH", "PDH") and short["sweep_time"].endswith("09:40:00")
    assert short["extreme"] == 25200


def test_nr03c_basis():
    fut = minutes([(25060,) * 4], "15:10", PREV)
    spot = fut - 50
    spot.loc[at("15:29", PREV)] = 24000.0
    fut.loc[at("15:29", PREV)] = 25060.0
    assert basis(fut, spot, time(15, 29)) == 1060
    assert basis(fut, spot, time(15, 14)) == 50
    assert basis(fut.iloc[:0], spot, time(15, 29)) is None
    # the previous session ran the 15:15 auction, so the replay uses 15:14
    assert replay_day(day(fut_prev=fut, spot_prev=spot), P)["basis"] == 50


def test_nr03d_gift_log_never_blocks():
    assert gift_log(None, 25000, 25100, 24800) is None
    assert gift_log(150, 25000, 25100, 24800) == {"move": 150, "would_cross": ["PDH"]}
    assert replay_day(day(gift_move=500.0), P)["status"] == "TRADE"


def test_nr09_min_size_and_first_passing_gap():
    assert big_enough(1.0, 25000, TICK, P) and not big_enough(0.9, 25000, TICK, P)
    assert big_enough(1.0, -25000, TICK, P)  # mirrored longs
    bars = minutes(OPENING + SETUP)
    strict = replace(P, fvg_min_pct=0.01)  # 250 points: no gap qualifies
    five = session_bars(bars, D, 5)
    cand, log = find_setup(five, session_bars(bars, D, 15), {"PDH": 25150}, TICK, strict)
    assert cand is None and log == []  # still waiting for the grace bars
    flat = minutes(OPENING + SETUP + [(25065, 25070, 25060, 25065)] * 3)
    five = session_bars(flat, D, 5)
    assert find_setup(five, five.iloc[:0], {"PDH": 25150}, TICK, strict)[1] == ["NO_FVG"]


def test_nr11c_run_origin_fallback():
    lows = [50, 49, 48, 45, 46, 47, 48, 48, 49] + [60] * 6
    bars = minutes([(low + 1, low + 2, low, low + 1) for low in lows])
    five, fifteen = session_bars(bars, D, 5), session_bars(bars, D, 15)
    assert _run_origin(five, fifteen, at("10:15"), at("10:30")) == 3  # the 09:30 15m swing
    assert _run_origin(five, fifteen, at("10:15"), at("09:55")) == 0  # not confirmed yet
    assert _run_origin(five, fifteen.iloc[:2], at("10:15"), at("10:30")) == 0


def test_nr13b_wide_stop_skips():
    sig = sigma(13.0)
    assert stop_price(25000, 25300, sig, TICK, P) is None
    assert replay_day(day(vix_prev=20.0), P)["sides"]["short"]["order"]["stop"] > 25188.1


def test_nr14c_nearer_then_farther_target():
    bars = minutes([(100, 101, 99, 100)] * 3)
    pick = lambda levels: pick_target(100.0, 101.0, 0.5, levels, bars, bars.iloc[:0], P)  # noqa: E731
    assert pick({"ORL": 95.0, "PDL": 80.0}) == 95.0
    assert pick({"ORL": 98.0, "PDL": 80.0}) == 80.0  # nearer fails the 2:1
    assert pick({"ORL": 99.5, "PDL": 80.0}) == 80.0  # ORL was traded through
    assert pick({"ORL": 98.0}) is None
    lows = [95, 96, 97, 92, 93, 94, 95, 96, 97]  # the 09:30 15m bar is a swing low at 92
    fifteen = session_bars(minutes([(x + 1, x + 2, x, x + 1) for x in lows]), D, 15)
    assert pick_target(100.0, 101.0, 0.5, {}, bars, fifteen, P) == 92.0  # R14 fallback
    assert pick_target(100.0, 101.0, 0.5, {}, bars, fifteen.iloc[:2], P) is None  # unconfirmed


def _order(**kw) -> Order:
    base = dict(
        time=at("10:00"), entry=97.25, stop=101.25, tp1=94.0, tp2=90.0, gap_top=100.0,
        cost=0.0, charges=0.0,
    )  # fmt: skip
    return Order(**{**base, **kw})


def _sim(five, order=None, **kw):
    args = {"expiry": EXPIRY, "mpc_day": False, "p": P, **kw}
    return simulate(order or _order(), minutes(five, "10:00"), 0.25, **args)


def test_nr17_breakeven_after_tp1():
    res = _sim([(96, 97.5, 95, 96), (96, 96, 93, 94), (94, 97.5, 94, 97)])
    assert res.status == "BREAKEVEN"
    assert [(n, price) for _, n, price in res.exits] == [(1, 94.0), (1, 97.5)]
    assert res.r == pytest.approx((3.25 - 0.25) / 8)
    held = _sim([(96, 97.5, 95, 96), (96, 99, 95, 98), (98, 99, 89, 90)], _order(tp1=None))
    assert held.status == "TARGET" and [n for _, n, _ in held.exits] == [2]


def test_nr19_mpc_block():
    assert order_gate(at("09:45"), EXPIRY, True, P) == "MPC_BLOCK"
    assert order_gate(at("10:30"), EXPIRY, True, P) is None
    res = _sim([(96, 96.5, 95, 96)] * 2, _order(time=at("09:40")), mpc_day=True)
    assert res.status.startswith("CANCELLED")
    assert replay_day(day(mpc_day=True), P)["sides"]["short"]["rejects"] == ["MPC_BLOCK"]


def test_nr21_flatten_1515():
    res = _sim([(96, 97.5, 95, 96)] + [(96, 97, 95, 96)] * 70)
    assert res.status == "TIME" and res.end_time == at("15:15")


def test_r18_one_trade_per_day():
    rec = replay_day(day(), P)
    assert sum(s.get("result", {}).get("fill_time") is not None for s in rec["sides"].values()) == 1


def test_data_gap_rejects_the_signal():
    d = day()
    holed = d.fut.drop(d.fut.index[(d.fut.index >= at("09:19")) & (d.fut.index < at("09:24"))])
    assert replay_day(replace(d, fut=holed), P)["sides"]["short"]["rejects"] == ["DATA_GAP"]


# ------------------------------------------------------------------ inherited unit tests
def _bars(*ohlc):
    index = pd.date_range("2026-11-10 09:15", periods=len(ohlc), freq="5min")
    return pd.DataFrame(list(ohlc), index=index, columns=["open", "high", "low", "close"])


def test_u_sw_01_02_03_swings():
    up = _bars((10, 11, 9, 10), (10, 13, 10, 12), (12, 12, 11, 11))
    high = ict.find_fractal_highs(up)
    assert high["price"].tolist() == [13] and high["known_at"].tolist() == [2]
    equal = _bars((10, 11, 9, 10), (10, 13, 10, 12), (12, 13, 11, 11))
    assert ict.find_fractal_highs(equal).empty
    assert ict.find_fractal_lows(ict.mirror(up))["price"].tolist() == [-13]


def test_u_fvg_01_02_03():
    bear = ict.find_fvgs(_bars((101, 102, 100, 101), (101, 101, 96, 97), (97, 97, 95, 96)))
    assert bear[["side", "bottom", "top"]].values.tolist() == [["bear", 97, 100]]
    assert ict.find_fvgs(_bars((101, 102, 100, 101), (101, 101, 96, 97), (97, 100, 95, 96))).empty
    bull = ict.find_fvgs(_bars((49, 50, 48, 49), (49, 54, 49, 54), (54, 56, 53, 55)))
    assert bull[["side", "bottom", "top"]].values.tolist() == [["bull", 50, 53]]


def test_u_swp_01_02_sweep():
    assert is_sweep(100.25, 100, 0.25, P) and not is_sweep(100.0, 100, 0.25, P)


def test_u_mss_01_close_or_wick():
    assert not is_mss(94, 95.5, 95, P)
    assert is_mss(94, 95.5, 95, replace(P, mss_confirm="wick"))


def test_u_mss_02_timeout():
    quiet = [(25190, 25195, 25100, 25190)] * 12
    late = OPENING + SETUP[:3] + quiet + [(25190, 25190, 25000, 25010)]
    five = session_bars(minutes(late), D, 5)
    cand, log = find_setup(five, five.iloc[:0], {"PDH": 25150}, TICK, P)
    assert cand is None and log == ["MSS_TIMEOUT"]


def test_r07_sweep_with_no_swing_to_break():
    spike = [(25115, 25200, 25110, 25190)]  # 09:30 sweep; lows only rose before it
    five = session_bars(minutes(OPENING + spike + [(25190, 25195, 25100, 25190)] * 13), D, 5)
    assert find_setup(five, five.iloc[:0], {"ORH": 25130}, TICK, P) == (None, ["NO_SWING"])


def test_u_eq_01_u_ent_01_u_stp_01_u_rr_01():
    assert equilibrium(100, 120) == 110
    assert entry_price(97, 0.25, P) == 97.25
    assert stop_price(97.25, 100.5, 0.05, 0.25, P) == 100.75  # candle 2 only (N-R13a)
    assert rr_after_costs(97.25, 101.25, 90, 0.0) == pytest.approx(1.8125)


def test_u_inv_01_body_close_cancels():
    res = _sim([(96, 96.5, 95.5, 96), (96, 96.5, 95.5, 96)], _order(gap_top=95.75))
    assert res.status == "CANCELLED:BODY_CLOSE"


def test_u_inv_02_wick_through_gap_does_not_cancel():
    res = _sim([(96, 100.5, 95, 99.5)], _order(entry=102.0, stop=103.0, gap_top=100.0))
    assert res.status == "CANCELLED:NO_FILL"


def test_u_miss_01_target_before_fill():
    assert _sim([(96, 96.5, 93.5, 95)]).status == "MISSED"


def test_u_fill_01_touch_is_not_a_fill():
    assert _sim([(96, 97.25, 95, 96)]).fill_time is None
    assert _sim([(96, 97.5, 95, 96)]).fill_time is not None


def test_u_same_01_stop_before_target():
    res = _sim([(96, 97.5, 95, 96), (96, 101.5, 89, 90)])
    assert res.status == "STOP" and res.r < -1


def test_u_la_01_no_look_ahead():
    full = replay_day(day(), P)["sides"]["short"]
    for cut in ("10:00", "10:05"):
        d = day()
        part = replay_day(replace(d, fut=d.fut[d.fut.index < at(cut)]), P)["sides"]["short"]
        assert {k: v for k, v in part.items() if k != "result"} == {
            k: v for k, v in full.items() if k != "result"
        }
    d = day()
    early = replay_day(replace(d, fut=d.fut[d.fut.index < at("09:55")]), P)["sides"]["short"]
    assert early == {"rejects": []}


def test_p_2_mirror_symmetry():
    axis = 50_000
    d = day()
    flipped = replace(
        d,
        fut=ict.mirror(d.fut) + axis,
        spot=ict.mirror(d.spot) + axis,
        fut_prev=ict.mirror(d.fut_prev) + axis,
        spot_prev=ict.mirror(d.spot_prev) + axis,
        pdh=axis - d.pdl,
        pdl=axis - d.pdh,
    )
    short = replay_day(d, P)["sides"]["short"]
    long = replay_day(flipped, P)["sides"]["long"]
    assert long["result"]["status"] == short["result"]["status"]
    assert long["order"]["entry"] == pytest.approx(axis - short["order"]["entry"])
    # costs scale with price, so R differs only slightly
    assert long["result"]["r"] == pytest.approx(short["result"]["r"], abs=0.05)


def test_p_3_determinism():
    assert json.dumps(replay_day(day(), P)) == json.dumps(replay_day(day(), P))


def test_replay_from_the_collected_store(tmp_path):
    from app.dhan.contracts import Contract
    from app.market.calendar import TradingCalendar

    d = day()
    contract = Contract("NIFTY", "1", EXPIRY, 65, TICK)
    save_contracts(tmp_path / "contracts.json", [contract])

    def store(name, *frames, extra=()):
        rows = [
            [t.isoformat(), r.open, r.high, r.low, r.close, *extra]
            for f in frames
            for t, r in f.iterrows()
        ]
        merge_rows(tmp_path / "bars" / name, rows)

    store(f"{contract.key}.csv", d.fut_prev, d.fut, extra=(1,))
    store("NIFTY_SPOT.csv", d.spot_prev, d.spot)
    merge_rows(tmp_path / "daily" / "NIFTY.csv", [[PREV.isoformat(), 25000, d.pdh, d.pdl, 25000]])
    merge_rows(tmp_path / "daily" / "INDIAVIX.csv", [[PREV.isoformat(), 13, 13, 13, 13]])
    recs = replay(tmp_path, "NIFTY", P, TradingCalendar(tmp_path, enabled=False))
    assert [r["status"] for r in recs] == ["NO_PREVIOUS_DAY", "TRADE"]
    json.dumps(recs)
