"""Challengermode open gaming & esports tournaments adapter (`https://www.challengermode.com`)."""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from src.models import Event
from src.pipeline.dates import to_iso
from src.pipeline.normalize import canonicalize_url, clean_optional, infer_tags
from src.pipeline.rules import is_https
from src.sources.devpost import DEVPOST_API_URL, parse_devpost_events
from src.sources.http import fetch_https_json, fetch_https_text, strip_html

CHALLENGERMODE_URLS: tuple[str, ...] = ("https://www.challengermode.com/",)
_NEXT_DATA_RE = re.compile(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.I | re.S)
_JSON_LD_RE = re.compile(
    r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', re.I | re.S
)


def _walk_dicts(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        found.append(node)
        for val in node.values():
            found.extend(_walk_dicts(val))
    elif isinstance(node, list):
        for elem in node:
            found.extend(_walk_dicts(elem))
    return found


def _tournament_to_event(item: dict[str, Any]) -> Event | None:
    name = clean_optional(strip_html(item.get("name") or item.get("title")), 160)
    raw_url = str(item.get("url") or "").strip()
    tid = str(item.get("id") or item.get("tournamentId") or "").strip()
    if not raw_url and tid and len(tid) >= 6:
        raw_url = f"https://www.challengermode.com/s/tournaments/{tid}"
    if not name or not is_https(raw_url):
        return None

    start_raw = (
        item.get("startDate")
        or item.get("scheduledStartTime")
        or item.get("startAt")
        or item.get("startsAt")
    )
    end_raw = item.get("endDate") or item.get("endAt") or item.get("endsAt")
    start_iso = to_iso(start_raw)
    end_iso = to_iso(end_raw, prefer_end_of_month=True) or start_iso
    if not start_iso:
        return None

    state = str(item.get("state") or item.get("status") or "").lower()
    if state in {"finished", "completed", "cancelled", "canceled", "ended"}:
        return None

    game = clean_optional(
        strip_html(
            (item.get("game") or {}).get("name")
            if isinstance(item.get("game"), dict)
            else item.get("gameName")
        ),
        60,
    )
    prize = clean_optional(
        strip_html(item.get("prizePool") or item.get("prize") or item.get("FormattedPrizePool")),
        80,
    )
    region_hint = clean_optional(strip_html(item.get("region") or item.get("location")), 80)
    location = f"{region_hint} (Online)" if region_hint else "Global (Online)"
    team_size_val = item.get("lineupSize") or item.get("teamSize")
    team_size = (
        f"{team_size_val}v{team_size_val}"
        if isinstance(team_size_val, int) and team_size_val > 1
        else None
    )
    desc = clean_optional(strip_html(item.get("description")), 240)
    summary = desc or (
        f"Open {game} esports tournament." if game else "Open online esports tournament."
    )

    canon = canonicalize_url(raw_url)
    if not canon:
        return None
    ev = Event(
        id=canon,
        name=name,
        url=raw_url,
        category="esports",
        format="online",
        location=location,
        start_date=start_iso,
        end_date=end_iso,
        deadline=start_iso,
        summary=summary,
        prize_pool=prize,
        cost="Free" if item.get("isFree", True) else None,
        eligibility="Open registration",
        team_size=team_size,
        source="challengermode",
    )
    ev.tags = infer_tags(ev)
    return ev


def parse_challengermode_html(raw_html: str) -> list[Event]:
    """Parse tournament listings from JSON-LD `SportsEvent`/`Event` blocks or `__NEXT_DATA__`."""
    collected: dict[str, Event] = {}

    for match in _JSON_LD_RE.finditer(raw_html):
        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        for obj in _walk_dicts(data):
            if str(obj.get("@type") or "") in {"Event", "SportsEvent", "SocialEvent"}:
                ev = _tournament_to_event(obj)
                if ev:
                    collected.setdefault(ev.id, ev)

    next_m = _NEXT_DATA_RE.search(raw_html)
    if next_m:
        try:
            next_data = json.loads(next_m.group(1))
            for obj in _walk_dicts(next_data):
                if any(k in obj for k in ("scheduledStartTime", "tournamentId", "prizePool")):
                    ev = _tournament_to_event(obj)
                    if ev:
                        collected.setdefault(ev.id, ev)
        except json.JSONDecodeError:
            pass

    return list(collected.values())


class ChallengermodeSource:
    name = "challengermode"

    def __init__(self, urls: tuple[str, ...] = CHALLENGERMODE_URLS) -> None:
        self.urls = urls

    def fetch(self, today: date) -> list[Event]:
        _ = today
        collected: dict[str, Event] = {}
        for url in self.urls:
            try:
                html_text = fetch_https_text(url)
                for ev in parse_challengermode_html(html_text):
                    collected.setdefault(ev.id, ev)
            except Exception:  # noqa: BLE001
                continue
        # Supplement with open Gaming & Game-Jam competitions from Devpost's Gaming feed
        try:
            gaming_json = fetch_https_json(
                DEVPOST_API_URL,
                params={"status[]": ["upcoming", "open"], "search": "game", "page": 1},
            )
            for ev in parse_devpost_events(gaming_json):
                ev.category = "esports"
                ev.source = "challengermode" if "challengermode" in ev.url else "devpost"
                collected.setdefault(ev.id, ev)
        except Exception:  # noqa: BLE001
            pass
        return list(collected.values())
