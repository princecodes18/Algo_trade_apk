import math
from datetime import date, datetime, timedelta

from app.strategy.options import (
    ExpiryCalendar,
    bs_delta,
    bs_price,
    choose_strike,
    implied_vol,
    nifty_lot_size,
    option_charges,
)


def test_put_call_parity_and_delta():
    s, k, t, iv, r = 25000, 25100, 5 / 365, 0.14, 0.065
    ce, pe = bs_price("CE", s, k, t, iv, r), bs_price("PE", s, k, t, iv, r)
    assert math.isclose(ce - pe, s - k * math.exp(-r * t), abs_tol=0.01)
    assert 0 < bs_delta("CE", s, k, t, iv, r) < 1
    assert -1 < bs_delta("PE", s, k, t, iv, r) < 0


def test_implied_vol_round_trip():
    px = bs_price("CE", 25000, 25000, 3 / 365, 0.17, 0.065)
    assert math.isclose(implied_vol("CE", px, 25000, 25000, 3 / 365, 0.065), 0.17, abs_tol=1e-4)


def _days(start: date, end: date, holidays=()):
    d, out = start, []
    while d <= end:
        if d.weekday() < 5 and d not in holidays:
            out.append(d)
        d += timedelta(days=1)
    return out


def test_weekly_expiry_is_tuesday_and_moves_back_on_holiday():
    cal = ExpiryCalendar(
        _days(date(2026, 11, 2), date(2026, 11, 30), holidays={date(2026, 11, 24)})
    )
    assert cal.nearest(date(2026, 11, 18)) == date(2026, 11, 23)  # Tue 24th holiday -> Mon 23rd
    assert cal.nearest(date(2026, 11, 23)) == date(2026, 11, 23)  # expiry day itself
    assert cal.nearest(date(2026, 11, 25)) == date(2026, 12, 1)
    assert cal.next_after(date(2026, 11, 23)) == date(2026, 12, 1)


def test_lot_size_changes_with_january_2026_series():
    assert nifty_lot_size(date(2025, 12, 30)) == 75
    assert nifty_lot_size(date(2026, 1, 6)) == 65


def test_charges_match_the_documented_worked_example():
    # 1 lot (65) bought at 150, sold at 180, Rs 20/order, post-April-2026 STT -> ~Rs 74
    ch = option_charges(150, 180, 65, date(2026, 6, 1), 20)
    assert math.isclose(ch.stt, 17.55, abs_tol=0.01)
    assert math.isclose(ch.total, 74.06, abs_tol=0.05)
    assert option_charges(150, 180, 65, date(2026, 1, 15), 20).stt < ch.stt  # 0.10% earlier


def test_choose_strike_nearest_the_money_inside_band():
    now = datetime(2026, 3, 4, 10, 0)
    del now
    prices = {24800: 320, 24850: 290, 24900: 255, 24950: 220, 25000: 190, 25050: 160, 25100: 130}
    pick = choose_strike(25010, lambda k: prices.get(k), 150, 300)
    assert pick.strike == 25000 and pick.price == 190
    assert choose_strike(25010, lambda k: prices.get(k), 400, 500) is None
