"""Gemini structured extraction: raw search snippets -> candidate Events."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from src.config import Config
from src.models import CATEGORY_ORDER, Event
from src.pipeline.gemini import generate_json
from src.pipeline.normalize import candidates_from_payload, canonicalize_url
from src.pipeline.untrusted import UNTRUSTED_NOTICE, sanitize_untrusted
from src.sources.base import RawResult

_STR = {"type": "string"}

EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": _STR,
                    "category": {"type": "string", "enum": list(CATEGORY_ORDER)},
                    "start_date": {**_STR, "description": "ISO YYYY-MM-DD if known, else ''."},
                    "end_date": {**_STR, "description": "ISO YYYY-MM-DD if known, else ''."},
                    "registration_deadline": {
                        **_STR,
                        "description": "ISO YYYY-MM-DD if known, else ''.",
                    },
                    "event_format": {"type": "string", "enum": ["online", "in-person", "hybrid"]},
                    "location": {
                        **_STR,
                        "description": "e.g. 'Global (Online)', 'Lagos, Nigeria'.",
                    },
                    "url": {**_STR, "description": "Copied verbatim from the input results."},
                    "summary": {
                        **_STR,
                        "description": "One factual sentence: theme, prizes or eligibility.",
                    },
                    "prize_pool": {**_STR, "description": "Stated prize pool, else ''."},
                    "cost": {**_STR, "description": "Entry fee ('Free' if stated free), else ''."},
                    "eligibility": {
                        **_STR,
                        "description": "Who may enter (students, countries), else ''.",
                    },
                    "team_size": {**_STR, "description": "e.g. '1-4', else ''."},
                },
                "required": [
                    "name",
                    "category",
                    "start_date",
                    "end_date",
                    "registration_deadline",
                    "event_format",
                    "location",
                    "url",
                    "summary",
                    "prize_pool",
                    "cost",
                    "eligibility",
                    "team_size",
                ],
            },
        }
    },
    "required": ["events"],
}


def build_prompts(
    raw_results: list[RawResult], now: datetime, max_per_category: int
) -> tuple[str, str]:
    today = now.strftime("%Y-%m-%d")
    system = (
        "You extract competitive opportunities (hackathons; coding/CTF/data-science competitions; "
        "esports tournaments; startup pitch competitions and demo days) from web search results "
        "and return JSON matching the schema.\n"
        f"Today is {today}. Rules:\n"
        "1. Exclude events whose deadline or end date has passed, recaps of finished events, "
        "generic directory homepages, and spam.\n"
        "2. Exclude conferences, expos, summits, meetups, webinars and workshops unless the "
        "result clearly describes a competition with entries/submissions.\n"
        "3. Only use URLs present verbatim in the input. Never invent dates, prizes or URLs; "
        "leave unknown fields as ''.\n"
        f"4. Deduplicate; return at most {max_per_category} events per category.\n\n"
        f"{UNTRUSTED_NOTICE}"
    )
    snippets = [
        {
            "category_hint": r.category_hint,
            "title": sanitize_untrusted(r.title, 220),
            "url": r.url,
            "snippet": sanitize_untrusted(r.snippet, 500),
        }
        for r in raw_results
    ]
    prompt = (
        f"Reference date: {today}\n"
        f"Analyze these {len(snippets)} search results and return only qualifying events.\n\n"
        f"RESULTS (JSON):\n{json.dumps(snippets, ensure_ascii=False)}"
    )
    return system, prompt


def extract_candidates(
    raw_results: list[RawResult],
    config: Config,
    now: datetime,
    logger: logging.Logger,
) -> list[Event]:
    if not raw_results:
        logger.warning("No raw search results to analyze; skipping extraction.")
        return []
    system, prompt = build_prompts(raw_results, now, config.max_events_per_category)
    payload = generate_json(config, system, prompt, EXTRACTION_SCHEMA, logger)
    if payload is None:
        logger.error("All Gemini extraction attempts failed.")
        return []
    allowed = {canonicalize_url(r.url) for r in raw_results}
    events = candidates_from_payload(payload, allowed_urls=allowed, source="web-search")
    logger.info("Extracted %d grounded candidate events.", len(events))
    return events
