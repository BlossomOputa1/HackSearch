"""Deterministic date parsing and status computation (no network, no LLM)."""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime

_EMPTY_TOKENS = {"", "TBA", "TBD", "N/A", "NA", "NONE", "UNKNOWN", "NULL"}
_ISO_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_ORDINAL_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.I)
_MDY_RE = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b")
_DMY_RE = re.compile(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})\b")
_MY_RE = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{4})\b")


def _strptime_any(text: str, formats: tuple[str, ...]) -> date | None:
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_flexible_date(raw: str | date | None, prefer_end_of_month: bool = False) -> date | None:
    """Parse ISO, 'Nov 30, 2026', '30 November 2026' or 'November 2026' into a date.

    Month-only values resolve to the 1st (or the last day when `prefer_end_of_month`).
    Returns None for empty / TBA / unparseable values.
    """
    if raw is None:
        return None
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()
    if text.upper() in _EMPTY_TOKENS:
        return None

    iso = _ISO_RE.search(text)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            pass

    text = _ORDINAL_RE.sub(r"\1", text)

    mdy = _MDY_RE.search(text)
    if mdy:
        parsed = _strptime_any(
            f"{mdy.group(1)} {mdy.group(2)} {mdy.group(3)}", ("%B %d %Y", "%b %d %Y")
        )
        if parsed:
            return parsed

    dmy = _DMY_RE.search(text)
    if dmy:
        parsed = _strptime_any(
            f"{dmy.group(1)} {dmy.group(2)} {dmy.group(3)}", ("%d %B %Y", "%d %b %Y")
        )
        if parsed:
            return parsed

    my = _MY_RE.search(text)
    if my:
        parsed = _strptime_any(f"{my.group(1)} {my.group(2)}", ("%B %Y", "%b %Y"))
        if parsed:
            if prefer_end_of_month:
                return date(
                    parsed.year, parsed.month, calendar.monthrange(parsed.year, parsed.month)[1]
                )
            return parsed
    return None


def to_iso(raw: str | date | None, prefer_end_of_month: bool = False) -> str | None:
    parsed = parse_flexible_date(raw, prefer_end_of_month=prefer_end_of_month)
    return parsed.isoformat() if parsed else None


def compute_status(
    start: str | date | None,
    end: str | date | None,
    deadline: str | date | None,
    today: date,
    window_days: int = 7,
) -> str | None:
    """Return 'closing_soon' | 'ongoing' | 'open' | 'expired', or None when fully undated."""
    s = parse_flexible_date(start)
    e = parse_flexible_date(end, prefer_end_of_month=True)
    d = parse_flexible_date(deadline, prefer_end_of_month=True)

    if s is None and e is None and d is None:
        return None
    if d is not None and d < today:
        return "expired"
    if e is not None and e < today:
        return "expired"
    if e is None and d is None and s is not None and s < today:
        return "expired"

    if d is not None and (d - today).days <= window_days:
        return "closing_soon"
    if e is not None and (e - today).days <= window_days:
        return "closing_soon"
    if s is not None and s <= today:
        return "ongoing"
    if s is not None and (s - today).days <= window_days:
        return "closing_soon"
    return "open"


def days_until(raw: str | date | None, today: date) -> int | None:
    parsed = parse_flexible_date(raw, prefer_end_of_month=True)
    return (parsed - today).days if parsed else None
