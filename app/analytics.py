"""Risk analysis and performance analytics from the trading journal (read-only statistics).

Every figure uses the Net P&L you journal for each trade. Daily figures (Sharpe, VaR) use the
journaled days only, so a day without an entry is not counted as a flat day. These are
descriptions of the past sample, not forecasts or sizing instructions.
"""

from __future__ import annotations

import math
import statistics
from datetime import date, timedelta

RANGES = {"7d": 7, "30d": 30, "all": None}
MIN_DAYS = 5  # fewer journaled days than this: no Sharpe or VaR
SMALL_SAMPLE = 30  # trades


def journal_trades(entries: list[dict]) -> list[dict]:
    """The journal's trades with a P&L, oldest first."""
    rows = [
        {
            "date": d["date"],
            "time": t.get("time") or "",
            "pnl": float(t["pnl"]),
            "r": t.get("r"),
            "instrument": t.get("instrument") or "",
        }
        for d in entries
        for t in d.get("trades", [])
        if t.get("pnl") is not None
    ]
    return sorted(rows, key=lambda t: (t["date"], t["time"]))


def _streaks(pnls: list[float]) -> tuple[int, int]:
    best = worst = win = loss = 0
    for p in pnls:
        win, loss = (win + 1, 0) if p > 0 else (0, loss + 1) if p < 0 else (0, 0)
        best, worst = max(best, win), max(worst, loss)
    return best, worst


def _pct(x: float | None, cap: float | None) -> float | None:
    return round(x / cap * 100, 2) if cap and x is not None else None


def analyse(
    trades: list[dict],
    today: date,
    range_key: str = "30d",
    capital: float | None = None,
    risk_per_trade: float | None = None,
    loss_limit: float | None = None,
) -> dict:
    days = RANGES.get(range_key, 30)
    if days is not None:
        since = (today - timedelta(days=days - 1)).isoformat()
        trades = [t for t in trades if t["date"] >= since]
    pnls = [t["pnl"] for t in trades]
    n = len(pnls)
    cap = capital if capital and capital > 0 else None
    out: dict = {"range": range_key, "trades": n, "capital": cap, "small_sample": n < SMALL_SAMPLE}
    if n == 0:
        return out

    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    net = sum(pnls)
    gross_win, gross_loss = sum(wins), -sum(losses)
    avg_win = gross_win / len(wins) if wins else None
    avg_loss = gross_loss / len(losses) if losses else None
    rs = [t["r"] for t in trades if t.get("r") is not None]

    # equity curve: cumulative net P&L after each trade, drawdown from the running peak
    curve, cum, peak, peak_i, max_dd, dd_base = [], 0.0, 0.0, 0, 0.0, None
    for i, (t, p) in enumerate(zip(trades, pnls, strict=True), start=1):
        cum += p
        if cum > peak:
            peak, peak_i = cum, i
        if peak - cum > max_dd:
            max_dd, dd_base = peak - cum, peak
        curve.append({"n": i, "date": t["date"], "cum": round(cum, 2)})

    daily: dict[str, float] = {}
    for t in trades:
        daily[t["date"]] = daily.get(t["date"], 0.0) + t["pnl"]
    day_pnls = list(daily.values())
    sharpe = var95 = None
    if len(day_pnls) >= MIN_DAYS:
        sd = statistics.stdev(day_pnls)
        sharpe = statistics.mean(day_pnls) / sd * math.sqrt(252) if sd > 0 else None
        var95 = statistics.quantiles(day_pnls, n=20, method="inclusive")[0]  # 5th percentile

    win_rate = len(wins) / n
    payoff = avg_win / avg_loss if avg_win and avg_loss else None
    kelly = win_rate - (1 - win_rate) / payoff if payoff else None
    best, worst = _streaks(pnls)

    out.update(
        {
            "net": round(net, 2),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(win_rate * 100, 1),
            "gross_win": round(gross_win, 2),
            "gross_loss": round(gross_loss, 2),
            "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
            "expectancy": round(net / n, 2),
            "avg_r": round(statistics.mean(rs), 2) if rs else None,
            "avg_win": round(avg_win, 2) if avg_win else None,
            "avg_loss": round(avg_loss, 2) if avg_loss else None,
            "payoff": round(payoff, 2) if payoff else None,
            "sharpe": round(sharpe, 2) if sharpe is not None else None,
            "days": len(day_pnls),
            "max_dd": round(max_dd, 2),
            "max_dd_pct": round(max_dd / (cap + dd_base) * 100, 2) if cap and max_dd else None,
            "peak": round(peak, 2),
            "peak_trade": peak_i,
            "recovery": round(net / max_dd, 2) if max_dd else None,
            "var95": round(var95, 2) if var95 is not None else None,
            "var95_pct": _pct(var95, cap),
            "half_kelly_pct": round(max(kelly, 0) / 2 * 100, 1) if kelly is not None else None,
            "risk_per_trade": risk_per_trade,
            "risk_per_trade_pct": _pct(risk_per_trade, cap),
            "loss_limit": loss_limit,
            "within_limit": (var95 is None or loss_limit is None or -var95 <= loss_limit),
            "best_streak": best,
            "worst_streak": worst,
            "curve": curve,
        }
    )
    return out
