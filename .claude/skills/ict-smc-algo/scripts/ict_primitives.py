"""ICT / Smart Money Concepts primitives: pure, typed, lookahead-safe helpers.

Source of truth: docs/ICT_Algorithm_Concepts.md, amended by docs/ICT_Algorithm_Audit.md.

Conventions
-----------
* Input: OHLCV ``pd.DataFrame`` with columns ``open, high, low, close`` (``volume``
  optional) and a sorted ``DatetimeIndex``.
* Bars are addressed by integer POSITION (0..n-1), not by label.
* Every detector returns a ``known_at`` position: the bar at whose CLOSE the
  signal first becomes usable. Never act on a row while ``known_at > t``.
* ``side="long"`` is the bullish logic as written in the source document.
  ``side="short"`` runs the same logic on the mirrored series
  (``H'=-L, L'=-H, O'=-O, C'=-C``) and maps prices back, so long and short can
  never drift apart.
* Everything tagged ``EXTENSION`` goes beyond the source document.

Not financial advice. Any strategy built from these helpers needs out-of-sample
testing with realistic fees and slippage before use.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import time
from typing import Literal

import numpy as np
import pandas as pd

Side = Literal["long", "short"]
OHLC = ("open", "high", "low", "close")


# =============================================================================
# Parameters
# =============================================================================
@dataclass(frozen=True)
class ICTParams:
    """Every threshold used by the primitives and the example strategy.

    Defaults are the choices recorded in docs/ICT_Algorithm_Audit.md.
    """

    fractal_n: int = 1  # bars on each side of a fractal (doc: 3-candle fractal -> 1)
    allow_equal_highs_lows: bool = False  # EXTENSION: ">=" on the left side (equal highs/lows)
    min_fvg_size: float = 0.0  # minimum gap (price units); 0 = any positive gap
    mitigation_mode: Literal["touch", "ce", "full"] = "ce"
    min_pen: float = 0.0  # minimum wick penetration beyond a level for a sweep
    manipulation_body_rule: Literal["body", "close"] = "body"
    displacement_mode: Literal["avg_body", "atr"] = "avg_body"
    displacement_body_mult: float = 1.5  # body >= mult x mean body of previous N bars
    displacement_lookback: int = 20
    displacement_atr_mult: float = 1.0  # body >= mult x ATR (atr mode)
    atr_len: int = 14
    displacement_min_body_ratio: float = 0.6  # body / range
    mss_window: int = 10  # max LTF bars from sweep to the structure break
    sweep_lookback: int = 100  # EXTENSION: swing lows older than this (bars) are not MSS sweeps
    cisd_engulf: Literal["body", "wick"] = "body"
    cisd_min_block_len: int = 2
    min_rrr: float = 2.0
    stop_buffer: float = 0.0
    trail_buffer: float = 0.0
    setup_ttl_htf_bars: int = 2
    poi_lookback_htf_bars: int = 50
    risk_pct: float = 0.01  # EXTENSION: fixed-fraction position sizing
    lot_size: int = 1
    drop_cross_session_fvgs: bool = True  # EXTENSION: ignore FVGs created by session gaps


@dataclass(frozen=True)
class Session:
    """Trading session used for HTF anchoring and gap handling (EXTENSION).

    ``Session.nse()`` = NSE cash/F&O hours in IST. Use ``session=None`` for
    24-hour markets (forex, crypto): bins then follow plain pandas resampling.
    """

    open: time = time(9, 15)
    close: time = time(15, 30)
    tz: str | None = "Asia/Kolkata"

    @classmethod
    def nse(cls) -> Session:
        return cls()


DEFAULT_PARAMS = ICTParams()
NSE = Session()


# =============================================================================
# Mirroring (short side = long logic on the mirrored series)
# =============================================================================
def mirror(df: pd.DataFrame) -> pd.DataFrame:
    """Price-mirror an OHLC frame: bullish structure becomes bearish and vice versa."""
    out = df.copy()
    out["open"] = -df["open"]
    out["close"] = -df["close"]
    out["high"] = -df["low"]
    out["low"] = -df["high"]
    return out


def _oriented(df: pd.DataFrame, side: Side) -> pd.DataFrame:
    if side not in ("long", "short"):
        raise ValueError(f"side must be 'long' or 'short', got {side!r}")
    return df if side == "long" else mirror(df)


def _sgn(side: Side) -> float:
    return 1.0 if side == "long" else -1.0


def _arrays(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    missing = [c for c in OHLC if c not in df.columns]
    if missing:
        raise KeyError(f"missing OHLC columns: {missing}")
    return tuple(df[c].to_numpy(dtype=float) for c in OHLC)  # type: ignore[return-value]


# =============================================================================
# Fractal swing points
# =============================================================================
def find_fractal_highs(
    df: pd.DataFrame, n: int = 1, confirm_lag: int | None = None, allow_equal: bool = False
) -> pd.DataFrame:
    """Fractal (swing) highs: ``H[i] > H[i-k]`` and ``H[i] > H[i+k]`` for k = 1..n.

    Knowable at the close of bar ``i + confirm_lag`` (``confirm_lag`` defaults to
    ``n`` and may not be smaller: the right-hand bars must have closed).
    ``allow_equal`` (EXTENSION) uses ``>=`` on the left so the last of a run of
    equal highs qualifies.

    Returns columns ``idx, time, price, known_at``.
    """
    lag = n if confirm_lag is None else confirm_lag
    if lag < n:
        raise ValueError("confirm_lag < n would use bars that have not closed yet (lookahead)")
    h = df["high"]
    cond = pd.Series(True, index=df.index)
    for k in range(1, n + 1):
        left = h >= h.shift(k) if allow_equal else h > h.shift(k)
        cond &= left & (h > h.shift(-k))
    idx = np.flatnonzero(cond.fillna(False).to_numpy())
    return pd.DataFrame(
        {
            "idx": idx,
            "time": df.index[idx],
            "price": h.to_numpy()[idx],
            "known_at": idx + lag,
        }
    )


def find_fractal_lows(
    df: pd.DataFrame, n: int = 1, confirm_lag: int | None = None, allow_equal: bool = False
) -> pd.DataFrame:
    """Fractal lows: ``L[i] < L[i-k]`` and ``L[i] < L[i+k]`` (mirror of the highs)."""
    out = find_fractal_highs(mirror(df), n, confirm_lag, allow_equal)
    out["price"] = -out["price"]
    return out


def find_fractals(df: pd.DataFrame, side: Side, kind: Literal["high", "low"], n: int = 1, **kw):
    """Side-relative fractals. For ``side="short"`` a "low" is a swing HIGH of the real series."""
    if (side == "long") == (kind == "high"):
        return find_fractal_highs(df, n, **kw)
    return find_fractal_lows(df, n, **kw)


def latest_known(table: pd.DataFrame, t: int, before_idx: int | None = None) -> pd.Series | None:
    """Most recent row with ``known_at <= t`` (and ``idx < before_idx`` if given)."""
    rows = table[table["known_at"] <= t]
    if before_idx is not None:
        rows = rows[rows["idx"] < before_idx]
    return None if rows.empty else rows.iloc[-1]


# =============================================================================
# Fair Value Gaps
# =============================================================================
def session_ids(index: pd.DatetimeIndex, session: Session | None) -> np.ndarray:
    """Trading-session id per bar (session date), or all zeros for 24h markets."""
    if session is None:
        return np.zeros(len(index), dtype=np.int64)
    idx = index
    if session.tz and idx.tz is not None:
        idx = idx.tz_convert(session.tz)
    return idx.normalize().asi8


def find_fvgs(
    df: pd.DataFrame,
    min_size: float = 0.0,
    session: Session | None = None,
    drop_cross_session: bool = True,
) -> pd.DataFrame:
    """Three-candle Fair Value Gaps. ``idx`` is the middle (displacement) candle.

    * Bullish (BISI): ``H[i-1] < L[i+1]``; zone ``bottom = H[i-1]``, ``top = L[i+1]``.
    * Bearish (SIBI): ``L[i-1] > H[i+1]``; zone ``bottom = H[i+1]``, ``top = L[i-1]``.

    Knowable at the close of candle 3 (``known_at = idx + 1``). A gap equal to
    zero is not an FVG. With a ``session`` and ``drop_cross_session`` (EXTENSION),
    gaps whose candles 1 and 3 belong to different sessions (overnight gaps) are
    dropped.

    Returns ``idx, time, side ('bull'|'bear'), top, bottom, ce, size, known_at``.
    """
    o, h, l, c = _arrays(df)  # noqa: E741
    n = len(df)
    if n < 3:
        return _empty_fvgs()
    i = np.arange(1, n - 1)
    bull = h[i - 1] < l[i + 1]
    bear = l[i - 1] > h[i + 1]
    sid = session_ids(df.index, session)
    same = sid[i - 1] == sid[i + 1] if (session is not None and drop_cross_session) else True
    rows = []
    for mask, side in ((bull & same, "bull"), (bear & same, "bear")):
        k = i[mask]
        if side == "bull":
            top, bottom = l[k + 1], h[k - 1]
        else:
            top, bottom = l[k - 1], h[k + 1]
        rows.append(
            pd.DataFrame(
                {
                    "idx": k,
                    "time": df.index[k],
                    "side": side,
                    "top": top,
                    "bottom": bottom,
                    "ce": (top + bottom) / 2,
                    "size": top - bottom,
                    "known_at": k + 1,
                }
            )
        )
    out = pd.concat(rows, ignore_index=True)
    out = out[(out["size"] > 0) & (out["size"] >= min_size)]
    return out.sort_values(["idx", "side"]).reset_index(drop=True)


def _empty_fvgs() -> pd.DataFrame:
    cols = ["idx", "time", "side", "top", "bottom", "ce", "size", "known_at"]
    return pd.DataFrame({c: [] for c in cols})


def track_fvg_mitigation(
    df: pd.DataFrame, fvgs: pd.DataFrame, mode: Literal["touch", "ce", "full"] = "ce"
) -> pd.DataFrame:
    """Add ``touched_at``, ``mitigated_at`` and ``inverted_at`` (positions, NaN if never).

    Evaluated on bars after the FVG is known (``j > known_at``):

    * bullish: touched = ``L[j] <= top``; mitigated = ``L[j] <=`` top / CE / bottom
      for mode touch / ce / full; inverted (invalidated) = ``C[j] < bottom``.
    * bearish: touched = ``H[j] >= bottom``; mitigated = ``H[j] >=`` bottom / CE / top;
      inverted = ``C[j] > top`` (this is the iFVG trigger for longs).

    These are event times computed over the whole frame: only use one when the
    event position is ``<= t``.
    """
    o, h, l, c = _arrays(df)  # noqa: E741
    out = fvgs.copy()
    touched, mitigated, inverted = [], [], []
    for row in fvgs.itertuples(index=False):
        start = int(row.known_at) + 1
        if row.side == "bull":
            lvl = {"touch": row.top, "ce": row.ce, "full": row.bottom}[mode]
            t_ = _first(l[start:] <= row.top, start)
            m_ = _first(l[start:] <= lvl, start)
            v_ = _first(c[start:] < row.bottom, start)
        else:
            lvl = {"touch": row.bottom, "ce": row.ce, "full": row.top}[mode]
            t_ = _first(h[start:] >= row.bottom, start)
            m_ = _first(h[start:] >= lvl, start)
            v_ = _first(c[start:] > row.top, start)
        touched.append(t_)
        mitigated.append(m_)
        inverted.append(v_)
    out["touched_at"] = touched
    out["mitigated_at"] = mitigated
    out["inverted_at"] = inverted
    return out


def _first(mask: np.ndarray, offset: int) -> float:
    hits = np.flatnonzero(mask)
    return float(hits[0] + offset) if hits.size else math.nan


def unmitigated_at(fvgs: pd.DataFrame, t: int) -> pd.DataFrame:
    """FVGs known by bar ``t`` and neither mitigated nor inverted by ``t`` (needs tracking)."""
    known = fvgs["known_at"] <= t
    open_ = ~(fvgs["mitigated_at"] <= t) & ~(fvgs["inverted_at"] <= t)
    return fvgs[known & open_]


# =============================================================================
# Manipulation vs displacement
# =============================================================================
def is_manipulation(
    bar: pd.Series | dict,
    level: float,
    side: Side = "long",
    min_pen: float = 0.0,
    body_rule: Literal["body", "close"] = "body",
) -> bool:
    """Stop-hunt candle against ``level``. Knowable at the close of that bar.

    long: ``low < level - min_pen`` and the body closes back above the level.
    ``body_rule="body"`` (default) requires ``min(open, close) > level`` (whole
    body inside); ``"close"`` only requires ``close > level`` (doc pseudocode).
    short: mirror (``high > level + min_pen``, body/close back below).
    """
    s = _sgn(side)
    o, h, l, c = (s * bar["open"], s * bar["high"], s * bar["low"], s * bar["close"])  # noqa: E741
    if side == "short":
        h, l = l, h  # noqa: E741
    lv = s * level
    swept = l < lv - min_pen
    inside = min(o, c) > lv if body_rule == "body" else c > lv
    return bool(swept and inside)


def manipulation_mask(
    df: pd.DataFrame,
    level: float,
    side: Side = "long",
    min_pen: float = 0.0,
    body_rule: Literal["body", "close"] = "body",
) -> np.ndarray:
    """Vectorized :func:`is_manipulation` over every bar of ``df``."""
    d = _oriented(df, side)
    o, h, l, c = _arrays(d)  # noqa: E741
    lv = _sgn(side) * level
    inside = np.minimum(o, c) > lv if body_rule == "body" else c > lv
    return (l < lv - min_pen) & inside


def atr(df: pd.DataFrame, length: int = 14) -> np.ndarray:
    """Simple-average true range over the PREVIOUS ``length`` bars (value at i excludes bar i)."""
    o, h, l, c = _arrays(df)  # noqa: E741
    prev_c = np.r_[np.nan, c[:-1]]
    tr = np.nanmax(np.vstack([h - l, np.abs(h - prev_c), np.abs(l - prev_c)]), axis=0)
    return pd.Series(tr).rolling(length).mean().shift(1).to_numpy()


def large_body_mask(df: pd.DataFrame, side: Side, params: ICTParams = DEFAULT_PARAMS) -> np.ndarray:
    """Direction-matching candle with a "displacement" body (threshold from ``params``).

    avg_body: ``body >= body_mult x mean(body of previous lookback bars)``;
    atr: ``body >= atr_mult x ATR(previous atr_len bars)``. Both also need
    ``body / range >= min_body_ratio``. Knowable at the close of the bar.
    """
    d = _oriented(df, side)
    o, h, l, c = _arrays(d)  # noqa: E741
    body = np.abs(c - o)
    rng = h - l
    if params.displacement_mode == "atr":
        ref = params.displacement_atr_mult * atr(d, params.atr_len)
    else:
        mean_prev = pd.Series(body).rolling(params.displacement_lookback).mean().shift(1)
        ref = params.displacement_body_mult * mean_prev.to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = np.where(rng > 0, body / rng, 0.0)
        big = body >= ref
    return (
        (c > o)
        & np.nan_to_num(big, nan=False).astype(bool)
        & (ratio >= params.displacement_min_body_ratio)
    )


def is_displacement(
    df: pd.DataFrame, i: int, level: float, side: Side = "long", params: ICTParams = DEFAULT_PARAMS
) -> bool:
    """Displacement through ``level`` at bar ``i``. Knowable at the close of ``i + 1``.

    long: ``C[i] > level``, bullish large body (see :func:`large_body_mask`) and
    bar ``i`` is candle 2 of a bullish FVG (``H[i-1] < L[i+1]``). Returns False if
    bar ``i + 1`` does not exist yet. short: mirror.
    """
    if i < 1 or i + 1 >= len(df):
        return False
    d = _oriented(df, side)
    o, h, l, c = _arrays(d)  # noqa: E741
    lv = _sgn(side) * level
    gap = l[i + 1] - h[i - 1]
    return bool(
        c[i] > lv and large_body_mask(df, side, params)[i] and gap > max(params.min_fvg_size, 0.0)
    )


# =============================================================================
# Market Structure Shift
# =============================================================================
def detect_mss(
    df: pd.DataFrame,
    side: Side = "long",
    params: ICTParams = DEFAULT_PARAMS,
    start: int = 0,
    require_displacement: bool = False,
    sweep: tuple[int, float] | None = None,
) -> pd.DataFrame:
    """Market Structure Shifts (doc 2.3), all three conditions required.

    long:
      1. Sweep at bar ``s``: the first bar after a confirmed fractal low ``p``
         (``s > p.known_at``) that trades below it is a manipulation (body back
         above). Pass ``sweep=(s, level)`` to use an external sweep instead
         (e.g. the HTF key-level tap).
      2. Break at bar ``b`` in ``(s, s + mss_window]``: first close above the most
         recent fractal high formed before ``s`` and confirmed by ``b``. If any
         bar in ``(s, b)`` closes below the swept level, the sweep failed.
      3. Bar ``b`` is candle 2 of a bullish FVG (optionally also a displacement
         body). No FVG -> no MSS.

    Knowable at the close of ``b + 1`` (``known_at``). Only bars ``>= start``
    are considered as sweeps. Returns one row per MSS with prices in real
    (unmirrored) terms: ``sweep_idx, level, sweep_extreme, swing_idx, swing_price,
    break_idx, fvg_top, fvg_bottom, known_at``.
    """
    d = _oriented(df, side)
    o, h, l, c = _arrays(d)  # noqa: E741
    n = len(d)
    s_ = _sgn(side)
    lows = find_fractal_lows(d, params.fractal_n, allow_equal=params.allow_equal_highs_lows)
    highs = find_fractal_highs(d, params.fractal_n, allow_equal=params.allow_equal_highs_lows)
    big = large_body_mask(d, "long", params) if require_displacement else None

    sweeps: list[tuple[int, float]] = []
    if sweep is not None:
        sweeps.append((sweep[0], s_ * sweep[1]))
    else:
        for row in lows.itertuples(index=False):
            first = int(row.known_at) + 1
            if first >= n or row.idx < start - params.sweep_lookback:
                continue
            below = np.flatnonzero(l[first:] < row.price - params.min_pen)
            if not below.size:
                continue
            s = first + int(below[0])
            body_ok = (
                min(o[s], c[s]) > row.price
                if params.manipulation_body_rule == "body"
                else c[s] > row.price
            )
            if s >= start and body_ok:
                sweeps.append((s, row.price))

    events = []
    for s, level in sweeps:
        for b in range(s + 1, min(s + params.mss_window, n - 1) + 1):
            if c[b] < level:
                break  # sweep failed: closed back below the swept level
            ref = latest_known(highs, b, before_idx=s)
            if ref is None or c[b] <= ref["price"]:
                continue
            gap_ok = b + 1 < n and l[b + 1] - h[b - 1] > max(params.min_fvg_size, 0.0)
            disp_ok = big is None or bool(big[b])
            if gap_ok and disp_ok:
                ext = float(np.min(l[s : b + 1]))
                events.append(
                    {
                        "sweep_idx": s,
                        "level": s_ * level,
                        "sweep_extreme": s_ * ext,
                        "swing_idx": int(ref["idx"]),
                        "swing_price": s_ * float(ref["price"]),
                        "break_idx": b,
                        "fvg_top": s_ * l[b + 1] if side == "long" else s_ * h[b - 1],
                        "fvg_bottom": s_ * h[b - 1] if side == "long" else s_ * l[b + 1],
                        "known_at": b + 1,
                    }
                )
            break  # first close beyond the swing decides: with or without FVG
    cols = [
        "sweep_idx",
        "level",
        "sweep_extreme",
        "swing_idx",
        "swing_price",
        "break_idx",
        "fvg_top",
        "fvg_bottom",
        "known_at",
    ]
    return pd.DataFrame(events, columns=cols)


# =============================================================================
# Entry models (point-in-time: "does bar t produce an entry?")
# =============================================================================
@dataclass(frozen=True)
class Signal:
    model: str
    side: Side
    idx: int  # bar whose close confirms the signal (= known_at)
    price: float  # entry price
    detail: dict


def detect_ifvg(
    df: pd.DataFrame,
    t: int,
    side: Side,
    tap_idx: int,
    eligible_from: int,
    fvgs: pd.DataFrame | None = None,
    params: ICTParams = DEFAULT_PARAMS,
) -> Signal | None:
    """Model 1, inverted FVG. long: bar ``t`` is the FIRST close above the top of an
    opposite (bearish) FVG that

    * formed during the descent: ``idx >= eligible_from`` and known before ``t``,
    * had not been inverted before the key-level tap (``inverted_at >= tap_idx``),
    * and ``t >= tap_idx``.

    Entry = ``C[t]``. Knowable at close of ``t``. Uses only bars ``<= t``.
    ``fvgs`` may be a precomputed :func:`track_fvg_mitigation` table for speed.
    """
    if t < tap_idx:
        return None
    view = df.iloc[: t + 1]
    if fvgs is None:
        fvgs = track_fvg_mitigation(
            view, find_fvgs(view, params.min_fvg_size), params.mitigation_mode
        )
    opp = "bear" if side == "long" else "bull"
    cand = fvgs[
        (fvgs["side"] == opp)
        & (fvgs["idx"] >= eligible_from)
        & (fvgs["known_at"] < t)
        & (fvgs["inverted_at"] == t)
    ]
    if cand.empty:
        return None
    f = cand.iloc[-1]  # most recent FVG inverted by this bar
    return Signal(
        "iFVG",
        side,
        t,
        float(df["close"].iloc[t]),
        {"fvg_idx": int(f["idx"]), "fvg_top": float(f["top"]), "fvg_bottom": float(f["bottom"])},
    )


def detect_cisd(
    df: pd.DataFrame,
    t: int,
    side: Side,
    tap_idx: int,
    eligible_from: int = 0,
    params: ICTParams = DEFAULT_PARAMS,
) -> Signal | None:
    """Model 2, Change in State of Delivery. long:

    * block ``B`` = the most recent run of ``>= cisd_min_block_len`` consecutive
      down-close bars (``C < O``) that ends before ``t`` and starts at or after
      ``eligible_from``;
    * bar ``t`` closes up and ``C[t] > max(O[B])`` (engulfs the whole BODY of the
      block, doc text) or ``> max(H[B])`` with ``cisd_engulf="wick"`` (pseudocode);
    * it is the first such close since the block ended, and ``t >= tap_idx``.

    Entry = ``C[t]``. Knowable at close of ``t``.
    """
    if t < tap_idx or t < 1:
        return None
    d = _oriented(df.iloc[: t + 1], side)
    o, h, l, c = _arrays(d)  # noqa: E741
    if not c[t] > o[t]:
        return None
    down = c < o
    e = t - 1
    while e >= eligible_from and not down[e]:
        e -= 1
    if e < eligible_from:
        return None
    s = e
    while s - 1 >= eligible_from and down[s - 1]:
        s -= 1
    if e - s + 1 < params.cisd_min_block_len:
        return None
    ref = o[s : e + 1].max() if params.cisd_engulf == "body" else h[s : e + 1].max()
    if not c[t] > ref or np.any(c[e + 1 : t] > ref):
        return None
    sg = _sgn(side)
    return Signal(
        "CISD",
        side,
        t,
        float(df["close"].iloc[t]),
        {"block_start": int(s), "block_end": int(e), "engulf_level": sg * float(ref)},
    )


def detect_mss_fvg_entry(
    df: pd.DataFrame,
    t: int,
    side: Side,
    tap_idx: int,
    params: ICTParams = DEFAULT_PARAMS,
    mode: Literal["close", "limit"] = "close",
    limit_ttl: int = 10,
    sweep: tuple[int, float] | None = None,
) -> Signal | None:
    """Model 3, MSS + FVG with a displacement break candle, after the tap.

    * ``mode="close"``: enter at the close of the bar that completes the FVG
      (``break_idx + 1``). The doc's "close of the shift candle" would be
      lookahead because the FVG is not known until the next bar closes.
    * ``mode="limit"``: after the MSS is known, buy at the FVG's near edge
      (top for longs) on the first bar within ``limit_ttl`` bars that trades
      into it; fill at ``min(open, edge)`` for longs.

    ``sweep=(tap_idx, level)`` lets the HTF tap count as the sweep when the key
    level is an ERL; otherwise an LTF fractal sweep at or after the tap is needed.
    """
    if t < tap_idx:
        return None
    view = df.iloc[: t + 1]
    events = detect_mss(view, side, params, start=tap_idx, require_displacement=True, sweep=sweep)
    events = events[events["sweep_idx"] >= tap_idx]
    if events.empty:
        return None
    ev = events.iloc[0]
    k = int(ev["known_at"])
    detail = {
        k2: (float(v) if isinstance(v, float | np.floating) else int(v)) for k2, v in ev.items()
    }
    if mode == "close":
        if t != k:
            return None
        return Signal("MSS_FVG", side, t, float(df["close"].iloc[t]), detail)
    if not k < t <= k + limit_ttl:
        return None
    edge = float(ev["fvg_top"] if side == "long" else ev["fvg_bottom"])
    bar = df.iloc[t]
    prev = df.iloc[k + 1 : t]
    if side == "long":
        if bar["low"] > edge or (len(prev) and (prev["low"] <= edge).any()):
            return None
        return Signal("MSS_FVG_limit", side, t, min(float(bar["open"]), edge), detail)
    if bar["high"] < edge or (len(prev) and (prev["high"] >= edge).any()):
        return None
    return Signal("MSS_FVG_limit", side, t, max(float(bar["open"]), edge), detail)


# =============================================================================
# Targets, risk, sizing
# =============================================================================
def identify_failed_swing_target(
    fractal_highs: pd.DataFrame, before_idx: int, as_of: int, side: Side = "long"
) -> pd.Series | None:
    """The "failed" swing (doc 2.4): the swing whose push into the swept level failed.

    long: the most recent fractal HIGH with ``idx < before_idx`` (the sweep/tap
    bar) that is confirmed by ``as_of``. For ``side="short"`` pass fractal LOWS.
    All positions must be on the same timeframe as the table.
    """
    del side  # same rule on both sides; the caller passes the opposite-side table
    return latest_known(fractal_highs, as_of, before_idx=before_idx)


def compute_rrr(entry: float, stop: float, target: float, side: Side = "long") -> float:
    """Reward-to-risk. 0 when the geometry is wrong (target or stop on the wrong side).

    The doc's ``abs()`` version reports a positive RRR for a target behind the
    entry; this one does not.
    """
    s = _sgn(side)
    risk = s * (entry - stop)
    reward = s * (target - entry)
    if risk <= 0 or reward <= 0:
        return 0.0
    return reward / risk


def position_size(
    equity: float, risk_pct: float, entry: float, stop: float, lot_size: int = 1
) -> int:
    """Quantity risking ``risk_pct`` of ``equity``, rounded DOWN to whole lots (EXTENSION)."""
    per_unit = abs(entry - stop)
    if per_unit <= 0 or equity <= 0 or risk_pct <= 0 or lot_size <= 0:
        return 0
    lots = math.floor(equity * risk_pct / (per_unit * lot_size))
    return max(lots, 0) * lot_size


# =============================================================================
# Multi-timeframe alignment
# =============================================================================
TIMEFRAME_MATRIX: dict[str, str] = {
    "1W": "4h",
    "1D": "1h",
    "4h": "15min",
    "1h": "5min",
    "15min": "1min",
}


def resample_htf(df: pd.DataFrame, rule: str, session: Session | None = NSE) -> pd.DataFrame:
    """Build HTF bars from LTF bars without lookahead.

    * ``session`` given (EXTENSION): bins are anchored to the session open each
      day (e.g. NSE 4h -> 09:15-13:15 and 13:15-15:30; "1D" = one session;
      "1W" = Monday-based week). Bars outside the session are dropped.
    * ``session=None``: plain left-closed, left-labelled pandas bins (24h markets).

    Adds ``first_pos`` / ``last_pos``: LTF positions of the first and last bar in
    each HTF bar. An HTF bar is knowable at the close of LTF bar ``last_pos``.

    Adds ``complete``: False for a final HTF bar that is still forming (the data
    ends before the bar's scheduled end, e.g. a live frame at 11:00 with "1D").
    Never use an incomplete bar's values; :func:`resample_htf_to_ltf` ignores it.
    """
    pos = pd.Series(np.arange(len(df)), index=df.index)
    times = df.index
    if session is None:
        if rule.upper() in ("1W", "W"):
            norm = df.index.normalize()
            labels = norm - pd.to_timedelta(norm.day_of_week, unit="D")
        else:
            labels = df.index.floor(rule)
        key = pd.Series(np.asarray(labels), index=df.index)
    else:
        local = (
            df.index.tz_convert(session.tz)
            if (df.index.tz is not None and session.tz)
            else df.index
        )
        tod = local.hour * 60 + local.minute
        in_sess = (tod >= session.open.hour * 60 + session.open.minute) & (
            tod < session.close.hour * 60 + session.close.minute
        )
        day = local.normalize()
        if rule.upper() in ("1D", "D"):
            lab = day
        elif rule.upper() in ("1W", "W"):
            lab = day - pd.to_timedelta(local.day_of_week, unit="D")
        else:
            step = pd.Timedelta(rule)
            open_ts = day + pd.Timedelta(hours=session.open.hour, minutes=session.open.minute)
            k = ((local - open_ts) // step).astype(np.int64)
            lab = open_ts + k * step
        key = pd.Series(np.asarray(lab), index=df.index)[in_sess]
        df, pos, times = df[in_sess], pos[in_sess], local[in_sess]
    g = pd.DataFrame(
        {
            "open": df["open"].to_numpy(),
            "high": df["high"].to_numpy(),
            "low": df["low"].to_numpy(),
            "close": df["close"].to_numpy(),
            "volume": df["volume"].to_numpy() if "volume" in df else 0.0,
            "pos": pos.to_numpy(),
            "key": key.to_numpy(),
        }
    ).groupby("key", sort=True)
    out = pd.DataFrame(
        {
            "open": g["open"].first(),
            "high": g["high"].max(),
            "low": g["low"].min(),
            "close": g["close"].last(),
            "volume": g["volume"].sum(),
            "first_pos": g["pos"].min(),
            "last_pos": g["pos"].max(),
        }
    )
    out.index.name = "time"
    out["complete"] = True
    if len(out):  # earlier bars are complete because later data exists
        step = times.to_series().diff().median() if len(times) > 1 else pd.Timedelta(0)
        end = _htf_bin_end(out.index[-1], rule, session)
        out.iloc[-1, out.columns.get_loc("complete")] = bool(times[-1] + step >= end)
    return out


def _htf_bin_end(label: pd.Timestamp, rule: str, session: Session | None) -> pd.Timestamp:
    """Scheduled end of the HTF bar that starts at ``label``."""
    upper = rule.upper()
    if session is None:
        return label + (pd.Timedelta(days=7) if upper in ("1W", "W") else pd.Timedelta(rule))
    close = pd.Timedelta(hours=session.close.hour, minutes=session.close.minute)
    day = label.normalize()
    if upper in ("1D", "D"):
        return day + close
    if upper in ("1W", "W"):
        return day + pd.Timedelta(days=4) + close  # Friday's close
    return min(label + pd.Timedelta(rule), day + close)


def resample_htf_to_ltf(htf: pd.DataFrame, n_ltf: int) -> np.ndarray:
    """For each LTF position t, the position of the last HTF bar COMPLETED by t (or -1).

    An LTF bar inside a forming HTF bar sees only the previous, closed HTF bar.
    A final bar flagged ``complete=False`` is never reported as completed.
    """
    last = htf["last_pos"].to_numpy(dtype=np.int64).copy()
    if "complete" in htf:
        last[~htf["complete"].to_numpy(dtype=bool)] = np.iinfo(np.int64).max
    return np.searchsorted(last, np.arange(n_ltf), side="right") - 1


def htf_bin_of(htf: pd.DataFrame, n_ltf: int) -> np.ndarray:
    """For each LTF position t, the position of the HTF bar that CONTAINS t (or -1)."""
    first = htf["first_pos"].to_numpy()
    return np.searchsorted(first, np.arange(n_ltf), side="right") - 1
