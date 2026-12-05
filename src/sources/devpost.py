"""Devpost public hackathons JSON API adapter (`https://devpost.com/api/hackathons`)."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from src.models import Event
from src.pipeline.dates import to_iso
from src.pipeline.normalize import canonicalize_url, clean_optional, infer_tags
from src.pipeline.rules import is_https, normalize_format
from src.sources.http import fetch_https_json, strip_html

DEVPOST_API_URL = "https://devpost.com/api/hackathons"


def _clean_prize(raw_prize: Any) -> str | None:
    txt = strip_html(str(raw_prize or ""))
    txt = re.sub(r"([\$€£₦₹])\s+(?=\d)", r"\1", txt)
    if not txt or re.fullmatch(r"[\$€£₦₹\s0.,-]+", txt):
        return None
    return clean_optional(txt, 80)


def parse_devpost_events(payload: Any) -> list[Event]:
    items = payload.get("hackathons", []) if isinstance(payload, dict) else []
    if not isinstance(items, list):
        return []

    events: list[Event] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("invite_only") is True:
            continue
        if str(item.get("open_state") or "").lower() == "ended":
            continue

        title = clean_optional(strip_html(item.get("title")), 160)
        url = str(item.get("url") or "").strip()
        canon = canonicalize_url(url)
        if not title or not canon or not is_https(url):
            continue

        loc_obj = item.get("displayed_location")
        raw_loc = (
            strip_html(loc_obj.get("location"))
            if isinstance(loc_obj, dict)
            else strip_html(str(loc_obj or ""))
        )
        location = clean_optional(raw_loc, 100) or "Global (Online)"
        fmt = normalize_format(
            "online" if location.lower() in {"online", "everywhere"} else "in-person", location
        )
        if location.lower() == "online":
            location = "Global (Online)"

        dates_raw = str(item.get("submission_period_dates") or "")
        start_iso = to_iso(dates_raw, prefer_end_of_month=False)
        end_iso = to_iso(dates_raw, prefer_end_of_month=True)

        themes = [
            strip_html(t.get("name"))
            for t in (item.get("themes") or [])
            if isinstance(t, dict) and t.get("name")
        ]
        org = clean_optional(strip_html(item.get("organization_name")), 60)
        prize = _clean_prize(item.get("prize_amount"))
        theme_str = f"Themes: {', '.join(themes[:4])}." if themes else ""
        org_str = f"Hosted by {org}. " if org else ""
        summary = (
            clean_optional(f"{org_str}{theme_str}".strip(), 280)
            or "Software & AI hackathon on Devpost."
        )

        seed_tags: list[str] = []
        joined_themes = " ".join(themes).lower()
        if "beginner" in joined_themes:
            seed_tags.append("beginner-friendly")

        ev = Event(
            id=canon,
            name=title,
            url=url,
            category="hackathon",
            format=fmt,
            location=location,
            start_date=start_iso,
            end_date=end_iso,
            deadline=end_iso,
            summary=summary,
            prize_pool=prize,
            cost="Free",
            eligibility="Open to developers & students",
            tags=seed_tags,
            source="devpost",
        )
        ev.tags = infer_tags(ev)
        events.append(ev)
    return events


class DevpostSource:
    name = "devpost"

    def __init__(self, pages: int = 2) -> None:
        self.pages = pages

    def fetch(self, today: date) -> list[Event]:
        _ = today
        collected: dict[str, Event] = {}
        queries: list[dict[str, Any]] = [
            {"status[]": ["upcoming", "open"], "challenge_type[]": "online", "page": p}
            for p in range(1, self.pages + 1)
        ]
        queries.append({"status[]": ["upcoming", "open"], "search": "Africa", "page": 1})
        queries.append({"status[]": ["upcoming", "open"], "search": "Nigeria", "page": 1})

        for params in queries:
            data = fetch_https_json(DEVPOST_API_URL, params=params)
            for ev in parse_devpost_events(data):
                collected.setdefault(ev.id, ev)
        return list(collected.values())
