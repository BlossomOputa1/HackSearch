"""CTFtime API structured source adapter (`https://ctftime.org/api/v1/events/`)."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

from src.models import Event
from src.pipeline.dates import to_iso
from src.pipeline.normalize import canonicalize_url, clean_optional, infer_tags
from src.pipeline.rules import is_https
from src.sources.http import fetch_https_json, strip_html

CTFTIME_API_URL = "https://ctftime.org/api/v1/events/"
_NO_PRIZE_RE = re.compile(
    r"\b(to be announced|announced soon|tba|tbd|no monetary|none|sponsors?[:\s])\b", re.I
)
_CURRENCY_SNIP_RE = re.compile(
    r"((?:USD|EUR|GBP|\$|€|£|₦)\s?\d[\d,.]*(?:\s?(?:k|SATS))?|\d[\d,.]*\s?(?:USD|EUR|€|\$|SATS))",
    re.I,
)


def _clean_ctftime_prize(raw: Any) -> str | None:
    txt = strip_html(str(raw or "")).strip(" .:-")
    if not txt or _NO_PRIZE_RE.search(txt[:80]):
        return None
    m = _CURRENCY_SNIP_RE.search(txt)
    if m and len(txt) > 65:
        return clean_optional(m.group(1), 60)
    return clean_optional(txt, 65)


def parse_ctftime_events(payload: Any) -> list[Event]:
    if not isinstance(payload, list):
        return []
    events: list[Event] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        title = clean_optional(item.get("title"), 160)
        raw_url = str(item.get("url") or "").strip()
        fallback_url = str(item.get("ctftime_url") or "").strip()
        url = raw_url if is_https(raw_url) else fallback_url
        canon = canonicalize_url(url)
        if not title or not canon or not is_https(url):
            continue

        onsite = bool(item.get("onsite", False))
        fmt = "in-person" if onsite else "online"
        raw_loc = clean_optional(item.get("location"), 100)
        location = raw_loc if (onsite and raw_loc) else (raw_loc or "Global (Online)")

        start_iso = to_iso(item.get("start"))
        end_iso = to_iso(item.get("finish"), prefer_end_of_month=True)
        ctf_fmt = clean_optional(item.get("format"), 40) or "CTF"
        restrictions = clean_optional(item.get("restrictions"), 60)
        eligibility = (
            "Students / Academic teams"
            if restrictions and restrictions.lower() in {"academic", "high-school"}
            else "Open worldwide"
        )
        prizes = _clean_ctftime_prize(item.get("prizes"))
        desc = clean_optional(strip_html(item.get("description")), 260)
        summary = desc or f"{ctf_fmt} cybersecurity Capture The Flag competition."

        ev = Event(
            id=canon,
            name=title,
            url=url,
            category="coding",
            format=fmt,
            location=location,
            start_date=start_iso,
            end_date=end_iso,
            deadline=start_iso,
            summary=summary,
            prize_pool=prizes,
            cost="Free",
            eligibility=eligibility,
            tags=["cybersecurity"],
            source="ctftime",
        )
        ev.tags = infer_tags(ev)
        events.append(ev)
    return events


class CTFtimeSource:
    name = "ctftime"

    def __init__(self, window_days: int = 90, limit: int = 50) -> None:
        self.window_days = window_days
        self.limit = limit

    def fetch(self, today: date) -> list[Event]:
        start_dt = datetime(today.year, today.month, today.day, tzinfo=UTC)
        end_dt = start_dt + timedelta(days=self.window_days)
        data = fetch_https_json(
            CTFTIME_API_URL,
            params={
                "limit": self.limit,
                "start": int(start_dt.timestamp()),
                "finish": int(end_dt.timestamp()),
            },
        )
        return parse_ctftime_events(data)
