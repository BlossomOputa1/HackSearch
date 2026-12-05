"""Zindi Africa data science & AI competitions adapter (`https://api.zindi.africa/v1/competitions`)."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from src.models import Event
from src.pipeline.dates import to_iso
from src.pipeline.normalize import canonicalize_url, clean_optional, infer_tags
from src.sources.http import fetch_https_json, strip_html

ZINDI_API_URL = "https://api.zindi.africa/v1/competitions"


def _clean_reward(raw_reward: Any) -> str | None:
    txt = strip_html(str(raw_reward or ""))
    if not txt or txt.lower() in {"knowledge", "points", "none", "tba", "0"}:
        return None
    if re.fullmatch(r"[\$€£₦₹\s0.,-]+", txt):
        return None
    return clean_optional(txt, 80)


def parse_zindi_events(payload: Any) -> list[Event]:
    items = (
        payload.get("data", [])
        if isinstance(payload, dict)
        else (payload if isinstance(payload, list) else [])
    )
    if not isinstance(items, list):
        return []

    events: list[Event] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("visibility") and str(item.get("visibility")).lower() == "private":
            continue
        slug = str(item.get("id") or item.get("slug") or "").strip()
        title = clean_optional(strip_html(item.get("title")), 160)
        if not slug or not title:
            continue

        kind = str(item.get("kind") or "competition").lower()
        category = "hackathon" if "hack" in kind else "coding"
        start_iso = to_iso(item.get("start_time") or item.get("start_date"))
        end_iso = to_iso(item.get("end_time") or item.get("end_date"), prefer_end_of_month=True)
        if not start_iso and not end_iso:
            continue

        url = f"https://zindi.africa/competitions/{slug}"
        canon = canonicalize_url(url)
        subtitle = clean_optional(
            strip_html(item.get("subtitle") or item.get("blurb") or item.get("description")), 280
        )
        country = clean_optional(strip_html(item.get("country") or item.get("geography")), 80)
        location = f"{country} (Online)" if country else "Africa (Online)"
        prize = _clean_reward(item.get("reward") or item.get("prize"))

        ev = Event(
            id=canon,
            name=title,
            url=url,
            category=category,
            format="online",
            location=location,
            region="africa",
            start_date=start_iso,
            end_date=end_iso,
            deadline=end_iso,
            summary=subtitle or "Pan-African AI & data science competition on Zindi.",
            prize_pool=prize,
            cost="Free",
            eligibility=clean_optional(strip_html(item.get("eligibility")), 120)
            or "Africa & Global",
            team_size="1-4",
            tags=["data-science", "ai"],
            source="zindi",
        )
        ev.tags = infer_tags(ev)
        events.append(ev)
    return events


class ZindiSource:
    name = "zindi"

    def __init__(self, per_page: int = 30) -> None:
        self.per_page = per_page

    def fetch(self, today: date) -> list[Event]:
        _ = today
        data = fetch_https_json(ZINDI_API_URL, params={"page": 0, "per_page": self.per_page})
        return parse_zindi_events(data)
