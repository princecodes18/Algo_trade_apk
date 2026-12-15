"""Jinja filters for Indian-style money and number formatting."""

from __future__ import annotations

from datetime import datetime

# Formats Dhan and NSE send dates in. The app shows all of them one way (format_when).
_WHEN_IN = (
    ("%d/%m/%Y %H:%M", True),  # Dhan tokenValidity
    ("%Y-%m-%d %H:%M:%S.%f", True),  # Dhan dataValidity
    ("%Y-%m-%d %H:%M:%S", True),
    ("%d-%b-%Y %H:%M:%S", True),  # NSE index timestamp
    ("%d-%b-%Y %H:%M", True),
    ("%Y-%m-%d", False),
    ("%d/%m/%Y", False),
)
WHEN_FORMAT = "%d %b %Y, %H:%M"
DATE_FORMAT = "%d %b %Y"


def format_when(value) -> str:
    """'29/11/2026 09:10' or '04-Dec-2026 15:40:00' -> '29 Nov 2026, 09:10'; dates -> '29 Nov 2026'.
    Anything else is returned unchanged."""
    if isinstance(value, datetime):
        return value.strftime(WHEN_FORMAT)
    text = str(value or "").strip()
    for fmt, has_time in _WHEN_IN:
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if has_time and (parsed.hour or parsed.minute):
            return parsed.strftime(WHEN_FORMAT)
        return parsed.strftime(DATE_FORMAT)
    return text or "—"


def _to_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _group_indian(whole: str) -> str:
    """'12345678' -> '1,23,45,678' (lakh/crore grouping)."""
    if len(whole) <= 3:
        return whole
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join([*groups, tail])


def format_number(value, decimals: int = 2) -> str:
    num = _to_float(value)
    if num is None:
        return "—"
    sign = "-" if num < 0 else ""
    text = f"{abs(num):.{decimals}f}"
    whole, _, frac = text.partition(".")
    return f"{sign}{_group_indian(whole)}" + (f".{frac}" if frac else "")


def format_inr(value, decimals: int = 2) -> str:
    text = format_number(value, decimals)
    if text == "—":
        return text
    return f"-₹{text[1:]}" if text.startswith("-") else f"₹{text}"


SEGMENT_NAMES = {"E": "Equity", "D": "Derivative", "C": "Currency", "M": "Commodity"}


def format_segments(value) -> str:
    """Dhan may send 'E, D, C, M,' -> 'Equity, Derivative, Currency, Commodity'."""
    parts = [p.strip() for p in str(value or "").split(",") if p.strip()]
    return ", ".join(SEGMENT_NAMES.get(p.upper(), p) for p in parts) or "—"


def pnl_class(value) -> str:
    num = _to_float(value) or 0.0
    return "pos" if num > 0 else "neg" if num < 0 else "flat"
