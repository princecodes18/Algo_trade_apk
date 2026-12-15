import math

from app.strategy.indicators import bollinger, pivots_traditional, rma, rsi, supertrend


def test_rma_is_seeded_with_sma_then_wilder_smoothed():
    out = rma([1, 2, 3, 4, 5], 3)
    assert out[:2] == [None, None]
    assert out[2] == 2.0
    assert math.isclose(out[3], (2.0 * 2 + 4) / 3)
    assert math.isclose(out[4], (out[3] * 2 + 5) / 3)


def test_rsi_hand_computed_and_extremes():
    c = [10, 11, 10, 12, 11]
    out = rsi(c, 2)
    # gains [1,0,2,0], losses [0,1,0,1]; seed ag=0.5 al=0.5 -> 50 at index 2
    assert out[:2] == [None, None]
    assert math.isclose(out[2], 50.0)
    ag, al = (0.5 + 2) / 2, (0.5 + 0) / 2  # index 3
    assert math.isclose(out[3], 100 - 100 / (1 + ag / al))
    assert rsi(list(range(30)), 14)[-1] == 100.0


def test_bollinger_uses_population_stdev():
    c = [float(x) for x in range(1, 21)]
    basis, up, lo = bollinger(c, 20, 2)
    assert basis[18] is None
    sd = math.sqrt(sum((x - 10.5) ** 2 for x in c) / 20)
    assert math.isclose(basis[19], 10.5) and math.isclose(up[19], 10.5 + 2 * sd)
    assert math.isclose(lo[19], 10.5 - 2 * sd)


def test_supertrend_follows_trend_and_flips_on_close_through_the_line():
    closes = [100 + i for i in range(30)] + [129 - 8 * i for i in range(1, 6)]
    h = [x + 1 for x in closes]
    lo = [x - 1 for x in closes]
    line, trend = supertrend(h, lo, closes, 10, 2)
    assert line[8] is None and line[9] is not None
    assert trend[29] == 1 and line[29] < closes[29]
    flip = next(i for i in range(30, 35) if trend[i] == -1)
    assert line[flip] > closes[flip]
    assert all(trend[i] == 1 for i in range(9, 30))


def test_traditional_pivots():
    pv = pivots_traditional(110, 90, 100)
    assert pv["P"] == 100 and pv["R1"] == 110 and pv["S1"] == 90
    assert pv["R2"] == 120 and pv["S2"] == 80 and pv["R3"] == 130 and pv["S3"] == 70
