"""Unit tests for persistent `EventStore` merging, retention, and static site/feed rendering."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from src.config import Config
from src.models import Event
from src.render.site import build_static_site, render_plain_text
from src.store.repository import EventStore

WAT = timezone(timedelta(hours=1), name="WAT")


def _sample_event(
    url: str = "https://devpost.example.com/ai-hack",
    name: str = "Pan-African AI Hackathon",
    deadline: str = "2026-12-10",
    first_seen: str = "2026-12-02",
) -> Event:
    return Event(
        id=url,
        name=name,
        url=url,
        category="hackathon",
        format="online",
        location="Africa (Online)",
        region="africa",
        start_date="2026-12-12",
        end_date="2026-12-14",
        deadline=deadline,
        status="open",
        summary="Build AI tools for African communities.",
        prize_pool="$10,000",
        cost="Free",
        eligibility="Open worldwide",
        team_size="1-4",
        tags=["ai", "has-prize"],
        source="devpost",
        first_seen=first_seen,
        last_verified="2026-12-02",
    )


def test_store_persists_active_events_across_weak_discovery_runs(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.json")
    today = date(2026, 12, 4)
    ev1 = _sample_event()
    merged1 = store.merge(existing=[], discovered=[ev1], today=today)
    store.save(merged1, updated_at="2026-12-04T08:00:00+01:00")

    # Simulate a subsequent discovery run returning 0 new events: ev1 must survive!
    loaded = store.load()
    merged2 = store.merge(existing=loaded, discovered=[], today=today)
    assert len(merged2) == 1
    assert merged2[0].name == "Pan-African AI Hackathon"
    assert merged2[0].status == "closing_soon"
    assert merged2[0].first_seen == "2026-12-02"

    # Re-discovering same event updates metadata while preserving original first_seen
    updated = _sample_event(deadline="2026-12-25", first_seen="2026-12-04")
    updated.prize_pool = "$20,000"
    merged3 = store.merge(existing=merged2, discovered=[updated], today=today)
    assert len(merged3) == 1
    assert merged3[0].first_seen == "2026-12-02"
    assert merged3[0].prize_pool == "$20,000"
    assert merged3[0].status == "open"


def test_build_static_site_prerenders_cards_and_feeds(tmp_path: Path) -> None:
    now = datetime(2026, 12, 4, 9, 0, tzinfo=WAT)
    ev1 = _sample_event()
    ev2 = _sample_event(
        url="https://ctftime.example.org/lagos-ctf",
        name="Lagos Cyber CTF 2026",
        deadline="2026-12-06",
    )
    ev2.category = "coding"
    ev2.location = "Lagos, Nigeria"

    dist = tmp_path / "dist"
    build_static_site([ev1, ev2], now=now, dist_dir=dist, site_title="HackSearch")

    html = (dist / "index.html").read_text(encoding="utf-8")
    rss = (dist / "feed.xml").read_text(encoding="utf-8")
    ics = (dist / "calendar.ics").read_text(encoding="utf-8")

    # Cards & editorial animation hooks are pre-rendered in HTML & CSS
    assert "Pan-African AI Hackathon" in html
    assert "Lagos Cyber CTF 2026" in html
    assert "PRIZE · $10,000" in html
    assert "radar-ticker" in html
    css = (dist / "styles.css").read_text(encoding="utf-8")
    assert "prefers-reduced-motion: reduce" in css
    assert (dist / "app.js").exists()

    # RSS and iCal contain both active events
    assert '<rss version="2.0">' in rss
    assert "Pan-African AI Hackathon" in rss
    assert "BEGIN:VCALENDAR" in ics
    assert "SUMMARY:[Deadline] Pan-African AI Hackathon" in ics

    digest = render_plain_text([ev1, ev2], now=now)
    assert "Total Active Events: 2" in digest
    cfg = Config.from_env()
    assert cfg.closing_window_days >= 1


def test_build_static_site_writes_versioned_json_api_and_wordmark(tmp_path: Path) -> None:
    import json

    now = datetime(2026, 12, 4, 9, 0, tzinfo=WAT)
    ev1 = _sample_event()
    dist = tmp_path / "dist"
    health = {
        "devpost": {
            "consecutive_zeros": 0,
            "last_ok": "2026-12-04",
            "last_run": "2026-12-04",
            "last_fetched": 12,
            "last_kept": 5,
            "last_error": None,
        }
    }
    build_static_site(
        [ev1],
        now=now,
        dist_dir=dist,
        site_title="HackSearch",
        site_url="https://blossomoputa1.github.io/HackSearch/",
        source_health=health,
    )

    html = (dist / "index.html").read_text(encoding="utf-8")
    assert 'data-wordmark' in html
    assert '<span class="wm-sr">HackSearch</span>' in html

    events_doc = json.loads((dist / "api" / "v1" / "events.json").read_text(encoding="utf-8"))
    meta_doc = json.loads((dist / "api" / "v1" / "meta.json").read_text(encoding="utf-8"))

    assert events_doc["api_version"] == "1.0"
    assert events_doc["count"] == 1
    item = events_doc["events"][0]
    assert item["slug"].startswith("pan-african-ai-hackathon-")
    assert item["geo"]["label"]
    assert item["category_label"] == "Hackathons"

    assert meta_doc["active_count"] == 1
    assert meta_doc["source_health"]["devpost"]["last_kept"] == 5
    assert meta_doc["endpoints"]["events"] == "api/v1/events.json"
