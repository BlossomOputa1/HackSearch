"""Live verification: fetch each candidate page (HTTPS only) and confirm it is still open."""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import TYPE_CHECKING, Any

import requests

if TYPE_CHECKING:
    from src.pipeline.report import RunReport

from src.config import Config
from src.models import Event
from src.pipeline.dates import to_iso
from src.pipeline.gemini import generate_json
from src.pipeline.normalize import clean_optional, infer_tags
from src.pipeline.rules import is_https
from src.pipeline.untrusted import (
    UNTRUSTED_NOTICE,
    closed_signal,
    extract_visible_text,
    sanitize_untrusted,
)

_STR = {"type": "string"}
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; HackSearchBot/2.0; +https://github.com/)",
    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
MAX_PAGE_BYTES = 140_000

VERIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "is_active": {"type": "boolean"},
                    "start_date": _STR,
                    "end_date": _STR,
                    "registration_deadline": _STR,
                    "prize_pool": _STR,
                    "cost": _STR,
                    "eligibility": _STR,
                    "team_size": _STR,
                    "reason": _STR,
                },
                "required": [
                    "index",
                    "is_active",
                    "start_date",
                    "end_date",
                    "registration_deadline",
                    "prize_pool",
                    "cost",
                    "eligibility",
                    "team_size",
                    "reason",
                ],
            },
        }
    },
    "required": ["verdicts"],
}


def fetch_page_excerpt(url: str, timeout: int = 9) -> tuple[int, str]:
    """Return (http_status, visible_text). Non-HTTPS URLs/redirects return (0, reason)."""
    if not is_https(url):
        return 0, "REJECTED: non-HTTPS URL"
    try:
        resp = requests.get(
            url, headers=_HEADERS, timeout=timeout, allow_redirects=True, stream=True
        )
    except requests.RequestException as exc:
        return 0, f"FETCH_ERROR: {exc}"
    try:
        if not is_https(resp.url):
            return 0, "REJECTED: redirected to non-HTTPS URL"
        if resp.status_code in {404, 410}:
            return resp.status_code, ""
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=16384):
            chunks.append(chunk)
            total += len(chunk)
            if total >= MAX_PAGE_BYTES:
                break
        text = b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")
        return resp.status_code, extract_visible_text(text)
    finally:
        resp.close()


def _apply_verdict(event: Event, verdict: dict[str, Any]) -> None:
    for attr, key, end_of_month in (
        ("start_date", "start_date", False),
        ("end_date", "end_date", True),
        ("deadline", "registration_deadline", True),
    ):
        value = to_iso(verdict.get(key), prefer_end_of_month=end_of_month)
        if value:
            setattr(event, attr, value)
    for attr in ("prize_pool", "cost", "eligibility", "team_size"):
        value = clean_optional(verdict.get(attr))
        if value:
            setattr(event, attr, value)
    event.tags = infer_tags(event)


def verify_candidates(
    candidates: list[Event],
    config: Config,
    now: datetime,
    logger: logging.Logger,
    report: RunReport | None = None,
) -> list[Event]:
    if not candidates:
        return []
    logger.info("Fetching live pages for %d candidates...", len(candidates))
    with ThreadPoolExecutor(max_workers=6) as pool:
        pages = list(pool.map(lambda ev: fetch_page_excerpt(ev.url), candidates))

    to_verify: list[dict[str, Any]] = []
    for idx, (event, (status, excerpt)) in enumerate(zip(candidates, pages, strict=True)):
        if status in {404, 410}:
            reason = f"dead link (HTTP {status})"
            logger.info("Dropped %s: %s", reason, event.name)
            if report:
                report.record_drop(event.name, event.url, "verify", reason, event.source)
            continue
        if excerpt.startswith("REJECTED"):
            logger.info("Dropped %s: %s", event.name, excerpt)
            if report:
                report.record_drop(event.name, event.url, "verify", excerpt, event.source)
            continue
        hit = closed_signal(excerpt)
        if hit:
            reason = f"closed signal on live page ('{hit}')"
            logger.info("Dropped %s: %s", reason, event.name)
            if report:
                report.record_drop(event.name, event.url, "verify", reason, event.source)
            continue
        to_verify.append(
            {
                "index": idx,
                "name": event.name,
                "initial_start": event.start_date or "",
                "initial_end": event.end_date or "",
                "initial_deadline": event.deadline or "",
                "http_status": status,
                "live_page_excerpt": sanitize_untrusted(excerpt, 1200),
            }
        )
    if not to_verify:
        return []

    today = now.strftime("%Y-%m-%d")
    system = (
        f"You are a strict fact-checker for an event directory. Today is {today}.\n"
        "For each candidate decide from `live_page_excerpt` whether it is active or upcoming now:\n"
        "- is_active=false if ended, registration/submissions closed, winners announced, a past "
        "edition, or a generic page with no concrete upcoming edition.\n"
        f"- is_active=false if there is no verifiable date on or after {today}.\n"
        "- If http_status is 403 or 0, is_active=true only when the initial dates already contain "
        f"a date on or after {today}.\n"
        "- Extract ISO YYYY-MM-DD dates plus prize pool, entry cost, eligibility and team size "
        "when stated; otherwise ''.\n\n"
        f"{UNTRUSTED_NOTICE}"
    )
    prompt = f"Today: {today}\nCandidates:\n{json.dumps(to_verify, ensure_ascii=False)}"
    payload = generate_json(config, system, prompt, VERIFY_SCHEMA, logger, timeout_ms=45_000)
    if payload is None:
        logger.warning("Live verification unavailable; keeping fetched candidates for date rules.")
        return [candidates[item["index"]] for item in to_verify]

    verdicts = {
        int(v["index"]): v
        for v in payload.get("verdicts", [])
        if isinstance(v, dict) and isinstance(v.get("index"), int)
    }
    verified: list[Event] = []
    for item in to_verify:
        event = candidates[item["index"]]
        verdict = verdicts.get(item["index"])
        if not verdict or not verdict.get("is_active"):
            reason = str((verdict or {}).get("reason") or "rejected by live verifier")
            logger.info("Verifier rejected '%s': %s", event.name, reason)
            if report:
                report.record_drop(event.name, event.url, "verify", reason, event.source)
            continue
        _apply_verdict(event, verdict)
        verified.append(event)
    logger.info("Verifier confirmed %d/%d candidates.", len(verified), len(candidates))
    return verified
