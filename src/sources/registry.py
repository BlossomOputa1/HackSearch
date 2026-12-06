"""Registry and fault-isolated parallel runner for all structured discovery sources."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from typing import Any

from src.config import Config
from src.models import Event
from src.pipeline.dates import compute_status
from src.pipeline.normalize import canonicalize_url, name_key
from src.pipeline.report import RunReport, SourceStat
from src.pipeline.rules import apply_rules_detailed
from src.sources.base import StructuredSource
from src.sources.challengermode import ChallengermodeSource
from src.sources.codeforces import CodeforcesSource
from src.sources.ctftime import CTFtimeSource
from src.sources.devpost import DevpostSource
from src.sources.mlh import MLHSource
from src.sources.opportunity_desk import OpportunityDeskSource
from src.sources.optional_feeds import KaggleSource, LumaSource
from src.sources.zindi import ZindiSource


def update_source_health_entry(
    source_health: dict[str, dict[str, Any]],
    source_name: str,
    fetched: int,
    today_iso: str,
    error: str | None = None,
) -> SourceStat:
    """Update persistent `source_health` telemetry and return a `SourceStat`."""
    prev = source_health.get(source_name, {})
    prev_zeros = int(prev.get("consecutive_zeros", 0))
    if fetched > 0 and error is None:
        zeros = 0
        last_ok = today_iso
    else:
        zeros = prev_zeros + 1
        last_ok = str(prev.get("last_ok") or "")
    source_health[source_name] = {
        "consecutive_zeros": zeros,
        "last_ok": last_ok,
        "last_run": today_iso,
        "last_fetched": fetched,
        "last_kept": 0,
        "last_error": error,
    }
    return SourceStat(name=source_name, fetched=fetched, consecutive_zeros=zeros, error=error)


def build_structured_sources(config: Config) -> list[StructuredSource]:
    """Instantiate all enabled structured source adapters."""
    sources: list[StructuredSource] = [
        CTFtimeSource(),
        DevpostSource(),
        MLHSource(),
        CodeforcesSource(),
        ZindiSource(),
        OpportunityDeskSource(),
        ChallengermodeSource(),
    ]
    if config.kaggle_username and config.kaggle_key:
        sources.append(KaggleSource(config.kaggle_username, config.kaggle_key))
    if config.luma_calendar_urls:
        sources.append(LumaSource(config.luma_calendar_urls))
    return sources


def _run_one_source(source: StructuredSource, today: date) -> tuple[str, list[Event], str | None]:
    try:
        items = source.fetch(today)
        return source.name, items, None
    except Exception as exc:  # noqa: BLE001 - per-source fault isolation (NFR Reliability)
        return source.name, [], f"{type(exc).__name__}: {exc}"


def collect_structured_events(
    config: Config,
    today: date,
    report: RunReport,
    source_health: dict[str, dict[str, Any]],
    logger: logging.Logger,
    sources: list[StructuredSource] | None = None,
) -> list[Event]:
    """Fetch all structured sources concurrently, apply deterministic rules, and deduplicate."""
    active_sources = build_structured_sources(config) if sources is None else sources
    if not active_sources:
        return []

    logger.info("Running %d structured discovery sources...", len(active_sources))
    raw_by_source: dict[str, tuple[list[Event], str | None]] = {}

    with ThreadPoolExecutor(max_workers=min(6, len(active_sources))) as pool:
        future_map = {pool.submit(_run_one_source, src, today): src.name for src in active_sources}
        for fut in as_completed(future_map):
            src_name, items, err = fut.result()
            raw_by_source[src_name] = (items, err)

    today_iso = today.isoformat()
    deduped: list[Event] = []
    seen_urls: set[str] = set()
    seen_names: set[str] = set()

    # Process in deterministic source order
    for src in active_sources:
        items, err = raw_by_source.get(src.name, ([], None))
        if err:
            logger.warning("Structured source '%s' failed: %s", src.name, err)
        else:
            logger.info("Structured source '%s' returned %d raw items.", src.name, len(items))

        stat = update_source_health_entry(source_health, src.name, len(items), today_iso, error=err)
        kept_rules, rejected = apply_rules_detailed(items, today=today, logger=logger)
        for ev, reason in rejected:
            report.record_drop(ev.name, ev.url, "rules", reason, src.name)

        kept_active: list[Event] = []
        for ev in kept_rules:
            status = compute_status(
                ev.start_date, ev.end_date, ev.deadline, today, config.closing_window_days
            )
            if status is None:
                report.record_drop(ev.name, ev.url, "dates", "missing verifiable date", src.name)
                continue
            if status == "expired":
                report.record_drop(ev.name, ev.url, "dates", "already expired", src.name)
                continue
            ev.status = status
            canon = canonicalize_url(ev.url) or ev.id
            nk = name_key(ev.name)
            if canon in seen_urls or (nk and nk in seen_names):
                continue
            seen_urls.add(canon)
            if nk:
                seen_names.add(nk)
            ev.id = canon
            kept_active.append(ev)
            deduped.append(ev)

        stat.kept = len(kept_active)
        if src.name in source_health:
            source_health[src.name]["last_kept"] = stat.kept
        report.sources.append(stat)

    logger.info("Structured discovery yielded %d active verified events.", len(deduped))
    return deduped
