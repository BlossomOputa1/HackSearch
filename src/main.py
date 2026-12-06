"""CLI entrypoint for HackSearch v2.0 (`--discover`, `--refresh`, `--dry-run`)."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.config import Config
from src.models import Event
from src.pipeline.alerts import evaluate_health
from src.pipeline.enrich import extract_candidates
from src.pipeline.normalize import canonicalize_url, name_key
from src.pipeline.report import RunReport
from src.pipeline.rules import apply_rules_detailed
from src.pipeline.verify import verify_candidates
from src.render.site import build_static_site, render_plain_text
from src.sources.registry import collect_structured_events, update_source_health_entry
from src.sources.search import collect_search_results
from src.store.repository import EventStore

WAT = timezone(timedelta(hours=1), name="WAT")


def configure_logging(level_name: str = "INFO") -> logging.Logger:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    for noisy in ("httpx", "httpcore", "urllib3", "primp", "ddgs", "rquest"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return logging.getLogger("hacksearch")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="hacksearch",
        description="HackSearch v2.0 static opportunity pipeline & site builder.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--discover",
        action="store_true",
        help="Run structured discovery + web-search fallback, merge into store, and build `dist/`.",
    )
    mode.add_argument(
        "--refresh",
        action="store_true",
        help="Recompute statuses from `data/events.json` offline and rebuild `dist/` (default).",
    )
    parser.add_argument(
        "--structured-only",
        action="store_true",
        help="During `--discover`, skip DDGS/Tavily + Gemini fallback (needs zero API keys).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview pipeline results without writing `data/events.json`.",
    )
    parser.add_argument(
        "--store",
        type=Path,
        default=None,
        help="Override path to `events.json` (defaults to STORE_PATH or `data/events.json`).",
    )
    parser.add_argument(
        "--dist",
        type=Path,
        default=None,
        help="Override output directory for static build (defaults to DIST_DIR or `dist`).",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=Path(".run_report.json"),
        help="Path to write JSON run telemetry for post-run alerting.",
    )
    parser.add_argument(
        "--summary-file",
        type=Path,
        default=None,
        help="Optional Markdown file path for run summary (defaults to $GITHUB_STEP_SUMMARY).",
    )
    parser.add_argument(
        "--save-preview",
        type=Path,
        default=None,
        help="Optional legacy alias: also copy rendered `index.html` to a single preview path.",
    )
    return parser.parse_args(argv)


def _collect_web_fallback(
    config: Config,
    now: datetime,
    already_seen_urls: set[str],
    already_seen_names: set[str],
    report: RunReport,
    source_health: dict[str, dict[str, Any]],
    logger: logging.Logger,
) -> list[Event]:
    """Run secondary DDGS/Tavily + Gemini enrichment for long-tail events."""
    today = now.date()
    search_err: str | None = None
    try:
        raw_results = collect_search_results(config, today=today, logger=logger)
    except Exception as exc:  # noqa: BLE001 - fault boundary
        logger.error("Web search fallback failed: %s", exc)
        raw_results = []
        search_err = str(exc)

    stat = update_source_health_entry(
        source_health, "web-search", len(raw_results), today.isoformat(), error=search_err
    )
    report.sources.append(stat)

    novel_results = [r for r in raw_results if canonicalize_url(r.url) not in already_seen_urls]
    if not novel_results:
        return []

    candidates = extract_candidates(novel_results, config=config, now=now, logger=logger)
    candidates = [c for c in candidates if name_key(c.name) not in already_seen_names]
    candidates, rejected_pre = apply_rules_detailed(candidates, today=today, logger=logger)
    for ev, reason in rejected_pre:
        report.record_drop(ev.name, ev.url, "rules", reason, ev.source)

    verified = verify_candidates(candidates, config=config, now=now, logger=logger, report=report)
    verified, rejected_post = apply_rules_detailed(verified, today=today, logger=logger)
    for ev, reason in rejected_post:
        report.record_drop(ev.name, ev.url, "rules", reason, ev.source)

    stat.kept = len(verified)
    if "web-search" in source_health:
        source_health["web-search"]["last_kept"] = stat.kept
    return verified


def run_discovery(
    config: Config,
    store: EventStore,
    now: datetime,
    report: RunReport,
    source_health: dict[str, dict[str, Any]],
    logger: logging.Logger,
    structured_only: bool = False,
) -> list[Event]:
    today = now.date()
    existing = store.load(logger=logger)

    # 1. Primary: structured public APIs & feeds (no LLM tokens needed)
    discovered = collect_structured_events(
        config=config,
        today=today,
        report=report,
        source_health=source_health,
        logger=logger,
    )

    # 2. Secondary: long-tail web search + Gemini enrichment
    use_web = config.enable_web_search and not structured_only
    if use_web:
        if not config.gemini_api_key:
            if not discovered:
                config.validate_for_web_search()
            logger.info("GEMINI_API_KEY not set; using structured sources only.")
        else:
            seen_urls = {e.id for e in discovered} | {e.id for e in existing if e.is_active}
            seen_names = {name_key(e.name) for e in discovered}
            discovered.extend(
                _collect_web_fallback(
                    config, now, seen_urls, seen_names, report, source_health, logger
                )
            )

    if not discovered:
        logger.warning(
            "Discovery yielded 0 new events; preserving %d existing store records.", len(existing)
        )
        return store.refresh_statuses(
            existing,
            today=today,
            closing_window_days=config.closing_window_days,
            retention_days=config.retention_days,
            logger=logger,
            report=report,
        )

    return store.merge(
        existing=existing,
        discovered=discovered,
        today=today,
        closing_window_days=config.closing_window_days,
        retention_days=config.retention_days,
        logger=logger,
        report=report,
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = Config.from_env()
    logger = configure_logging(config.log_level)

    store_path = args.store or config.store_path
    dist_dir = args.dist or config.dist_dir
    store = EventStore(store_path)
    now = datetime.now(tz=WAT)
    now_iso = now.isoformat(timespec="seconds")
    mode_label = "discover" if args.discover else "refresh"
    report = RunReport(mode=mode_label, timestamp=now_iso)
    source_health = store.load_source_health(logger=logger)

    logger.info(
        "=== HackSearch v2.0 (%s, dry_run=%s, store=%s, dist=%s) ===",
        mode_label,
        args.dry_run,
        store_path,
        dist_dir,
    )

    try:
        if args.discover:
            events = run_discovery(
                config,
                store,
                now,
                report,
                source_health,
                logger,
                structured_only=args.structured_only,
            )
        else:
            existing = store.load(logger=logger)
            events = store.refresh_statuses(
                existing,
                today=now.date(),
                closing_window_days=config.closing_window_days,
                retention_days=config.retention_days,
                logger=logger,
                report=report,
            )
    except ValueError as exc:
        logger.error("Configuration error: %s", exc)
        report.healthy = False
        report.health_reasons.append(str(exc))
        report.save_json(args.report)
        report.write_step_summary(args.summary_file)
        return 1

    report.populate_counts(events, today=now.date(), new_window_days=config.new_window_days)
    health = evaluate_health(step_outcome="success", report=report.to_dict())
    report.healthy = health.healthy
    report.health_reasons = list(health.reasons)
    report.save_json(args.report)
    report.write_step_summary(args.summary_file)

    build_static_site(
        events=events,
        now=now,
        dist_dir=dist_dir,
        site_title=config.site_title,
        site_url=config.site_url,
        repo_url=config.repo_url,
        new_window_days=config.new_window_days,
        source_health=source_health,
        logger=logger,
    )

    if args.save_preview:
        args.save_preview.write_text(
            (dist_dir / "index.html").read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    if args.dry_run:
        print("\n" + render_plain_text(events, now, config.new_window_days) + "\n")
        logger.info("Dry run complete; %s was not modified.", store_path)
        return 0

    changed = store.save(events, updated_at=now_iso, source_health=source_health)
    logger.info(
        "Store %s (%d total, %d active, %d dropped) at %s.",
        "updated" if changed else "unchanged",
        len(events),
        report.active_count,
        len(report.dropped),
        store_path,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
