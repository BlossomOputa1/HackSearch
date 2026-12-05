"""Persistent JSON event store (`data/events.json`) with atomic writes and status refresh."""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.models import CATEGORY_ORDER, STATUS_PRIORITY, Event
from src.pipeline.dates import compute_status, parse_flexible_date
from src.pipeline.normalize import canonicalize_url, infer_tags, name_key
from src.pipeline.rules import evaluate

if TYPE_CHECKING:
    from src.pipeline.report import RunReport


def is_new_event(event: Event, today: date, new_window_days: int = 7) -> bool:
    """True when `first_seen` falls within `[today - new_window_days, today]`."""
    seen = parse_flexible_date(event.first_seen)
    if seen is None:
        return True
    delta = (today - seen).days
    return 0 <= delta <= new_window_days


def sort_events(events: list[Event], today: date, new_window_days: int = 7) -> list[Event]:
    """Sort by category order -> new first -> status urgency -> name."""
    cat_index = {cat: idx for idx, cat in enumerate(CATEGORY_ORDER)}
    return sorted(
        events,
        key=lambda e: (
            cat_index.get(e.category, 99),
            0 if is_new_event(e, today, new_window_days) else 1,
            STATUS_PRIORITY.get(e.status, 99),
            e.name.lower(),
        ),
    )


def _merge_record(existing: Event, incoming: Event, today_iso: str) -> Event:
    """Merge freshly discovered fields onto an existing Event, preserving `first_seen`."""
    return Event(
        id=existing.id,
        name=incoming.name or existing.name,
        url=incoming.url or existing.url,
        category=incoming.category or existing.category,
        format=incoming.format or existing.format,
        location=incoming.location or existing.location,
        region=incoming.region or existing.region,
        start_date=incoming.start_date or existing.start_date,
        end_date=incoming.end_date or existing.end_date,
        deadline=incoming.deadline or existing.deadline,
        status=incoming.status or existing.status,
        summary=incoming.summary or existing.summary,
        prize_pool=incoming.prize_pool or existing.prize_pool,
        cost=incoming.cost or existing.cost,
        eligibility=incoming.eligibility or existing.eligibility,
        team_size=incoming.team_size or existing.team_size,
        tags=sorted(set(existing.tags) | set(incoming.tags)),
        source=incoming.source or existing.source,
        first_seen=existing.first_seen or today_iso,
        last_verified=today_iso,
    )


class EventStore:
    """Loads, merges, refreshes, and atomically persists `data/events.json`."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _read_raw(self, logger: logging.Logger | None = None) -> Any:
        if not self.path.exists():
            return None
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            if logger:
                logger.warning("Could not read %s (%s); starting empty.", self.path, exc)
            return None

    def load(self, logger: logging.Logger | None = None) -> list[Event]:
        raw = self._read_raw(logger=logger)
        if raw is None:
            return []
        items = raw.get("events", []) if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return []
        return [Event.from_dict(entry) for entry in items if isinstance(entry, dict)]

    def load_source_health(self, logger: logging.Logger | None = None) -> dict[str, dict[str, Any]]:
        raw = self._read_raw(logger=logger)
        if isinstance(raw, dict) and isinstance(raw.get("source_health"), dict):
            return dict(raw["source_health"])
        return {}

    def save(
        self,
        events: list[Event],
        updated_at: str = "",
        source_health: dict[str, dict[str, Any]] | None = None,
    ) -> bool:
        """Atomically persist store; returns False without touching disk if content is unchanged."""
        existing_raw = self._read_raw()
        existing_health = (
            dict(existing_raw["source_health"])
            if source_health is None
            and isinstance(existing_raw, dict)
            and isinstance(existing_raw.get("source_health"), dict)
            else (source_health or {})
        )
        ordered = [e.to_dict() for e in sorted(events, key=lambda e: e.id)]
        if (
            isinstance(existing_raw, dict)
            and existing_raw.get("events") == ordered
            and existing_raw.get("source_health", {}) == existing_health
        ):
            return False

        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "version": "2.0",
            "updated_at": updated_at,
            "source_health": existing_health,
            "events": ordered,
        }
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.path)
        return True

    def refresh_statuses(
        self,
        events: list[Event],
        today: date,
        closing_window_days: int = 7,
        retention_days: int = 90,
        logger: logging.Logger | None = None,
        report: RunReport | None = None,
    ) -> list[Event]:
        """Recompute statuses, enforce deterministic rules, and prune ancient expired items."""
        cutoff = today - timedelta(days=retention_days)
        kept: list[Event] = []
        for ev in events:
            rule = evaluate(ev, today=today)
            if not rule.accepted:
                if logger:
                    logger.info("Store dropped out-of-policy '%s': %s", ev.name, rule.reason)
                if report:
                    report.record_drop(ev.name, ev.url, "rules", rule.reason, ev.source)
                continue
            ev.region = rule.region or ev.region
            status = compute_status(
                ev.start_date, ev.end_date, ev.deadline, today, window_days=closing_window_days
            )
            if status is None:
                if logger:
                    logger.info("Store dropped undated '%s'.", ev.name)
                if report:
                    report.record_drop(
                        ev.name, ev.url, "dates", "missing verifiable start/end/deadline", ev.source
                    )
                continue
            ev.status = status
            ev.tags = infer_tags(ev)
            last_seen = parse_flexible_date(ev.last_verified) or parse_flexible_date(ev.first_seen)
            if ev.status == "expired" and last_seen is not None and last_seen < cutoff:
                continue
            kept.append(ev)
        return kept

    def merge(
        self,
        existing: list[Event],
        discovered: list[Event],
        today: date,
        closing_window_days: int = 7,
        retention_days: int = 90,
        logger: logging.Logger | None = None,
        report: RunReport | None = None,
    ) -> list[Event]:
        """Merge newly discovered events into existing store without losing prior active events."""
        today_iso = today.isoformat()
        by_id: dict[str, Event] = {}
        by_name: dict[str, str] = {}

        for ev in existing:
            canon = canonicalize_url(ev.url) or ev.id
            ev.id = canon
            by_id[canon] = ev
            nk = name_key(ev.name)
            if nk:
                by_name[nk] = canon

        for inc in discovered:
            canon = canonicalize_url(inc.url) or inc.id
            if not canon:
                continue
            inc.id = canon
            nk = name_key(inc.name)
            target_id = canon if canon in by_id else by_name.get(nk, "")
            if target_id and target_id in by_id:
                by_id[target_id] = _merge_record(by_id[target_id], inc, today_iso)
            else:
                inc.first_seen = inc.first_seen or today_iso
                inc.last_verified = today_iso
                by_id[canon] = inc
                if nk:
                    by_name[nk] = canon

        return self.refresh_statuses(
            list(by_id.values()),
            today=today,
            closing_window_days=closing_window_days,
            retention_days=retention_days,
            logger=logger,
            report=report,
        )
