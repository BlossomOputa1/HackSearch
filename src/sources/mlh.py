"""Major League Hacking (MLH) season events adapter (`https://mlh.io/seasons/<year>/events`)."""

from __future__ import annotations

import html as html_lib
import json
import re
from datetime import date
from typing import Any

from src.models import Event
from src.pipeline.dates import to_iso
from src.pipeline.normalize import canonicalize_url, clean_optional, infer_tags
from src.pipeline.rules import is_https, normalize_format
from src.sources.http import fetch_https_text, strip_html

_INERTIA_RE = re.compile(r"data-page=(['\"])(.*?)\1", re.S)
_CARD_RE = re.compile(
    r'<div[^>]+class="[^"]*\bevent\b[^"]*"[^>]*>(.*?)</div>\s*</div>\s*</div>',
    re.I | re.S,
)


def _event_from_mlh_dict(item: dict[str, Any]) -> Event | None:
    name = clean_optional(strip_html(item.get("name") or item.get("title")), 160)
    url = str(item.get("url") or item.get("website_url") or "").strip()
    canon = canonicalize_url(url)
    if not name or not canon or not is_https(url):
        return None

    loc_raw = clean_optional(strip_html(item.get("location")), 100) or "Everywhere, Worldwide"
    fmt_hint = str(item.get("format_type") or item.get("event_type") or "").lower()
    is_digital = (
        "digital" in fmt_hint
        or "online" in fmt_hint
        or any(tok in loc_raw.lower() for tok in ("everywhere", "worldwide", "online", "digital"))
    )
    fmt = "online" if is_digital else normalize_format(fmt_hint, loc_raw)
    location = "Global (Online)" if is_digital else loc_raw

    start_iso = to_iso(item.get("start_date") or item.get("starts_at"))
    end_iso = to_iso(item.get("end_date") or item.get("ends_at"), prefer_end_of_month=True)

    ev = Event(
        id=canon,
        name=name,
        url=url,
        category="hackathon",
        format=fmt,
        location=location,
        start_date=start_iso,
        end_date=end_iso,
        deadline=end_iso or start_iso,
        summary="MLH official student hackathon.",
        cost="Free",
        eligibility="Students worldwide",
        team_size="1-4",
        tags=["student-only", "beginner-friendly"],
        source="mlh",
    )
    ev.tags = infer_tags(ev)
    return ev


def parse_mlh_html(raw_html: str) -> list[Event]:
    """Extract MLH events from either Inertia `data-page` JSON or Schema.org HTML microdata."""
    events: dict[str, Event] = {}

    for inertia in _INERTIA_RE.finditer(raw_html):
        raw_attr = html_lib.unescape(inertia.group(2)).strip()
        if not raw_attr.startswith("{"):
            continue
        try:
            page_data = json.loads(raw_attr)
            props = page_data.get("props", {}) if isinstance(page_data, dict) else {}
            for val in props.values():
                entries = (
                    val
                    if isinstance(val, list)
                    else (val.get("data", []) if isinstance(val, dict) else [])
                )
                for entry in entries:
                    if isinstance(entry, dict):
                        ev = _event_from_mlh_dict(entry)
                        if ev:
                            events.setdefault(ev.id, ev)
        except json.JSONDecodeError:
            continue

    for match in _CARD_RE.finditer(raw_html):
        block = match.group(1)
        link_m = re.search(r'<a[^>]+href="(https://[^"]+)"', block, re.I)
        name_m = re.search(r'itemprop="name"[^>]*>(.*?)</', block, re.I | re.S)
        start_m = re.search(r'itemprop="startDate"[^>]+content="([^"]+)"', block, re.I)
        end_m = re.search(r'itemprop="endDate"[^>]+content="([^"]+)"', block, re.I)
        loc_m = re.search(r'class="[^"]*event-location[^"]*"[^>]*>(.*?)</div>', block, re.I | re.S)
        hybrid_m = re.search(
            r'class="[^"]*event-hybrid-notes[^"]*"[^>]*>(.*?)</div>', block, re.I | re.S
        )
        if not link_m or not name_m:
            continue
        ev = _event_from_mlh_dict(
            {
                "name": name_m.group(1),
                "url": link_m.group(1),
                "start_date": start_m.group(1) if start_m else "",
                "end_date": end_m.group(1) if end_m else "",
                "location": loc_m.group(1) if loc_m else "",
                "format_type": hybrid_m.group(1) if hybrid_m else "",
            }
        )
        if ev:
            events.setdefault(ev.id, ev)

    return list(events.values())


class MLHSource:
    name = "mlh"

    def fetch(self, today: date) -> list[Event]:
        season_year = today.year + 1 if today.month >= 7 else today.year
        collected: dict[str, Event] = {}
        for yr in {season_year, today.year}:
            url = f"https://mlh.io/seasons/{yr}/events"
            try:
                raw_html = fetch_https_text(url)
            except Exception:  # noqa: BLE001
                continue
            for ev in parse_mlh_html(raw_html):
                collected.setdefault(ev.id, ev)
        return list(collected.values())
