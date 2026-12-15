"""Trading rules: every number in one place. Edit here; app/discipline.py reads them.

The app places no orders. These rules are enforced two ways:
  - day-ending rules (loss limit, profit lock, trade count) stop the day; in enforced mode the
    loss guard then runs its existing kill sequence;
  - entry rules flag any trade that broke them in the trade book, and `check_entry` is the
    pre-trade gate that any future order path must call before placing an entry.

Times are IST, "HH:MM". Money is rupees. Loss and profit figures count charges (estimated).
"""

LOT_SIZE = 65  # NIFTY lot; check it after each NSE revision
MAX_OPEN_LOTS = 5  # open at once, all contracts together (325 qty)
EXPIRY_MAX_LOTS = 2  # on an expiry day (130 qty)
# NIFTY weekly expiry is Tuesday; add the date here when a holiday moves it (YYYY-MM-DD)
EXTRA_EXPIRY_DATES: list[str] = []

RULES = {
    # day-ending rules
    "daily_loss_limit": 3000.0,  # stop for the day at this loss, after charges
    "profit_lock_at": 5000.0,  # once the day is up this much (after charges) ...
    "profit_floor": 2500.0,  # ... stop if it falls back to this
    "max_trades": 3,  # flat-to-flat trades a day
    "extra_trade_if_positive": False,
    "hard_max_trades": 3,
    "max_losses": 3,
    # entry rules
    "max_open_qty": MAX_OPEN_LOTS * LOT_SIZE,
    "expiry_max_qty": EXPIRY_MAX_LOTS * LOT_SIZE,
    "extra_expiry_dates": EXTRA_EXPIRY_DATES,
    "cooldown_after_loss_min": 10,
    "cooldown_after_two_losses_min": 30,  # two or more losses in a row
    "market_open": "09:15",
    "earliest_entry": "09:30",  # earlier only if the setup was planned before market_open
    "last_entry": "11:00",  # two-week trial: change or set to "15:30" to switch it off
    # sizing (planner)
    "risk_per_trade": 800.0,
    "max_risk": 950.0,
    "reward_r": 3.0,
}
