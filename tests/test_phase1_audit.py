"""Phase 1 Exit Gate verification suite:
1. Zero expired events shown past 24 hours + date range & slash-date parsing.
2. 20-event realistic audit: 100% precision on region, category, directory/blog, & conference rules.
3. Run summary transparency report + deduplicated `[pipeline-health]` GitHub Issue lifecycle.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.main import main as cli_main
from src.models import Event
from src.pipeline.alerts import evaluate_health, sync_github_health_issue
from src.pipeline.alerts import main as alerts_main
from src.pipeline.dates import has_stale_edition_year, parse_flexible_date
from src.pipeline.report import RunReport, SourceStat
from src.store.repository import EventStore

FIXTURES = Path(__file__).parent / "fixtures"


def test_date_ranges_slash_dates_and_stale_edition_years() -> None:
    assert parse_flexible_date("2026/12/20") == date(2026, 12, 20)
    assert parse_flexible_date("Dec 10 - Dec 14, 2026", prefer_end_of_month=False) == date(
        2026, 12, 10
    )
    assert parse_flexible_date("Dec 10 - Dec 14, 2026", prefer_end_of_month=True) == date(
        2026, 12, 14
    )
    assert parse_flexible_date("10 - 14 January 2027", prefer_end_of_month=False) == date(
        2027, 1, 10
    )
    assert parse_flexible_date("10 - 14 January 2027", prefer_end_of_month=True) == date(
        2027, 1, 14
    )
    assert parse_flexible_date("2026-12-10 to 2026-12-18", prefer_end_of_month=True) == date(
        2026, 12, 18
    )

    today = date(2026, 12, 4)
    assert has_stale_edition_year("Lagos Smart City Hackathon 2024", today) is True
    assert has_stale_edition_year("Africa CTF 2025", today) is True
    assert has_stale_edition_year("WEMA Hackaholics 2026", today) is False
    assert has_stale_edition_year("Kigali Esports Cup 2027", today) is False


def test_phase1_twenty_event_audit_and_run_summary_transparency(tmp_path: Path) -> None:
    raw_items = json.loads((FIXTURES / "audit_20_events.json").read_text(encoding="utf-8"))
    assert len(raw_items) == 20

    expected_active_ids = {item["id"] for item in raw_items if item["expected_active"]}
    events = [Event.from_dict(item) for item in raw_items]

    today = date(2026, 12, 4)
    store = EventStore(tmp_path / "events.json")
    report = RunReport(mode="refresh", timestamp="2026-12-04T08:00:00+01:00")
    kept = store.refresh_statuses(events, today=today, report=report)
    active = [e for e in kept if e.is_active]

    # Exit Gate 1 & 2: exact 10/10 valid events active; 0 out-of-region, 0 conferences, 0 expired!
    assert {e.id for e in active} == expected_active_ids
    assert (
        len(report.dropped) == 9
    )  # 9 policy drops + 1 expired retained in store as status='expired'
    expired_retained = [e for e in kept if e.status == "expired"]
    assert len(expired_retained) == 1
    assert expired_retained[0].id == "https://expiredyesterday.org/ctf"

    # NFR Transparency: Markdown summary lists counts, source telemetry, and explicit drop reasons
    report.sources.append(SourceStat(name="web-search", fetched=20, kept=10))
    report.populate_counts(kept, today=today)
    summary_path = tmp_path / "step_summary.md"
    report.write_step_summary(summary_path)
    md = summary_path.read_text(encoding="utf-8")
    assert "`10` active" in md
    assert "TOKEN2049 Dubai 2027" in md
    assert "Africa Gaming Expo 2027" in md
    assert "generic directory index page" in md
    assert "blog/repost page" in md


def test_deduplicated_github_health_issue_lifecycle(tmp_path: Path) -> None:
    # 1. Evaluate health conditions
    crashed = evaluate_health(step_outcome="failure", report=None)
    assert not crashed.healthy and "failure" in crashed.reasons[0]

    broken_discover = evaluate_health(
        step_outcome="success",
        report={
            "mode": "discover",
            "active_count": 0,
            "sources": [
                {"name": "web-search", "fetched": 0, "consecutive_zeros": 2, "error": "timeout"}
            ],
        },
    )
    assert not broken_discover.healthy
    assert len(broken_discover.reasons) == 3

    healthy_refresh = evaluate_health(
        step_outcome="success",
        report={"mode": "refresh", "active_count": 0, "sources": []},
    )
    assert healthy_refresh.healthy

    # 2. Simulate Failure #1 (no existing open issue -> creates #42)
    get_empty = MagicMock(status_code=200, json=lambda: [])
    label_ok = MagicMock(status_code=200)
    post_created = MagicMock(status_code=201, json=lambda: {"number": 42})
    with (
        patch("src.pipeline.alerts.requests.get", side_effect=[get_empty, label_ok]),
        patch("src.pipeline.alerts.requests.post", return_value=post_created) as mock_post,
    ):
        action1 = sync_github_health_issue(
            broken_discover,
            repo="owner/hackSearch",
            token="tok",
            timestamp="2026-12-04T08:00:00+01:00",
        )
    assert action1 == "created:#42"
    assert mock_post.call_count == 1

    # 3. Simulate Failure #2 (issue #42 already open -> updates #42 instead of creating duplicate!)
    get_existing = MagicMock(
        status_code=200, json=lambda: [{"number": 42, "title": "[pipeline-health]"}]
    )
    patch_ok = MagicMock(status_code=200)
    comment_ok = MagicMock(status_code=201)
    with (
        patch("src.pipeline.alerts.requests.get", side_effect=[get_existing, label_ok]),
        patch("src.pipeline.alerts.requests.patch", return_value=patch_ok) as mock_patch,
        patch("src.pipeline.alerts.requests.post", return_value=comment_ok) as mock_comment,
    ):
        action2 = sync_github_health_issue(
            broken_discover,
            repo="owner/hackSearch",
            token="tok",
            timestamp="2026-12-04T12:00:00+01:00",
        )
    assert action2 == "updated:#42"
    mock_patch.assert_called_once()
    mock_comment.assert_called_once()

    # 4. Simulate Recovery (issue #42 open -> comments recovery and auto-closes #42!)
    with (
        patch("src.pipeline.alerts.requests.get", return_value=get_existing),
        patch("src.pipeline.alerts.requests.post", return_value=comment_ok),
        patch("src.pipeline.alerts.requests.patch", return_value=patch_ok) as mock_close,
    ):
        action3 = sync_github_health_issue(
            healthy_refresh,
            repo="owner/hackSearch",
            token="tok",
            timestamp="2026-12-05T06:00:00+01:00",
        )
    assert action3 == "closed:#42"
    assert mock_close.call_args.kwargs["json"] == {"state": "closed"}

    # 5. CLI smoke check on refresh report -> exit code 0 when healthy, 1 when failed
    report_file = tmp_path / "run_report.json"
    store_file = tmp_path / "events.json"
    dist_dir = tmp_path / "dist"
    store_file.write_text('{"version":"2.0","events":[]}', encoding="utf-8")
    assert (
        cli_main(
            [
                "--refresh",
                "--store",
                str(store_file),
                "--dist",
                str(dist_dir),
                "--report",
                str(report_file),
            ]
        )
        == 0
    )
    assert alerts_main(["--outcome", "success", "--report", str(report_file)]) == 0
    assert alerts_main(["--outcome", "failure", "--report", str(report_file)]) == 1
