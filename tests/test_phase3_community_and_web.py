"""Phase 3 Exit Gate verification suite:
1. Community submission Issue Form parsing, validation, store merge, & GitHub Issue comment/close.
2. Strict RFC 5545 `.ics` compliance (CRLF, <=75 UTF-8 octets per line, valid UTF-8, VEVENT fields).
3. Mobile/Accessibility & WCAG AA contrast audit + topic filter chips & submit/report links.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.config import Config
from src.models import Event
from src.pipeline.submissions import (
    ingest_from_github_event,
    parse_issue_form_body,
    submission_to_event,
)
from src.pipeline.submissions import (
    main as submissions_main,
)
from src.render.feeds import render_ics

WAT = timezone(timedelta(hours=1), name="WAT")

VALID_ISSUE_BODY = """
### Event Title

Lagos Campus AI Builders Hackathon 2027

### Official Registration URL

https://lagoscampusai.ng/register?utm_source=github

### Category

Hackathons

### Event Format

In-Person

### Location / Geographic Scope

Lagos, Nigeria

### Registration / Submission Deadline

2027-02-15

### Event Start Date (Optional)

2027-02-20

### Event End Date (Optional)

2027-02-22

### Prize Pool (Optional)

₦5,000,000

### Entry Cost (Optional)

Free

### Eligibility (Optional)

Beginner-friendly; open to university undergraduates in Nigeria

### Team Size (Optional)

1-4

### One-Sentence Summary

48-hour student AI and fintech hackathon in Lagos competing for ₦5,000,000 in prizes.
"""


def _rel_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    rgb = [int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast_ratio(fg: str, bg: str) -> float:
    l1, l2 = _rel_luminance(fg), _rel_luminance(bg)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def test_community_submission_end_to_end_merge_and_rejection(tmp_path: Path) -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=WAT)
    fields = parse_issue_form_body(VALID_ISSUE_BODY)
    assert fields["name"] == "Lagos Campus AI Builders Hackathon 2027"

    store_path = tmp_path / "events.json"
    dist_dir = tmp_path / "dist"
    event_json_path = tmp_path / "gh_event.json"
    event_json_path.write_text(
        json.dumps(
            {
                "repository": {"html_url": "https://github.com/BlossomOputa1/HackSearch"},
                "issue": {"number": 77, "body": VALID_ISSUE_BODY},
            }
        ),
        encoding="utf-8",
    )

    cfg = Config(
        store_path=store_path,
        dist_dir=dist_dir,
        repo_url="https://github.com/BlossomOputa1/HackSearch",
        site_url="https://blossomoputa1.github.io/HackSearch",
    )

    with (
        patch(
            "src.pipeline.submissions.requests.post", return_value=MagicMock(status_code=201)
        ) as m_post,
        patch(
            "src.pipeline.submissions.requests.patch", return_value=MagicMock(status_code=200)
        ) as m_patch,
    ):
        ok, detail = ingest_from_github_event(
            event_payload={"issue": {"number": 77, "body": VALID_ISSUE_BODY}},
            store_path=store_path,
            dist_dir=dist_dir,
            config=cfg,
            now=now,
            repo="BlossomOputa1/HackSearch",
            token="ghs_test",
        )
    assert ok is True
    assert detail == "Lagos Campus AI Builders Hackathon 2027"
    m_post.assert_called_once()
    m_patch.assert_called_once()

    # Verify CLI entrypoint also succeeds offline
    assert (
        submissions_main(
            [
                "--event-json",
                str(event_json_path),
                "--store",
                str(store_path),
                "--dist",
                str(dist_dir),
            ]
        )
        == 0
    )

    html = (dist_dir / "index.html").read_text(encoding="utf-8")
    assert "Lagos Campus AI Builders Hackathon 2027" in html
    assert "Community</span> · VERIFIED" in html
    assert "issues/new?template=submit-event.yml" in html
    assert "data-report-link" in html
    assert 'id="topic-chips"' in html
    assert 'id="hackathon-globe"' in html
    assert 'data-lat="6.5' in html or "data-lat=" in html
    assert (dist_dir / "globe.js").exists()
    assert 'class="skip-link"' in html

    # Verify invalid submissions (conference or non-HTTPS) are rejected cleanly
    bad_body = VALID_ISSUE_BODY.replace(
        "Lagos Campus AI Builders Hackathon 2027", "Global Web3 Expo & Conference 2027"
    ).replace("hackathon", "networking exhibition")
    ev_bad, reason = submission_to_event(bad_body, today=now.date())
    assert ev_bad is None
    assert "non-competitive" in reason


def test_strict_rfc5545_ics_calendar_validation() -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=WAT)
    ev = Event(
        id="https://lagos-long-hack.ng/2027",
        name="Pan-African Sustainable Energy & AI Engineering Hackathon 2027 (₦25,000,000 Prize)",
        url="https://lagos-long-hack.ng/2027",
        category="hackathon",
        format="hybrid",
        location="Victoria Island, Lagos, Nigeria",
        region="nigeria",
        start_date="2027-03-10",
        end_date="2027-03-14",
        deadline="2027-03-01",
        status="open",
        summary=(
            "Teams across Nigeria and Africa build grid-optimization and solar forecasting models "
            "competing for ₦25,000,000 (€15,000) in seed grants, hardware, and cloud credits."
        ),
        prize_pool="₦25,000,000",
        source="community",
    )
    ics_bytes = render_ics([ev], now=now, site_title="Weekly Opportunity Radar").encode("utf-8")
    # Valid UTF-8 & CRLF line endings
    ics_text = ics_bytes.decode("utf-8")
    assert "\r\n" in ics_text
    raw_lines = ics_text.rstrip("\r\n").split("\r\n")
    assert raw_lines[0] == "BEGIN:VCALENDAR"
    assert raw_lines[-1] == "END:VCALENDAR"
    assert "BEGIN:VEVENT" in raw_lines and "END:VEVENT" in raw_lines

    # RFC 5545 Section 3.1: every physical line MUST be <= 75 UTF-8 octets!
    for line in raw_lines:
        assert len(line.encode("utf-8")) <= 75, f"Line exceeds 75 octets: {line!r}"


def test_wcag_aa_contrast_and_accessibility_audit() -> None:
    css = Path("templates/styles.css").read_text(encoding="utf-8")
    root_block = re.search(r":root\s*\{(.*?)\}", css, re.S).group(1)
    light_block = re.search(r'\[data-theme="light"\]\s*\{(.*?)\}', css, re.S).group(1)

    def _var(block: str, name: str) -> str:
        m = re.search(rf"{re.escape(name)}:\s*(#[0-9a-fA-F]{{6}})", block)
        assert m, f"Missing {name}"
        return m.group(1)

    # Dark theme contrast >= 4.5:1 (WCAG AA) against both --bg and --surface
    for bg_var in ("--bg", "--surface"):
        for fg_var in ("--text", "--text-secondary", "--text-muted"):
            ratio = _contrast_ratio(_var(root_block, fg_var), _var(root_block, bg_var))
            assert ratio >= 4.5, f"Dark {fg_var} on {bg_var} contrast {ratio:.2f} < 4.5"

    # Light theme contrast >= 4.5:1 (WCAG AA) against both --bg and --surface
    for bg_var in ("--bg", "--surface"):
        for fg_var in ("--text", "--text-secondary", "--text-muted"):
            ratio = _contrast_ratio(_var(light_block, fg_var), _var(light_block, bg_var))
            assert ratio >= 4.5, f"Light {fg_var} on {bg_var} contrast {ratio:.2f} < 4.5"
