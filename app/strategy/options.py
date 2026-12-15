"""Option maths and contract rules for Nifty weekly options.

- Black-Scholes pricing/delta (used by the backtest because Dhan's expired-options
  endpoint currently rejects every request; India VIX is used as the IV input).
- Weekly expiry calendar (Tuesday expiry, moved to the previous trading day on holidays).
- Lot size, transaction charges and strike selection by premium band.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

SECONDS_PER_YEAR = 365.0 * 24 * 3600
MARKET_CLOSE = time(15, 30)


# --------------------------------------------------------------------------- BS
def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def years_to_expiry(now: datetime, expiry: date) -> float:
    secs = (datetime.combine(expiry, MARKET_CLOSE) - now).total_seconds()
    return max(secs, 60.0) / SECONDS_PER_YEAR


def bs_price(kind: str, spot: float, strike: float, t_years: float, iv: float, r: float) -> float:
    """European option price. kind = 'CE' or 'PE'. iv as a decimal (0.15)."""
    iv = max(iv, 0.01)
    sq = iv * math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t_years) / sq
    d2 = d1 - sq
    disc = math.exp(-r * t_years)
    if kind == "CE":
        price = spot * _norm_cdf(d1) - strike * disc * _norm_cdf(d2)
    else:
        price = strike * disc * _norm_cdf(-d2) - spot * _norm_cdf(-d1)
    return max(price, 0.05)


def bs_delta(kind: str, spot: float, strike: float, t_years: float, iv: float, r: float) -> float:
    iv = max(iv, 0.01)
    sq = iv * math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t_years) / sq
    return _norm_cdf(d1) if kind == "CE" else _norm_cdf(d1) - 1.0


def implied_vol(
    kind: str, price: float, spot: float, strike: float, t_years: float, r: float
) -> float | None:
    """Bisection implied volatility; None if the price is outside model bounds."""
    lo, hi = 0.01, 3.0
    if not (
        bs_price(kind, spot, strike, t_years, lo, r)
        <= price
        <= bs_price(kind, spot, strike, t_years, hi, r)
    ):
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if bs_price(kind, spot, strike, t_years, mid, r) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# --------------------------------------------------------------------- expiries
class ExpiryCalendar:
    """Nifty weekly expiry = Tuesday (from Sep 2025; Thursday before that).

    If the expiry weekday is not a trading day, expiry moves to the previous
    trading day. Trading days are learnt from the data itself, so holidays are
    detected automatically for the backtest period.
    """

    def __init__(self, trading_days: Iterable[date]) -> None:
        self.days = sorted(set(trading_days))
        self.day_set = set(self.days)
        self.last_known = self.days[-1] if self.days else date.min

    @staticmethod
    def _weekday_for(d: date) -> int:
        return 1 if d >= date(2025, 9, 1) else 3  # Tue / Thu

    def _is_trading(self, d: date) -> bool:
        if d > self.last_known:
            return d.weekday() < 5
        return d in self.day_set

    def _adjust(self, nominal: date) -> date:
        d = nominal
        while not self._is_trading(d):
            d -= timedelta(days=1)
        return d

    def nearest(self, d: date) -> date:
        """Nearest weekly expiry on or after trading day d."""
        nominal = d
        while nominal.weekday() != self._weekday_for(nominal):
            nominal += timedelta(days=1)
        exp = self._adjust(nominal)
        if exp < d:  # holiday shift moved it before d -> take the following week
            nominal += timedelta(days=7)
            exp = self._adjust(nominal)
        return exp

    def next_after(self, expiry: date) -> date:
        return self.nearest(expiry + timedelta(days=1))

    def trading_days_between(self, a: date, b: date) -> int:
        lo = bisect.bisect_left(self.days, a)
        hi = bisect.bisect_right(self.days, b)
        return max(hi - lo - 1, 0)


def nifty_lot_size(expiry: date) -> int:
    """75 until the Dec-2025 series, 65 from the January-2026 series onward."""
    return 75 if expiry < date(2026, 1, 1) else 65


# ---------------------------------------------------------------------- charges
@dataclass
class Charges:
    brokerage: float
    stt: float
    exchange: float
    sebi: float
    stamp: float
    gst: float

    @property
    def total(self) -> float:
        return self.brokerage + self.stt + self.exchange + self.sebi + self.stamp + self.gst


def option_charges(
    buy_price: float,
    sell_price: float,
    qty: int,
    trade_date: date,
    brokerage_per_order: float = 20.0,
) -> Charges:
    """Charges for a bought-then-sold option round trip (all on premium)."""
    buy_val = buy_price * qty
    sell_val = sell_price * qty
    turnover = buy_val + sell_val
    stt_rate = 0.0015 if trade_date >= date(2026, 4, 1) else 0.0010
    exch_rate = 0.0003553 if trade_date >= date(2026, 3, 1) else 0.0003503
    brokerage = 2 * brokerage_per_order
    exchange = turnover * exch_rate
    sebi = turnover * 10 / 1e7
    return Charges(
        brokerage=brokerage,
        stt=sell_val * stt_rate,
        exchange=exchange,
        sebi=sebi,
        stamp=buy_val * 0.00003,
        gst=0.18 * (brokerage + exchange + sebi),
    )


# -------------------------------------------------------------- strike choice
@dataclass
class StrikeChoice:
    strike: float
    price: float


def choose_strike(
    spot: float,
    price_of: Callable[[float], float | None],
    lo: float,
    hi: float,
    step: int = 50,
    max_steps: int = 40,
) -> StrikeChoice | None:
    """Strike nearest to the money whose premium lies in [lo, hi].

    `price_of(strike)` returns the premium (or None if unavailable). Nearest-to-
    the-money maximises liquidity and keeps delta close to 0.5 while honouring
    the premium band.
    """
    atm = round(spot / step) * step
    candidates: list[tuple[float, float, float]] = []
    for k in range(-max_steps, max_steps + 1):
        strike = atm + k * step
        if strike <= 0:
            continue
        px = price_of(strike)
        if px is not None and lo <= px <= hi:
            candidates.append((abs(strike - spot), -px, strike))
    if not candidates:
        return None
    _, neg_px, strike = min(candidates)
    return StrikeChoice(strike=float(strike), price=-neg_px)
