"""Opt-in structured adapters: Kaggle Official API (credentials) & curated Luma calendars."""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from src.models import Event
from src.pipeline.dates import to_iso
from src.pipeline.normalize import canonicalize_url, clean_optional, infer_tags
from src.pipeline.rules import is_https, normalize_format
from src.sources.http import fetch_https_json, fetch_https_text, strip_html

KAGGLE_API_URL = "https://www.kaggle.com/api/v1/competitions/list"
_NEXT_DATA_RE = re.compile(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.I | re.S)


def parse_kaggle_events(payload: Any) -> list[Event]:
    if not isinstance(payload, list):
        return []
    events: list[Event] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        title = clean_optional(strip_html(item.get("title")), 160)
        ref = str(item.get("ref") or item.get("url") or "").strip()
        url = (
            ref
            if ref.startswith("https://")
            else (f"https://www.kaggle.com/competitions/{ref}" if ref else "")
        )
        canon = canonicalize_url(url)
        if not title or not canon or not is_https(url):
            continue

        deadline_iso = to_iso(item.get("deadline"), prefer_end_of_month=True)
        start_iso = to_iso(item.get("enabledDate"))
        if not deadline_iso:
            continue

        reward = clean_optional(strip_html(item.get("reward")), 60)
        prize = (
            None
            if (reward and reward.lower() in {"knowledge", "swag", "kudos", "medals"})
            else reward
        )
        max_team = item.get("maxTeamSize")
        team_size = f"1-{max_team}" if isinstance(max_team, int) and max_team > 1 else "1"
        desc = clean_optional(strip_html(item.get("description")), 260)

        ev = Event(
            id=canon,
            name=title,
            url=url,
            category="coding",
            format="online",
            location="Global (Online)",
            region="global",
            start_date=start_iso,
            end_date=deadline_iso,
            deadline=deadline_iso,
            summary=desc or "Data science & machine learning competition on Kaggle.",
            prize_pool=prize,
            cost="Free",
            eligibility="Open worldwide",
            team_size=team_size,
            tags=["data-science", "ai"],
            source="kaggle",
        )
        ev.tags = infer_tags(ev)
        events.append(ev)
    return events


class KaggleSource:
    name = "kaggle"

    def __init__(self, username: str, key: str) -> None:
        self.username = username
        self.key = key

    def fetch(self, today: date) -> list[Event]:
        _ = today
        data = fetch_https_json(
            KAGGLE_API_URL,
            params={"sortBy": "latestDeadline", "page": 1},
            auth=(self.username, self.key),
        )
        return parse_kaggle_events(data)


def parse_luma_html(raw_html: str) -> list[Event]:
    """Extract competitive events (hackathons, pitch days) from a Luma calendar `__NEXT_DATA__`."""
    next_m = _NEXT_DATA_RE.search(raw_html)
    if not next_m:
        return []
    try:
        data = json.loads(next_m.group(1))
    except json.JSONDecodeError:
        return []

    collected: dict[str, Event] = {}

    def _visit(node: Any) -> None:
        if isinstance(node, dict):
            ev_obj = node.get("event") if isinstance(node.get("event"), dict) else node
            name = clean_optional(strip_html(ev_obj.get("name")), 160)
            slug = str(ev_obj.get("url") or "").strip()
            start_iso = to_iso(ev_obj.get("start_at"))
            end_iso = to_iso(ev_obj.get("end_at"), prefer_end_of_month=True)
            if name and slug and start_iso:
                url = slug if slug.startswith("https://") else f"https://lu.ma/{slug.lstrip('/')}"
                if is_https(url):
                    lower_name = name.lower()
                    cat = (
                        "pitch"
                        if ("pitch" in lower_name or "demo day" in lower_name)
                        else "hackathon"
                    )
                    geo = ev_obj.get("geo_address_info") or {}
                    city = clean_optional(
                        ", ".join(filter(None, [geo.get("city"), geo.get("country")]))
                        if isinstance(geo, dict)
                        else "",
                        100,
                    )
                    loc_type = str(ev_obj.get("location_type") or "").lower()
                    fmt = (
                        "online"
                        if (loc_type == "online" or not city)
                        else normalize_format(loc_type, city)
                    )
                    canon = canonicalize_url(url)
                    ev = Event(
                        id=canon,
                        name=name,
                        url=url,
                        category=cat,
                        format=fmt,
                        location=city or "Global (Online)",
                        start_date=start_iso,
                        end_date=end_iso or start_iso,
                        deadline=start_iso,
                        summary=clean_optional(strip_html(ev_obj.get("description")), 240)
                        or "Tech builder event on Luma.",
                        source="luma",
                    )
                    ev.tags = infer_tags(ev)
                    collected.setdefault(ev.id, ev)
            for val in node.values():
                _visit(val)
        elif isinstance(node, list):
            for elem in node:
                _visit(elem)

    _visit(data)
    return list(collected.values())


class LumaSource:
    name = "luma"

    def __init__(self, calendar_urls: tuple[str, ...]) -> None:
        self.calendar_urls = calendar_urls

    def fetch(self, today: date) -> list[Event]:
        _ = today
        collected: dict[str, Event] = {}
        for url in self.calendar_urls:
            if not is_https(url):
                continue
            raw_html = fetch_https_text(url)
            for ev in parse_luma_html(raw_html):
                collected.setdefault(ev.id, ev)
        return list(collected.values())
