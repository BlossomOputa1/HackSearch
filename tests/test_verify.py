"""Offline mocked tests for live verification (`verify.py`) and JSON parsing (`gemini.py`)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from src.config import Config
from src.models import Event
from src.pipeline.gemini import parse_json_response
from src.pipeline.verify import fetch_page_excerpt, verify_candidates
from src.sources.base import RawResult

WAT = timezone(timedelta(hours=1), name="WAT")


def test_parse_json_response_strips_markdown_fences() -> None:
    fenced = '```json\n{"verdicts": [{"index": 0, "is_active": true}]}\n```'
    assert parse_json_response(fenced)["verdicts"][0]["is_active"] is True


def test_fetch_page_excerpt_enforces_https_and_redirect_https() -> None:
    status, msg = fetch_page_excerpt("http://insecure.example.com/hack")
    assert status == 0 and "non-HTTPS" in msg

    fake_resp = MagicMock()
    fake_resp.url = "http://downgraded.example.com/hack"
    fake_resp.status_code = 200
    with patch("src.pipeline.verify.requests.get", return_value=fake_resp):
        status2, msg2 = fetch_page_excerpt("https://secure.example.com/hack")
    assert status2 == 0 and "redirected to non-HTTPS" in msg2
    fake_resp.close.assert_called_once()


def test_verify_candidates_filters_404_closed_and_applies_verdicts() -> None:
    raw = RawResult("q", "hackathon", "Title", "https://a.example.com", "Snippet", "ddgs")
    assert raw.source == "ddgs"

    c_dead = Event(
        id="https://dead.example.com",
        name="Dead",
        url="https://dead.example.com",
        category="hackathon",
    )
    c_closed = Event(
        id="https://closed.example.com",
        name="Closed",
        url="https://closed.example.com",
        category="hackathon",
    )
    c_open = Event(
        id="https://open.example.com",
        name="Open Hack",
        url="https://open.example.com",
        category="hackathon",
    )

    excerpts = {
        "https://dead.example.com": (404, ""),
        "https://closed.example.com": (200, "Registration is now closed for this edition."),
        "https://open.example.com": (200, "Applications open until 2026-12-20! Prize: $5,000."),
    }
    verdict_payload = {
        "verdicts": [
            {
                "index": 2,
                "is_active": True,
                "start_date": "2026-12-22",
                "end_date": "2026-12-24",
                "registration_deadline": "2026-12-20",
                "prize_pool": "$5,000",
                "cost": "Free",
                "eligibility": "Students worldwide",
                "team_size": "1-4",
                "reason": "Open until Dec 20",
            }
        ]
    }

    with (
        patch("src.pipeline.verify.fetch_page_excerpt", side_effect=lambda u: excerpts[u]),
        patch("src.pipeline.verify.generate_json", return_value=verdict_payload),
    ):
        kept = verify_candidates(
            [c_dead, c_closed, c_open],
            config=Config(),
            now=datetime(2026, 12, 4, 10, 0, tzinfo=WAT),
            logger=logging.getLogger("test"),
        )

    assert len(kept) == 1
    assert kept[0].name == "Open Hack"
    assert kept[0].deadline == "2026-12-20"
    assert kept[0].prize_pool == "$5,000"
    assert "has-prize" in kept[0].tags
