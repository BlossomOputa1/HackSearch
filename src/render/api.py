"""Versioned static JSON API (`dist/api/v1/events.json` & `meta.json`) for mobile & web clients."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from src.models import CATEGORIES, CATEGORY_ORDER, Event
from src.render.geo import resolve_event_coords
from src.store.repository import is_new_event

API_VERSION = "1.0"
_SLUG_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def event_slug(ev: Event) -> str:
    """Return a stable, URL-safe slug unique to an event's canonical `id`."""
    base = _SLUG_NON_ALNUM.sub("-", (ev.name or "event").lower()).strip("-")[:48].rstrip("-")
    suffix = hashlib.sha1(ev.id.encode("utf-8")).hexdigest()[:6]
    return f"{base or 'event'}-{suffix}"


def serialize_event_v1(
    ev: Event,
    *,
    today: date,
    new_window_days: int = 7,
    source_label: str = "",
    region_label: str = "",
    countdown: str = "",
) -> dict[str, Any]:
    """Serialize a single Event into the public `api/v1` record shape."""
    lat, lon, pin_label = resolve_event_coords(ev)
    payload = ev.to_dict()
    payload.update(
        {
            "slug": event_slug(ev),
            "is_new": is_new_event(ev, today, new_window_days),
            "countdown": countdown,
            "category_label": ev.category_label,
            "category_short": ev.category_short,
            "format_label": ev.format_label,
            "status_label": ev.status_label,
            "source_label": source_label or ev.source.replace("-", " ").title(),
            "region_label": region_label or ev.region.title(),
            "geo": {"lat": lat, "lon": lon, "label": pin_label},
        }
    )
    return payload


def write_public_api(
    events: list[Event],
    *,
    now: datetime,
    dist_dir: Path,
    site_title: str = "HackSearch",
    site_url: str = "",
    new_window_days: int = 7,
    source_labels: dict[str, str] | None = None,
    region_labels: dict[str, str] | None = None,
    countdown_fn: Any = None,
    source_health: dict[str, dict[str, Any]] | None = None,
) -> Path:
    """Write `dist/api/v1/events.json` and `dist/api/v1/meta.json`."""
    api_dir = dist_dir / "api" / "v1"
    api_dir.mkdir(parents=True, exist_ok=True)
    today = now.date()
    generated_at = now.isoformat(timespec="seconds")
    src_map = source_labels or {}
    reg_map = region_labels or {}

    items = [
        serialize_event_v1(
            ev,
            today=today,
            new_window_days=new_window_days,
            source_label=src_map.get(ev.source, ""),
            region_label=reg_map.get(ev.region, ""),
            countdown=countdown_fn(ev, today) if countdown_fn else "",
        )
        for ev in events
    ]

    events_doc = {
        "api_version": API_VERSION,
        "generated_at": generated_at,
        "site_title": site_title,
        "site_url": site_url,
        "count": len(items),
        "events": items,
    }
    events_path = api_dir / "events.json"
    events_path.write_text(
        json.dumps(events_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    by_category = {key: 0 for key in CATEGORY_ORDER}
    by_region: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for ev in events:
        if ev.category in by_category:
            by_category[ev.category] += 1
        by_region[ev.region] = by_region.get(ev.region, 0) + 1
        by_status[ev.status] = by_status.get(ev.status, 0) + 1

    meta_doc = {
        "api_version": API_VERSION,
        "generated_at": generated_at,
        "site_title": site_title,
        "site_url": site_url,
        "active_count": len(items),
        "new_count": sum(1 for item in items if item["is_new"]),
        "categories": [
            {
                "key": key,
                "label": CATEGORIES[key][0],
                "short": CATEGORIES[key][1],
                "count": by_category[key],
            }
            for key in CATEGORY_ORDER
        ],
        "counts_by_region": by_region,
        "counts_by_status": by_status,
        "source_health": source_health or {},
        "endpoints": {
            "events": "api/v1/events.json",
            "meta": "api/v1/meta.json",
            "rss": "feed.xml",
            "ics": "calendar.ics",
        },
    }
    (api_dir / "meta.json").write_text(
        json.dumps(meta_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return events_path
