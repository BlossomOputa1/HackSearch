"""Unit tests for deterministic date parsing and status transitions."""

from __future__ import annotations

from datetime import date

from src.pipeline.dates import compute_status, days_until, parse_flexible_date, to_iso


def test_parse_iso_and_timestamps() -> None:
    assert parse_flexible_date("2026-12-20") == date(2026, 12, 20)
    assert parse_flexible_date("2026-12-20T23:59:00Z") == date(2026, 12, 20)
    assert parse_flexible_date(date(2026, 12, 5)) == date(2026, 12, 5)


def test_parse_human_dates_and_ordinals() -> None:
    assert parse_flexible_date("Nov 30, 2026") == date(2026, 11, 30)
    assert parse_flexible_date("28th December 2026") == date(2026, 12, 28)
    assert parse_flexible_date("1st Jan. 2027") == date(2027, 1, 1)


def test_parse_month_year_start_vs_end() -> None:
    assert parse_flexible_date("February 2027", prefer_end_of_month=False) == date(2027, 2, 1)
    assert parse_flexible_date("February 2027", prefer_end_of_month=True) == date(2027, 2, 28)
    assert to_iso("TBA") is None
    assert parse_flexible_date(None) is None
    assert parse_flexible_date("not-a-date") is None


def test_compute_status_transitions() -> None:
    today = date(2026, 12, 4)
    assert compute_status(None, None, None, today) is None
    assert compute_status(None, "2026-11-30", "2026-11-30", today) == "expired"
    assert compute_status("2026-11-20", None, None, today) == "expired"
    assert compute_status("2026-12-20", "2026-12-22", "2026-12-08", today) == "closing_soon"
    assert compute_status("2026-12-01", "2026-12-20", None, today) == "ongoing"
    # Starts soon but closes later -> NOT closing soon (regression: Green Rising, Dec 2026)
    assert compute_status("2026-12-09", "2026-12-20", None, today) == "open"
    assert compute_status("2026-12-09", "2027-02-14", "2027-02-14", today) == "open"
    # Start-only events: kickoff is the effective cutoff
    assert compute_status("2026-12-09", None, None, today) == "closing_soon"
    assert compute_status("2027-02-10", "2027-02-12", "2027-02-01", today) == "open"
    assert days_until("2026-12-10", today) == 6
    assert days_until("TBA", today) is None
