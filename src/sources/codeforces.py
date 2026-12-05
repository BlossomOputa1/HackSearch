"""Codeforces official contest API adapter (`https://codeforces.com/api/contest.list`)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from src.models import Event
from src.pipeline.normalize import canonicalize_url, clean_optional, infer_tags
from src.sources.http import fetch_https_json

CODEFORCES_API_URL = "https://codeforces.com/api/contest.list"


def parse_codeforces_events(payload: Any) -> list[Event]:
    if not isinstance(payload, dict) or payload.get("status") != "OK":
        return []
    items = payload.get("result", [])
    if not isinstance(items, list):
        return []

    events: list[Event] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if str(item.get("phase") or "").upper() != "BEFORE":
            continue
        cid = item.get("id")
        name = clean_optional(item.get("name"), 160)
        start_ts = item.get("startTimeSeconds")
        duration_sec = int(item.get("durationSeconds") or 0)
        if not cid or not name or not isinstance(start_ts, int):
            continue

        start_dt = datetime.fromtimestamp(start_ts, tz=UTC)
        end_dt = datetime.fromtimestamp(start_ts + max(duration_sec, 0), tz=UTC)
        start_iso = start_dt.date().isoformat()
        end_iso = end_dt.date().isoformat()
        hours = round(duration_sec / 3600, 1) if duration_sec else 2.0
        ctype = str(item.get("type") or "CF")

        url = f"https://codeforces.com/contests/{cid}"
        canon = canonicalize_url(url)
        ev = Event(
            id=canon,
            name=name,
            url=url,
            category="coding",
            format="online",
            location="Global (Online)",
            region="global",
            start_date=start_iso,
            end_date=end_iso,
            deadline=start_iso,
            summary=f"Rated {ctype} competitive programming contest ({hours:g}h duration).",
            cost="Free",
            eligibility="Open worldwide",
            team_size="1" if ctype == "CF" else "1-3",
            source="codeforces",
        )
        ev.tags = infer_tags(ev)
        events.append(ev)
    return events


class CodeforcesSource:
    name = "codeforces"

    def fetch(self, today: date) -> list[Event]:
        _ = today
        data = fetch_https_json(CODEFORCES_API_URL, params={"gym": "false"})
        return parse_codeforces_events(data)
