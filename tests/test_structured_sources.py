"""Offline fixture unit tests for all Phase 2 structured source adapters, fault-isolated
registry orchestration, and Rich Event Card rendering (FR-3, FR-5, Phase 2 Exit Gates).
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from src.config import Config
from src.models import Event
from src.pipeline.report import RunReport
from src.render.site import build_static_site
from src.sources.challengermode import parse_challengermode_html
from src.sources.codeforces import parse_codeforces_events
from src.sources.ctftime import parse_ctftime_events
from src.sources.devpost import parse_devpost_events
from src.sources.http import fetch_https_json, fetch_https_text, strip_html
from src.sources.mlh import parse_mlh_html
from src.sources.opportunity_desk import parse_opportunity_rss
from src.sources.optional_feeds import parse_kaggle_events, parse_luma_html
from src.sources.registry import build_structured_sources, collect_structured_events
from src.sources.zindi import parse_zindi_events
from src.store.repository import EventStore

WAT = timezone(timedelta(hours=1), name="WAT")


def test_http_helpers_enforce_https_and_redirect_safety() -> None:
    assert strip_html("<b>$50,000</b> &amp; prizes") == "$50,000 & prizes"
    with pytest.raises(ValueError, match="non-HTTPS"):
        fetch_https_json("http://insecure.example.com/api")
    with pytest.raises(ValueError, match="non-HTTPS"):
        fetch_https_text("http://insecure.example.com/feed")

    bad_redirect = MagicMock(url="http://downgraded.example.com/api")
    with (
        patch("src.sources.http.requests.get", return_value=bad_redirect),
        pytest.raises(ValueError, match="redirected to non-HTTPS"),
    ):
        fetch_https_json("https://secure.example.com/api")


def test_tier1_parsers_ctftime_devpost_mlh_codeforces_zindi() -> None:
    # 1. CTFtime
    ctf_events = parse_ctftime_events(
        [
            {
                "title": "Lagos Open Jeopardy CTF 2027",
                "url": "http://insecure-team-site.example.org",
                "ctftime_url": "https://ctftime.org/event/3001",
                "start": "2027-01-15T12:00:00+00:00",
                "finish": "2027-01-17T12:00:00+00:00",
                "onsite": False,
                "location": "",
                "format": "Jeopardy",
                "restrictions": "Academic",
                "prizes": "<b>$5,000</b>",
                "description": "University cybersecurity CTF contest.",
            }
        ]
    )
    assert len(ctf_events) == 1
    assert ctf_events[0].url == "https://ctftime.org/event/3001"
    assert ctf_events[0].prize_pool == "$5,000"
    assert "cybersecurity" in ctf_events[0].tags

    # 2. Devpost (including HTML-wrapped prize & date range)
    devpost_events = parse_devpost_events(
        {
            "hackathons": [
                {
                    "title": "Pan-African GenAI Buildathon 2027",
                    "url": "https://panafricangenai.devpost.com/",
                    "open_state": "open",
                    "invite_only": False,
                    "displayed_location": {"location": "Online"},
                    "submission_period_dates": "Dec 01 - 28, 2026",
                    "prize_amount": "$<span data-currency-value>25,000</span>",
                    "organization_name": "Africa Builders",
                    "themes": [{"name": "Machine Learning/AI"}, {"name": "Beginner Friendly"}],
                },
                {"title": "Ended Hack", "url": "https://old.devpost.com", "open_state": "ended"},
            ]
        }
    )
    assert len(devpost_events) == 1
    assert devpost_events[0].start_date == "2026-12-01"
    assert devpost_events[0].deadline == "2026-12-28"
    assert devpost_events[0].prize_pool == "$25,000"
    assert "beginner-friendly" in devpost_events[0].tags

    # 3. MLH (both Inertia data-page JSON and HTML microdata)
    mlh_html = (
        '<div id="app" data-page="{&quot;props&quot;:{&quot;upcoming_events&quot;:['
        "{&quot;name&quot;:&quot;Global Hack Week AI 2027&quot;,"
        "&quot;url&quot;:&quot;https://ghw.mlh.io/ai&quot;,"
        "&quot;start_date&quot;:&quot;2027-01-10&quot;,&quot;end_date&quot;:&quot;2027-01-16&quot;,"
        "&quot;location&quot;:&quot;Everywhere, Worldwide&quot;,"
        '&quot;format_type&quot;:&quot;digital&quot;}]}}"></div>'
    )
    mlh_events = parse_mlh_html(mlh_html)
    assert len(mlh_events) == 1
    assert mlh_events[0].format == "online"
    assert mlh_events[0].team_size == "1-4"

    # 4. Codeforces
    future_ts = int(datetime(2027, 1, 20, 14, 35, tzinfo=UTC).timestamp())
    cf_events = parse_codeforces_events(
        {
            "status": "OK",
            "result": [
                {
                    "id": 2199,
                    "name": "Codeforces Round 1050 (Div. 2)",
                    "type": "CF",
                    "phase": "BEFORE",
                    "durationSeconds": 7200,
                    "startTimeSeconds": future_ts,
                },
                {
                    "id": 1000,
                    "name": "Past Round",
                    "phase": "FINISHED",
                    "startTimeSeconds": 1500000000,
                },
            ],
        }
    )
    assert len(cf_events) == 1
    assert cf_events[0].url == "https://codeforces.com/contests/2199"
    assert cf_events[0].start_date == "2027-01-20"

    # 5. Zindi
    zindi_events = parse_zindi_events(
        {
            "data": [
                {
                    "id": "nigeria-flood-prediction-2027",
                    "title": "Nigeria Flood Prediction Challenge 2027",
                    "subtitle": "Predict urban flood risk across Lagos and Port Harcourt.",
                    "kind": "competition",
                    "start_time": "2026-12-01T00:00:00Z",
                    "end_time": "2027-02-15T23:59:00Z",
                    "reward": "$12,000 USD",
                    "country": "Nigeria",
                }
            ]
        }
    )
    assert len(zindi_events) == 1
    assert zindi_events[0].prize_pool == "$12,000 USD"
    assert "data-science" in zindi_events[0].tags


def test_pitch_esports_kaggle_luma_parsers() -> None:
    rss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><item>'
        "<title>Africa Startup Pitch Competition 2027 ($50,000 Grant)</title>"
        "<link>https://opportunitydesk.org/2026/12/01/africa-startup-pitch-2027/</link>"
        "<description><![CDATA[<p>Free for African founders. Deadline: January 25, 2027.</p>]]>"
        "</description></item></channel></rss>"
    )
    od_events = parse_opportunity_rss(rss_xml)
    assert len(od_events) == 1
    assert od_events[0].category == "pitch"
    assert od_events[0].deadline == "2027-01-25"
    assert od_events[0].prize_pool == "$50,000"

    cm_html = """<script type="application/ld+json">
    {"@type":"SportsEvent","name":"Africa Open Valorant Cup 2027",
     "url":"https://www.challengermode.com/s/tournaments/abcdef123",
     "startDate":"2027-01-18T17:00:00Z","prizePool":"$2,500","lineupSize":5}
    </script>"""
    cm_events = parse_challengermode_html(cm_html)
    assert len(cm_events) == 1
    assert cm_events[0].category == "esports"
    assert cm_events[0].team_size == "5v5"

    kg_events = parse_kaggle_events(
        [
            {
                "title": "Global Medical Imaging Challenge 2027",
                "ref": "medical-imaging-2027",
                "enabledDate": "2026-12-01T00:00:00Z",
                "deadline": "2027-03-01T23:59:00Z",
                "reward": "$50,000",
                "maxTeamSize": 5,
                "description": "Segment 3D scans.",
            }
        ]
    )
    assert len(kg_events) == 1
    assert kg_events[0].team_size == "1-5"

    luma_html = """<script id="__NEXT_DATA__" type="application/json">
    {"props":{"pageProps":{"entries":[{"event":{"name":"Lagos Builders Hackathon 2027",
     "url":"lagos-builders-2027","start_at":"2027-01-22T09:00:00Z","end_at":"2027-01-24T18:00:00Z",
     "location_type":"offline","geo_address_info":{"city":"Lagos","country":"Nigeria"}}}]}}}
    </script>"""
    luma_events = parse_luma_html(luma_html)
    assert len(luma_events) == 1
    assert luma_events[0].location == "Lagos, Nigeria"


def test_registry_fault_isolation_and_phase2_exit_gates(tmp_path: Path) -> None:
    cfg = Config(kaggle_username="u", kaggle_key="k", luma_calendar_urls=("https://lu.ma/lagos",))
    built = build_structured_sources(cfg)
    assert len(built) == 9  # 7 default + Kaggle + Luma

    class BrokenSource:
        name = "broken-feed"

        def fetch(self, today: date) -> list[Event]:
            raise RuntimeError("HTTP 503 Service Unavailable")

    class HealthyMultiSource:
        name = "devpost"

        def fetch(self, today: date) -> list[Event]:
            return [
                Event(
                    id=f"https://hack{i}.devpost.com",
                    name=f"Global Builder Hackathon #{i} 2027",
                    url=f"https://hack{i}.devpost.com",
                    category="hackathon",
                    format="online",
                    location="Global (Online)",
                    start_date="2026-12-10",
                    end_date="2026-12-22",
                    deadline="2026-12-20",
                    summary="Open AI & Web3 hackathon.",
                    prize_pool="$10,000",
                    cost="Free",
                    eligibility="Open worldwide",
                    team_size="1-4",
                    source="devpost",
                )
                for i in range(1, 8)
            ]

    today = date(2026, 12, 4)
    report = RunReport(mode="discover", timestamp="2026-12-04T12:00:00+01:00")
    source_health: dict = {}

    # NFR Reliability: BrokenSource must NOT abort HealthyMultiSource!
    discovered = collect_structured_events(
        config=cfg,
        today=today,
        report=report,
        source_health=source_health,
        logger=logging.getLogger("test"),
        sources=[BrokenSource(), HealthyMultiSource()],
    )
    assert len(discovered) == 7  # >2x v1 baseline of 3 events!
    assert source_health["broken-feed"]["consecutive_zeros"] == 1
    assert source_health["devpost"]["consecutive_zeros"] == 0

    store = EventStore(tmp_path / "events.json")
    merged = store.merge([], discovered, today=today, report=report)
    assert (
        store.save(merged, updated_at="2026-12-04T12:00:00+01:00", source_health=source_health)
        is True
    )
    # Saving identical state returns False (no timestamp-only commit churn!)
    assert (
        store.save(merged, updated_at="2026-12-04T13:00:00+01:00", source_health=source_health)
        is False
    )

    dist = tmp_path / "dist"
    build_static_site(merged, now=datetime(2026, 12, 4, 12, 0, tzinfo=WAT), dist_dir=dist)
    html = (dist / "index.html").read_text(encoding="utf-8")

    # Phase 2 Exit Gate: every card displays source label and last-verified date + countdown + scope
    assert html.count('class="source-badge">Devpost</span> · VERIFIED 2026-12-04') == 7
    assert "16d left" in html
    assert "SCOPE · Global (Open worldwide)" in html
