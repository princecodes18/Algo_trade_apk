"""Every Version A parameter, with the rule or ambiguity ID that sets it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time

EPS = 1e-6  # price comparisons
STRATEGY, VERSION = "ict_transfer_nse_index", "0.1.18-draft/A"


@dataclass(frozen=True)
class Params:
    equity: float  # N-R20: required, no default (user, 2026-12-11)
    # window
    sweep_start: time = time(9, 30)  # N-R04 / A-N02
    entry_end: time = time(11, 30)  # N-R04 / A-N02
    midday: tuple[time, time] = (time(12, 0), time(13, 30))  # A-N03, outside the window anyway
    mpc_block: tuple[time, time] = (time(9, 45), time(10, 30))  # N-R19, in Version A (user)
    expiry_cutoff: time = time(14, 30)  # N-R12 / A-N09
    flatten: time = time(15, 15)  # N-R21
    basis_time: time = time(15, 29)  # N-R03c
    cas1_basis_time: time = time(15, 14)  # N-R03c after a 15:15 auction session (user)
    max_gap_minutes: int = 3  # parent G2
    # structure
    sweep_min_ticks: int = 1  # R06
    mss_confirm: str = "close"  # N-R08; "wick" is the sensitivity case
    mss_timeout_bars: int = 12  # A02
    fvg_min_pct: float = 0.00004  # N-R09
    fvg_grace_bars: int = 2  # A06
    # order
    entry_offset_ticks: int = 1  # R12
    fill_through_ticks: int = 1  # N-R16
    stop_buffer_ticks: int = 1  # N-R13a
    stop_min_sigma: float = 0.15  # N-R13b
    stop_max_sigma: float = 1.2  # N-R13b
    min_rr: float = 2.0  # A18
    cost_floor_k: float = 3.0  # N-R14b / A-N07
    # size and costs
    risk_pct: float = 0.005  # R20
    lots: int = 2  # N-R20
    stop_slippage_ticks: int = 1  # plan §7 #17
    other_fees_pts: float = 3.0  # UNVERIFIED placeholder: brokerage, exchange fees, GST, stamp

    def charges(self, price: float, d: date) -> float:
        """Round-trip charges per unit in points. STT 0.05% of the sale from 2026-04-01 (S-12)."""
        stt = 0.0005 if d >= date(2026, 4, 1) else 0.0002
        return stt * abs(price) + self.other_fees_pts

    def cost(self, price: float, d: date, tick: float) -> float:
        """Round-trip cost used to plan: charges plus slippage each way (N-R14b)."""
        return self.charges(price, d) + 2 * self.stop_slippage_ticks * tick
