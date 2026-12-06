"""Deterministic date parsing and status computation (no network, no LLM)."""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime

_EMPTY_TOKENS = {"", "TBA", "TBD", "N/A", "NA", "NONE", "UNKNOWN", "NULL"}
_ISO_RE = re.compile(r"(?<!\d)(\d{4})[-/](\d{2})[-/](\d{2})(?!\d)")
_ORDINAL_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.I)
_MDY_RE = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b")
_DMY_RE = re.compile(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})\b")
_MY_RE = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{4})\b")
_YEAR_RE = re.compile(r"\b(20\d{2})\b")


def _strptime_any(text: str, formats: tuple[str, ...]) -> date | None:
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_flexible_date(raw: str | date | None, prefer_end_of_month: bool = False) -> date | None:
    """Parse ISO ('YYYY-MM-DD' / 'YYYY/MM/DD' / ISO-8601), 'Nov 30, 2026', '30 Nov 2026',
    or 'November 2026' into a `datetime.date`.

    When a range like 'Dec 10 - Dec 14, 2026' is passed, `prefer_end_of_month=True`
    picks the end of the range while `False` picks the start.
    Returns None for empty / TBA / unparseable values.
    """
    if raw is None:
        return None
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()
    if text.upper() in _EMPTY_TOKENS:
        return None

    iso_matches = list(_ISO_RE.finditer(text))
    if iso_matches:
        chosen = iso_matches[-1] if prefer_end_of_month and len(iso_matches) > 1 else iso_matches[0]
        try:
            return date(int(chosen.group(1)), int(chosen.group(2)), int(chosen.group(3)))
        except ValueError:
            pass

    text = _ORDINAL_RE.sub(r"\1", text)

    # Handle 'Dec 01 - 20, 2026' and 'Dec 10 - Jan 15, 2027' ranges for both start and end
    range_mdy = re.search(
        r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})\s*[-–—to]+\s*([A-Za-z]{3,9}\.?\s+)?(\d{1,2}),?\s+(\d{4})\b",
        text,
        re.I,
    )
    if range_mdy:
        if prefer_end_of_month:
            end_month = (range_mdy.group(3) or range_mdy.group(1)).strip().rstrip(".")
            parsed = _strptime_any(
                f"{end_month} {range_mdy.group(4)} {range_mdy.group(5)}",
                ("%B %d %Y", "%b %d %Y"),
            )
        else:
            start_month = range_mdy.group(1).strip().rstrip(".")
            parsed = _strptime_any(
                f"{start_month} {range_mdy.group(2)} {range_mdy.group(5)}",
                ("%B %d %Y", "%b %d %Y"),
            )
        if parsed:
            return parsed

    # Handle '10 - 14 December 2026' ranges for both start and end
    range_dmy = re.search(
        r"\b(\d{1,2})\s*[-–—to]+\s*(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})\b",
        text,
        re.I,
    )
    if range_dmy:
        day_grp = range_dmy.group(2) if prefer_end_of_month else range_dmy.group(1)
        month_str = range_dmy.group(3).strip().rstrip(".")
        parsed = _strptime_any(
            f"{day_grp} {month_str} {range_dmy.group(4)}",
            ("%d %B %Y", "%d %b %Y"),
        )
        if parsed:
            return parsed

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
                last_day = calendar.monthrange(parsed.year, parsed.month)[1]
                return date(parsed.year, parsed.month, last_day)
            return parsed
    return None


def has_stale_edition_year(title: str, today: date) -> bool:
    """True when an event title explicitly names only past edition years (e.g. 'Hackathon 2024')."""
    years = [int(y) for y in _YEAR_RE.findall(title or "")]
    if not years:
        return False
    # Allow Dec/Jan boundary spillover only if max year >= today.year - 1 in early Jan
    min_valid_year = today.year - 1 if today.month == 1 else today.year
    return max(years) < min_valid_year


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
    # A start date only acts as the effective cutoff when no deadline/end is known
    # (e.g. contests where registration closes at kickoff). Otherwise "starts soon"
    # must not be mislabelled as "closing soon".
    if d is None and e is None and s is not None and (s - today).days <= window_days:
        return "closing_soon"
    return "open"


def days_until(raw: str | date | None, today: date) -> int | None:
    parsed = parse_flexible_date(raw, prefer_end_of_month=True)
    return (parsed - today).days if parsed else None
