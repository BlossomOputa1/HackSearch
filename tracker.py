#!/usr/bin/env python3
"""
Weekly Tech, Gaming & Startup Event Tracker Bot.

Searches the web for upcoming and ongoing opportunities across four categories
(Hackathons, Coding & Computer Competitions, Gaming & Esports Tournaments, and
Startup Pitching Events & Demo Days), prioritizing global/online international
events plus Nigeria and Africa regional/in-person opportunities.

Uses:
  - ddgs (DuckDuckGo Search) with polite rate-limit delays & optional Tavily API fallback
  - Google GenAI SDK (`google-genai`) Interactions API with `gemini-3.8-flash`
    (falling back to `gemini-3.5-flash-lite`) for structured extraction & filtering
  - Lightweight `seen_events.json` history for `[NEW]` vs `[STILL OPEN]` tagging
  - Static interactive dashboard (`index.html`) auto-published weekly via GitHub Pages
"""

from __future__ import annotations

import argparse
import calendar
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import html
import json
import logging
import os
from pathlib import Path
import random
import re
import sys
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from ddgs import DDGS
from dotenv import load_dotenv
from google import genai
import requests

# ---------------------------------------------------------------------------
# Constants & Canonical Categories
# ---------------------------------------------------------------------------

WAT = timezone(timedelta(hours=1), name="WAT")

CATEGORIES: tuple[str, ...] = (
    "Hackathons",
    "Coding & Computer Competitions",
    "Gaming & Esports Tournaments",
    "Startup Pitching Events & Demo Days",
)

CATEGORY_EMOJI: dict[str, str] = {
    "Hackathons": "🛠️",
    "Coding & Computer Competitions": "💻",
    "Gaming & Esports Tournaments": "🎮",
    "Startup Pitching Events & Demo Days": "🚀",
}

VALID_STATUSES: tuple[str, ...] = ("Closing Soon", "Ongoing", "Open")

STATUS_PRIORITY: dict[str, int] = {
    "Closing Soon": 0,
    "Ongoing": 1,
    "Open": 2,
}

TRACKING_QUERY_PARAMS: frozenset[str] = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "ref",
        "source",
    }
)

# JSON Schema enforced by Gemini Structured Outputs via the Interactions API
EVENT_DIGEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "events": {
            "type": "array",
            "description": "Deduplicated list of active, upcoming, or ongoing events.",
            "items": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Official, concise event title.",
                    },
                    "category": {
                        "type": "string",
                        "enum": list(CATEGORIES),
                        "description": "One of the four canonical event categories.",
                    },
                    "start_date": {
                        "type": "string",
                        "description": (
                            "Start date/time (e.g., '2026-11-28', 'Nov 28, 2026 14:00 UTC', "
                            "or 'TBA' if unspecified)."
                        ),
                    },
                    "end_date": {
                        "type": "string",
                        "description": "End date if known, otherwise empty string.",
                    },
                    "registration_deadline": {
                        "type": "string",
                        "description": "Registration or submission deadline if known, otherwise empty string.",
                    },
                    "status": {
                        "type": "string",
                        "enum": ["Open", "Ongoing", "Closing Soon"],
                        "description": (
                            "'Closing Soon' if deadline/start is within 7 days of today; "
                            "'Ongoing' if already underway and still accepting entries; "
                            "'Open' if upcoming with registration open."
                        ),
                    },
                    "event_format": {
                        "type": "string",
                        "enum": ["Online", "In-Person", "Hybrid"],
                        "description": "Delivery format of the event.",
                    },
                    "location": {
                        "type": "string",
                        "description": (
                            "Geographic scope or venue (e.g., 'Global (Online)', "
                            "'Lagos, Nigeria', 'Nairobi, Kenya', 'Africa (Online)')."
                        ),
                    },
                    "url": {
                        "type": "string",
                        "description": "Direct registration or official event info URL from the search results.",
                    },
                    "summary": {
                        "type": "string",
                        "description": "One concise sentence covering prizes, theme, or eligibility.",
                    },
                },
                "required": [
                    "name",
                    "category",
                    "start_date",
                    "end_date",
                    "registration_deadline",
                    "status",
                    "event_format",
                    "location",
                    "url",
                    "summary",
                ],
            },
        }
    },
    "required": ["events"],
}


# ---------------------------------------------------------------------------
# Data Models & Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RawSearchResult:
    """Single web search snippet returned by DDGS or Tavily."""

    query: str
    category_hint: str
    title: str
    url: str
    snippet: str
    source: str


@dataclass
class EventItem:
    """Normalized, verified event entry ready for digest formatting."""

    name: str
    category: str
    start_date: str
    end_date: str
    registration_deadline: str
    status: str
    event_format: str
    location: str
    url: str
    summary: str
    canonical_url: str = ""
    is_new: bool = True

    @property
    def badge(self) -> str:
        return "[NEW]" if self.is_new else "[STILL OPEN]"


@dataclass(frozen=True)
class Config:
    """Application settings loaded from environment variables."""

    # AI / Gemini
    gemini_api_key: str
    gemini_model: str = "gemini-3.8-flash"
    gemini_fallback_model: str = "gemini-3.5-flash-lite"

    # Web Search
    search_provider: str = "auto"  # "auto" | "ddgs" | "tavily"
    tavily_api_key: str = ""
    max_results_per_query: int = 8
    ddgs_delay_seconds: float = 2.5
    ddgs_max_retries: int = 3
    max_events_per_category: int = 8

    # Deduplication / History
    seen_events_path: Path = field(default_factory=lambda: Path("seen_events.json"))
    seen_retention_days: int = 90

    # Webpage Output (GitHub Pages)
    output_html_path: Path = field(default_factory=lambda: Path("index.html"))
    site_title: str = "Weekly Opportunity Radar"
    update_on_empty: bool = False

    # Logging
    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> Config:
        load_dotenv()

        def _bool(key: str, default: bool = False) -> bool:
            raw = os.getenv(key)
            if raw is None:
                return default
            return raw.strip().lower() in {"1", "true", "yes", "on"}

        def _int(key: str, default: int) -> int:
            raw = os.getenv(key)
            if not raw:
                return default
            try:
                return int(raw.strip())
            except ValueError:
                return default

        def _float(key: str, default: float) -> float:
            raw = os.getenv(key)
            if not raw:
                return default
            try:
                return float(raw.strip())
            except ValueError:
                return default

        provider = os.getenv("SEARCH_PROVIDER", "auto").strip().lower()
        if provider not in {"auto", "ddgs", "tavily"}:
            provider = "auto"

        return cls(
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip()
            or "gemini-3.8-flash",
            gemini_fallback_model=os.getenv(
                "GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite"
            ).strip()
            or "gemini-3.5-flash-lite",
            search_provider=provider,
            tavily_api_key=os.getenv("TAVILY_API_KEY", "").strip(),
            max_results_per_query=max(3, _int("MAX_RESULTS_PER_QUERY", 8)),
            ddgs_delay_seconds=max(0.5, _float("DDGS_DELAY_SECONDS", 2.5)),
            ddgs_max_retries=max(1, _int("DDGS_MAX_RETRIES", 3)),
            max_events_per_category=max(1, _int("MAX_EVENTS_PER_CATEGORY", 8)),
            seen_events_path=Path(os.getenv("SEEN_EVENTS_PATH", "seen_events.json")),
            seen_retention_days=max(7, _int("SEEN_RETENTION_DAYS", 90)),
            output_html_path=Path(os.getenv("OUTPUT_HTML_PATH", "index.html")),
            site_title=os.getenv("SITE_TITLE", "Weekly Opportunity Radar").strip()
            or "Weekly Opportunity Radar",
            update_on_empty=_bool("UPDATE_ON_EMPTY", default=False),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        )

    def validate(self, dry_run: bool = False) -> None:
        _ = dry_run
        if not self.gemini_api_key:
            raise ValueError(
                "Missing GEMINI_API_KEY. Get a free key at https://aistudio.google.com/apikey"
            )
        if self.search_provider == "tavily" and not self.tavily_api_key:
            raise ValueError(
                "SEARCH_PROVIDER=tavily requires TAVILY_API_KEY to be set."
            )


# ---------------------------------------------------------------------------
# Logging & URL Utilities
# ---------------------------------------------------------------------------


def configure_logging(level_name: str = "INFO") -> logging.Logger:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    # Reduce noisy third-party HTTP logs
    for noisy_logger in ("httpx", "httpcore", "urllib3", "primp", "ddgs", "rquest"):
        logging.getLogger(noisy_logger).setLevel(logging.WARNING)
    return logging.getLogger("event_tracker")


def canonicalize_url(raw_url: str) -> str:
    """Normalize a URL by removing tracking parameters, fragments, and trailing slashes."""
    url = raw_url.strip()
    if not url:
        return ""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    clean_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_QUERY_PARAMS
    ]
    clean_path = parsed.path.rstrip("/") or ""
    normalized = parsed._replace(
        scheme=parsed.scheme.lower(),
        netloc=parsed.netloc.lower(),
        path=clean_path,
        query=urlencode(clean_query, doseq=True),
        fragment="",
    )
    return urlunparse(normalized)


# ---------------------------------------------------------------------------
# Search Query Generation & Web Search (DDGS + Tavily Fallback)
# ---------------------------------------------------------------------------


def build_search_queries(today: date) -> list[tuple[str, str]]:
    """
    Build targeted, date-aware search queries across all 4 categories,
    covering both global/online international events and Nigeria/Africa events.
    """
    year = today.year
    next_month_date = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    month_window = f"{today.strftime('%B')} {next_month_date.strftime('%B')} {year}"
    next_year_hint = f" OR {year + 1}" if today.month >= 11 else ""

    return [
        # 1. Hackathons (Software, AI, Hardware, Web3)
        (
            "Hackathons",
            f"upcoming online hackathon AI software Web3 registration open {month_window}",
        ),
        (
            "Hackathons",
            f"devpost dorahacks mlh open hackathon {year}{next_year_hint} register",
        ),
        (
            "Hackathons",
            f"Nigeria Africa hackathon {year}{next_year_hint} registration open Lagos Abuja Nairobi",
        ),
        # 2. Coding & Computer Competitions (CP, CTF, Data Science)
        (
            "Coding & Computer Competitions",
            f"upcoming competitive programming contest data science Kaggle Zindi {month_window}",
        ),
        (
            "Coding & Computer Competitions",
            f"upcoming CTF cybersecurity competition registration open {month_window}",
        ),
        (
            "Coding & Computer Competitions",
            f"Africa Nigeria coding AI data science competition {year}{next_year_hint} Zindi registration",
        ),
        # 3. Gaming & Esports Tournaments
        (
            "Gaming & Esports Tournaments",
            f"upcoming online esports gaming tournament open registration {year}{next_year_hint}",
        ),
        (
            "Gaming & Esports Tournaments",
            f"Nigeria Africa esports gaming tournament {year}{next_year_hint} registration Lagos",
        ),
        # 4. Startup Pitching Events & Demo Days
        (
            "Startup Pitching Events & Demo Days",
            f"global startup pitch competition demo day applications open {year}{next_year_hint}",
        ),
        (
            "Startup Pitching Events & Demo Days",
            f"Africa Nigeria startup pitch competition accelerator demo day {year}{next_year_hint} apply",
        ),
    ]


def search_ddgs(
    query: str,
    category_hint: str,
    max_results: int,
    max_retries: int,
    base_delay: float,
    logger: logging.Logger,
) -> list[RawSearchResult]:
    """Run a single DuckDuckGo text search using `ddgs` with exponential backoff."""
    for attempt in range(1, max_retries + 1):
        try:
            with DDGS() as ddgs:
                raw_items = list(ddgs.text(query, max_results=max_results))
            results: list[RawSearchResult] = []
            for item in raw_items:
                url = (item.get("href") or item.get("url") or "").strip()
                title = (item.get("title") or "").strip()
                snippet = (item.get("body") or item.get("snippet") or "").strip()
                if url and title:
                    results.append(
                        RawSearchResult(
                            query=query,
                            category_hint=category_hint,
                            title=title,
                            url=url,
                            snippet=snippet,
                            source="ddgs",
                        )
                    )
            return results
        except Exception as exc:  # noqa: BLE001
            wait_seconds = base_delay * (2 ** (attempt - 1)) + random.uniform(0.5, 1.5)
            logger.warning(
                "DDGS attempt %d/%d failed for query '%s': %s. %s",
                attempt,
                max_retries,
                query[:70],
                exc,
                f"Retrying in {wait_seconds:.1f}s..." if attempt < max_retries else "Giving up.",
            )
            if attempt < max_retries:
                time.sleep(wait_seconds)
    return []


def search_tavily(
    query: str,
    category_hint: str,
    api_key: str,
    max_results: int,
    logger: logging.Logger,
) -> list[RawSearchResult]:
    """Run a single Tavily Search API query (clean fallback or primary swap-in)."""
    endpoint = "https://api.tavily.com/search"
    payload = {
        "api_key": api_key,
        "query": query,
        "search_depth": "basic",
        "max_results": max_results,
        "include_answer": False,
        "include_raw_content": False,
    }
    try:
        resp = requests.post(endpoint, json=payload, timeout=20)
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as exc:
        logger.warning("Tavily search failed for query '%s': %s", query[:70], exc)
        return []

    results: list[RawSearchResult] = []
    for item in data.get("results", []):
        url = (item.get("url") or "").strip()
        title = (item.get("title") or "").strip()
        snippet = (item.get("content") or "").strip()
        if url and title:
            results.append(
                RawSearchResult(
                    query=query,
                    category_hint=category_hint,
                    title=title,
                    url=url,
                    snippet=snippet,
                    source="tavily",
                )
            )
    return results


def collect_raw_search_results(
    config: Config,
    today: date,
    logger: logging.Logger,
) -> list[RawSearchResult]:
    """Execute all search queries with polite pacing, retries, and optional Tavily fallback."""
    queries = build_search_queries(today)
    all_results: list[RawSearchResult] = []
    seen_urls: set[str] = set()

    logger.info(
        "Starting web search (%d queries, provider=%s, tavily_configured=%s)...",
        len(queries),
        config.search_provider,
        bool(config.tavily_api_key),
    )

    for idx, (category_hint, query) in enumerate(queries, start=1):
        logger.info("[%d/%d] Searching (%s): %s", idx, len(queries), category_hint, query)
        batch: list[RawSearchResult] = []

        if config.search_provider == "tavily":
            batch = search_tavily(
                query=query,
                category_hint=category_hint,
                api_key=config.tavily_api_key,
                max_results=config.max_results_per_query,
                logger=logger,
            )
        else:
            batch = search_ddgs(
                query=query,
                category_hint=category_hint,
                max_results=config.max_results_per_query,
                max_retries=config.ddgs_max_retries,
                base_delay=config.ddgs_delay_seconds,
                logger=logger,
            )
            if not batch and config.search_provider == "auto" and config.tavily_api_key:
                logger.info(
                    "DDGS returned 0 results for query %d; falling back to Tavily API.", idx
                )
                batch = search_tavily(
                    query=query,
                    category_hint=category_hint,
                    api_key=config.tavily_api_key,
                    max_results=config.max_results_per_query,
                    logger=logger,
                )

        added = 0
        for item in batch:
            canon = canonicalize_url(item.url)
            if not canon or canon in seen_urls:
                continue
            seen_urls.add(canon)
            all_results.append(item)
            added += 1

        logger.debug("Query %d yielded %d unique snippets.", idx, added)

        # Polite jittered delay between DDGS queries to avoid rate limiting
        if idx < len(queries) and config.search_provider != "tavily":
            delay = config.ddgs_delay_seconds + random.uniform(0.4, 1.4)
            time.sleep(delay)

    logger.info("Collected %d unique raw search snippets.", len(all_results))
    return all_results


# ---------------------------------------------------------------------------
# AI Extraction & Filtering (Google GenAI Interactions API)
# ---------------------------------------------------------------------------


def build_gemini_prompts(
    raw_results: list[RawSearchResult],
    now_wat: datetime,
    max_per_category: int,
) -> tuple[str, str]:
    """Construct the system instruction and user prompt for Gemini structured extraction."""
    today_iso = now_wat.strftime("%Y-%m-%d")
    today_human = now_wat.strftime("%A, %B %d, %Y (%Z)")

    system_instruction = (
        "You are a rigorous tech, gaming, and startup event intelligence analyst. "
        "Your job is to extract verified, actionable, currently open or upcoming events "
        "from raw web search snippets and output strict JSON matching the provided schema.\n\n"
        "STRICT RULES:\n"
        f"1. Today's date is {today_human} ({today_iso}). AUTOMATICALLY EXCLUDE any event "
        "whose end date or registration deadline has already passed, or that looks like a "
        "past recap, news article about a finished event, generic directory homepage without "
        "a concrete event, or spam.\n"
        "2. Assign every kept event to one of the exact 4 categories:\n"
        "   - 'Hackathons' (software, AI, hardware, Web3)\n"
        "   - 'Coding & Computer Competitions' (competitive programming, CTF, data science)\n"
        "   - 'Gaming & Esports Tournaments'\n"
        "   - 'Startup Pitching Events & Demo Days'\n"
        "3. Geography priority: prioritize (a) Online/Global events open to international "
        "participants and (b) In-Person, Hybrid, or Regional events in Nigeria and across Africa. "
        "Exclude local in-person events restricted to other regions (e.g., US-only or EU-only "
        "in-person events) unless clearly open globally online.\n"
        "4. Status classification:\n"
        "   - 'Closing Soon': registration deadline or event start is within 7 days of today.\n"
        "   - 'Ongoing': event has already started and is still actively accepting submissions/entries.\n"
        "   - 'Open': upcoming event with registration/applications open.\n"
        "5. Deduplicate events that appear across multiple snippets — keep the cleanest official URL.\n"
        "6. NEVER invent URLs, dates, or events. Only use URLs present verbatim in the search snippets.\n"
        f"7. Return at most {max_per_category} high-signal events per category."
    )

    serialized_snippets = [
        {
            "category_hint": r.category_hint,
            "title": r.title[:220],
            "url": r.url,
            "snippet": r.snippet[:500],
        }
        for r in raw_results
    ]

    user_prompt = (
        f"Reference Date: {today_iso} ({today_human})\n"
        f"Analyze the following {len(serialized_snippets)} raw web search results and "
        "return ONLY the valid upcoming/ongoing events in the required JSON schema.\n\n"
        f"RAW SEARCH RESULTS (JSON):\n{json.dumps(serialized_snippets, ensure_ascii=False)}"
    )
    return system_instruction, user_prompt


def _parse_json_response(raw_text: str) -> dict[str, Any]:
    """Parse JSON returned by Gemini, stripping accidental markdown fences if present."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def extract_events_with_gemini(
    raw_results: list[RawSearchResult],
    config: Config,
    now_wat: datetime,
    logger: logging.Logger,
) -> list[EventItem]:
    """Filter, deduplicate, and structure raw search snippets using `google-genai`."""
    if not raw_results:
        logger.warning("No raw search results to analyze; skipping Gemini call.")
        return []

    system_instruction, user_prompt = build_gemini_prompts(
        raw_results=raw_results,
        now_wat=now_wat,
        max_per_category=config.max_events_per_category,
    )

    client = genai.Client(api_key=config.gemini_api_key)
    models_to_try = [config.gemini_model]
    if config.gemini_fallback_model and config.gemini_fallback_model != config.gemini_model:
        models_to_try.append(config.gemini_fallback_model)

    payload: dict[str, Any] | None = None
    last_error: Exception | None = None

    for model_name in models_to_try:
        for attempt in range(1, 3):
            try:
                logger.info(
                    "Calling Gemini Interactions API (model=%s, attempt=%d)...",
                    model_name,
                    attempt,
                )
                interaction = client.interactions.create(
                    model=model_name,
                    system_instruction=system_instruction,
                    input=user_prompt,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": EVENT_DIGEST_SCHEMA,
                    },
                    generation_config={"thinking_level": "low"},
                    store=False,
                )
                output_text = interaction.output_text
                if not output_text:
                    raise ValueError("Gemini returned an empty response.")
                payload = _parse_json_response(output_text)
                logger.info("Gemini extraction succeeded with model '%s'.", model_name)
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                logger.warning(
                    "Gemini call failed (model=%s, attempt=%d): %s",
                    model_name,
                    attempt,
                    exc,
                )
                if attempt < 2:
                    time.sleep(2.0 * attempt)
        if payload is not None:
            break

    if payload is None:
        raise RuntimeError(f"All Gemini extraction attempts failed: {last_error}")

    # Validate, sanitize, and deduplicate returned events
    raw_events = payload.get("events", [])
    if not isinstance(raw_events, list):
        logger.warning("Unexpected Gemini payload format; 'events' is not a list.")
        return []

    valid_events: list[EventItem] = []
    seen_canon_urls: set[str] = set()
    seen_name_keys: set[str] = set()

    for entry in raw_events:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name", "")).strip()
        category = str(entry.get("category", "")).strip()
        status = str(entry.get("status", "")).strip()
        url = str(entry.get("url", "")).strip()
        canon_url = canonicalize_url(url)

        if not name or not canon_url:
            continue
        if category not in CATEGORIES:
            continue
        if status not in VALID_STATUSES:
            continue

        name_key = re.sub(r"[^a-z0-9]+", "", name.lower())
        if canon_url in seen_canon_urls or (name_key and name_key in seen_name_keys):
            continue

        seen_canon_urls.add(canon_url)
        if name_key:
            seen_name_keys.add(name_key)

        event_format = str(entry.get("event_format", "Online")).strip()
        if event_format not in {"Online", "In-Person", "Hybrid"}:
            event_format = "Online"

        valid_events.append(
            EventItem(
                name=name,
                category=category,
                start_date=str(entry.get("start_date", "TBA")).strip() or "TBA",
                end_date=str(entry.get("end_date", "")).strip(),
                registration_deadline=str(entry.get("registration_deadline", "")).strip(),
                status=status,
                event_format=event_format,
                location=str(entry.get("location", "Global (Online)")).strip()
                or "Global (Online)",
                url=url,
                summary=str(entry.get("summary", "")).strip(),
                canonical_url=canon_url,
            )
        )

    logger.info("Extracted %d candidate events from search snippets.", len(valid_events))
    return valid_events


# ---------------------------------------------------------------------------
# Live Webpage Verification & Deterministic Date Filtering
# ---------------------------------------------------------------------------

VERIFY_EVENTS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "is_active": {
                        "type": "boolean",
                        "description": (
                            "True ONLY if the event is verified upcoming or currently open for "
                            "registration/participation as of today. False if ended, closed, "
                            "winners announced, past edition, or undated/unverifiable."
                        ),
                    },
                    "start_date": {
                        "type": "string",
                        "description": "Exact ISO YYYY-MM-DD if found, else 'TBA' or ''.",
                    },
                    "end_date": {
                        "type": "string",
                        "description": "Exact ISO YYYY-MM-DD if found, else ''.",
                    },
                    "registration_deadline": {
                        "type": "string",
                        "description": "Exact ISO YYYY-MM-DD if found, else ''.",
                    },
                    "status": {
                        "type": "string",
                        "enum": ["Open", "Ongoing", "Closing Soon"],
                    },
                    "reason": {
                        "type": "string",
                        "description": "Brief 5-12 word justification citing date or status on page.",
                    },
                },
                "required": [
                    "index",
                    "is_active",
                    "start_date",
                    "end_date",
                    "registration_deadline",
                    "status",
                    "reason",
                ],
            },
        }
    },
    "required": ["verdicts"],
}

_BROWSER_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _extract_visible_text(raw_html: str, max_chars: int = 2400) -> str:
    """Strip scripts/styles/tags from HTML and return a compact readable text excerpt."""
    title_match = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.I | re.S)
    title = html.unescape(re.sub(r"\s+", " ", title_match.group(1))).strip() if title_match else ""

    cleaned = re.sub(r"(?is)<(script|style|noscript|svg|iframe|head)[^>]*>.*?</\1>", " ", raw_html)
    cleaned = re.sub(r"(?s)<!--.*?-->", " ", cleaned)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    combined = f"TITLE: {title} | BODY: {cleaned}" if title else cleaned
    return combined[:max_chars]


def _fetch_page_excerpt(url: str, timeout: int = 9) -> tuple[int, str]:
    """
    Fetch a candidate event page and return (http_status, visible_text_excerpt).
    Returns (0, error_message) on network failure.
    """
    try:
        resp = requests.get(
            url,
            headers=_BROWSER_HEADERS,
            timeout=timeout,
            allow_redirects=True,
            stream=True,
        )
        status_code = resp.status_code
        if status_code in {404, 410}:
            resp.close()
            return status_code, ""
        # Read at most 140 KB to stay fast and memory-safe
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=16384):
            chunks.append(chunk)
            total += len(chunk)
            if total >= 140_000:
                break
        resp.close()
        raw_bytes = b"".join(chunks)
        encoding = resp.encoding or "utf-8"
        text_html = raw_bytes.decode(encoding, errors="replace")
        return status_code, _extract_visible_text(text_html)
    except requests.RequestException as exc:
        return 0, f"FETCH_ERROR: {exc}"


def parse_flexible_date(raw: str, prefer_end_of_month: bool = False) -> date | None:
    """
    Parse common date strings (YYYY-MM-DD, 'Nov 30, 2026', '30 Nov 2026', 'November 2026')
    into a `datetime.date`. Returns None for empty / 'TBA' / unparseable values.
    """
    if not raw:
        return None
    s = raw.strip()
    if not s or s.upper() in {"TBA", "TBD", "N/A", "NONE", "UNKNOWN"}:
        return None

    # 1. Leading ISO date (handles '2026-11-30' and '2026-11-30 14:00 UTC')
    iso_match = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", s)
    if iso_match:
        try:
            return date(int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
        except ValueError:
            pass

    # Clean ordinal suffixes like '1st', '2nd', '3rd', '28th'
    s_clean = re.sub(r"\b(\d{1,2})(?:st|nd|rd|th)\b", r"\1", s, flags=re.I)

    # 2. Month Day, Year / Day Month Year
    for fmt in (
        "%B %d, %Y",
        "%b %d, %Y",
        "%B %d %Y",
        "%b %d %Y",
        "%d %B %Y",
        "%d %b %Y",
        "%d %B, %Y",
        "%d %b, %Y",
    ):
        # Extract date-like substring if extra time/text follows
        try:
            return datetime.strptime(s_clean, fmt).date()
        except ValueError:
            continue

    m_mdy = re.search(r"\b([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})\b", s_clean)
    if m_mdy:
        for fmt in ("%B %d %Y", "%b %d %Y"):
            try:
                return datetime.strptime(
                    f"{m_mdy.group(1)} {m_mdy.group(2)} {m_mdy.group(3)}", fmt
                ).date()
            except ValueError:
                continue

    m_dmy = re.search(r"\b(\d{1,2})\s+([A-Za-z]{3,9}),?\s+(\d{4})\b", s_clean)
    if m_dmy:
        for fmt in ("%d %B %Y", "%d %b %Y"):
            try:
                return datetime.strptime(
                    f"{m_dmy.group(1)} {m_dmy.group(2)} {m_dmy.group(3)}", fmt
                ).date()
            except ValueError:
                continue

    # 3. Month Year (e.g. 'November 2026')
    m_my = re.search(r"\b([A-Za-z]{3,9})\s+(\d{4})\b", s_clean)
    if m_my:
        for fmt in ("%B %Y", "%b %Y"):
            try:
                dt = datetime.strptime(f"{m_my.group(1)} {m_my.group(2)}", fmt).date()
                if prefer_end_of_month:
                    last_day = calendar.monthrange(dt.year, dt.month)[1]
                    return date(dt.year, dt.month, last_day)
                return dt
            except ValueError:
                continue

    return None


def enforce_date_rules(
    events: list[EventItem],
    today: date,
    logger: logging.Logger,
) -> list[EventItem]:
    """
    Deterministically filter out expired or undated events and recompute
    `Closing Soon` / `Ongoing` / `Open` statuses from parsed dates.
    """
    kept: list[EventItem] = []

    for ev in events:
        start_dt = parse_flexible_date(ev.start_date, prefer_end_of_month=False)
        end_dt = parse_flexible_date(ev.end_date, prefer_end_of_month=True)
        due_dt = parse_flexible_date(ev.registration_deadline, prefer_end_of_month=True)

        # Hard drop if registration deadline has passed
        if due_dt is not None and due_dt < today:
            logger.info("Dropped expired (deadline %s < %s): %s", due_dt, today, ev.name)
            continue

        # Hard drop if end date has passed
        if end_dt is not None and end_dt < today:
            logger.info("Dropped expired (end %s < %s): %s", end_dt, today, ev.name)
            continue

        # Hard drop if start date passed and there is no future end/deadline date
        if end_dt is None and due_dt is None and start_dt is not None and start_dt < today:
            logger.info(
                "Dropped likely finished (start %s < %s, no end/deadline): %s",
                start_dt,
                today,
                ev.name,
            )
            continue

        # Hard drop if NO verifiable date exists at all (prevents stale TBA pages)
        if start_dt is None and end_dt is None and due_dt is None:
            logger.info("Dropped undated/TBA event (no verifiable date): %s", ev.name)
            continue

        # Normalize ISO strings when parsed cleanly so client-side JS can also guard expiry
        if start_dt is not None and ev.start_date.upper() == "TBA":
            ev.start_date = start_dt.isoformat()
        if end_dt is not None and not re.match(r"^\d{4}-\d{2}-\d{2}$", ev.end_date):
            ev.end_date = end_dt.isoformat()
        if due_dt is not None and not re.match(r"^\d{4}-\d{2}-\d{2}$", ev.registration_deadline):
            ev.registration_deadline = due_dt.isoformat()

        # Deterministically compute accurate status
        if due_dt is not None and 0 <= (due_dt - today).days <= 7:
            ev.status = "Closing Soon"
        elif end_dt is not None and 0 <= (end_dt - today).days <= 7:
            ev.status = "Closing Soon"
        elif start_dt is not None and end_dt is not None and start_dt <= today <= end_dt:
            ev.status = "Ongoing"
        elif start_dt is not None and 0 <= (start_dt - today).days <= 7:
            ev.status = "Closing Soon"
        else:
            ev.status = "Open"

        kept.append(ev)

    logger.info(
        "Date guard kept %d/%d events (dropped %d expired/undated).",
        len(kept),
        len(events),
        len(events) - len(kept),
    )
    return kept


_CLOSED_PAGE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bregistration\s+(?:is\s+now\s+|has\s+|is\s+)?closed\b", re.I),
    re.compile(r"\bapplications?\s+(?:are\s+now\s+|have\s+|are\s+)?closed\b", re.I),
    re.compile(r"\bsubmissions?\s+(?:are\s+now\s+|have\s+|are\s+)?closed\b", re.I),
    re.compile(r"\b(?:this\s+)?(?:hackathon|competition|contest|event|tournament)\s+has\s+ended\b", re.I),
    re.compile(r"\bwinners?\s+(?:have\s+been\s+)?announced\b", re.I),
)


def _has_closed_signal(excerpt: str) -> str | None:
    """Return matched closed-event phrase if the live page explicitly says it ended/closed."""
    for pat in _CLOSED_PAGE_PATTERNS:
        m = pat.search(excerpt)
        if m:
            return m.group(0)
    return None


def verify_events_live(
    candidates: list[EventItem],
    config: Config,
    now_wat: datetime,
    logger: logging.Logger,
) -> list[EventItem]:
    """
    Fetch each candidate event's live webpage and verify with Gemini that
    registration/participation is actually open and extract exact dates.
    """
    if not candidates:
        return []

    logger.info("Fetching live pages for %d candidate events...", len(candidates))
    page_results: dict[int, tuple[int, str]] = {}

    with ThreadPoolExecutor(max_workers=6) as pool:
        future_map = {
            pool.submit(_fetch_page_excerpt, ev.url): idx
            for idx, ev in enumerate(candidates)
        }
        for fut in as_completed(future_map):
            idx = future_map[fut]
            try:
                page_results[idx] = fut.result()
            except Exception as exc:  # noqa: BLE001
                page_results[idx] = (0, f"FETCH_ERROR: {exc}")

    # Build verification payload (skip 404/410 dead links and explicit closed pages immediately)
    to_verify: list[dict[str, Any]] = []
    for idx, ev in enumerate(candidates):
        status_code, excerpt = page_results.get(idx, (0, ""))
        if status_code in {404, 410}:
            logger.info("Dropped dead link (HTTP %d): %s (%s)", status_code, ev.name, ev.url)
            continue
        closed_hit = _has_closed_signal(excerpt)
        if closed_hit:
            logger.info("Dropped closed page ('%s'): %s", closed_hit, ev.name)
            continue
        to_verify.append(
            {
                "index": idx,
                "name": ev.name,
                "url": ev.url,
                "initial_start": ev.start_date,
                "initial_end": ev.end_date,
                "initial_deadline": ev.registration_deadline,
                "http_status": status_code,
                "live_page_excerpt": excerpt[:1000],
            }
        )

    if not to_verify:
        return []

    today_iso = now_wat.strftime("%Y-%m-%d")
    today_human = now_wat.strftime("%A, %B %d, %Y (%Z)")

    verify_system = (
        "You are a strict fact-checking verifier for an event directory. "
        f"Today's date is {today_human} ({today_iso}).\n\n"
        "For each candidate event, inspect its `live_page_excerpt` and decide whether it is "
        "ACTUALLY active/upcoming right now:\n"
        "1. Set `is_active = false` if the page indicates the event has ended, registration/applications "
        "are closed, submissions are closed, winners were announced, it refers to a past date/edition "
        f"(before {today_iso}), or it is a generic homepage with no concrete upcoming edition.\n"
        "2. Set `is_active = false` if the page has NO verifiable future date (start, end, or deadline) "
        f"on or after {today_iso} — do NOT guess 'Open' for undated or 'TBA' pages.\n"
        "3. If `http_status` is 403/0 (blocked/unfetchable), ONLY set `is_active = true` if the "
        f"initial dates already contain a concrete date on or after {today_iso}; otherwise set `is_active = false`.\n"
        "4. Extract exact ISO `YYYY-MM-DD` dates from the live page whenever present."
    )

    verify_prompt = (
        f"Today: {today_iso}\n"
        f"Verify these {len(to_verify)} candidate events strictly using their live page excerpts:\n\n"
        f"{json.dumps(to_verify, ensure_ascii=False)}"
    )

    client = genai.Client(api_key=config.gemini_api_key, http_options={"timeout": 45_000})
    models_to_try = [config.gemini_model]
    if config.gemini_fallback_model and config.gemini_fallback_model != config.gemini_model:
        models_to_try.append(config.gemini_fallback_model)

    verdict_payload: dict[str, Any] | None = None
    for model_name in models_to_try:
        try:
            logger.info("Verifying %d live pages with Gemini (%s)...", len(to_verify), model_name)
            interaction = client.interactions.create(
                model=model_name,
                system_instruction=verify_system,
                input=verify_prompt,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": VERIFY_EVENTS_SCHEMA,
                },
                generation_config={"thinking_level": "low"},
                store=False,
            )
            if interaction.output_text:
                verdict_payload = _parse_json_response(interaction.output_text)
                break
        except Exception as exc:  # noqa: BLE001
            logger.warning("Live verification call failed (%s): %s", model_name, exc)

    if verdict_payload is None:
        logger.warning("Live verification unavailable; falling back to deterministic date guard only.")
        return enforce_date_rules(candidates, today=now_wat.date(), logger=logger)

    verified: list[EventItem] = []
    verdicts_by_idx = {
        int(v["index"]): v
        for v in verdict_payload.get("verdicts", [])
        if isinstance(v, dict) and "index" in v
    }

    for item in to_verify:
        idx = item["index"]
        ev = candidates[idx]
        v = verdicts_by_idx.get(idx)
        if not v:
            continue
        reason = str(v.get("reason", "")).strip()
        if not v.get("is_active", False):
            logger.info("Live verifier rejected '%s': %s", ev.name, reason)
            continue

        # Update dates with freshly verified values from live page
        new_start = str(v.get("start_date", "")).strip()
        new_end = str(v.get("end_date", "")).strip()
        new_due = str(v.get("registration_deadline", "")).strip()
        if new_start:
            ev.start_date = new_start
        if new_end:
            ev.end_date = new_end
        if new_due:
            ev.registration_deadline = new_due
        new_status = str(v.get("status", "")).strip()
        if new_status in VALID_STATUSES:
            ev.status = new_status

        logger.info("Live verifier confirmed '%s': %s", ev.name, reason)
        verified.append(ev)

    return enforce_date_rules(verified, today=now_wat.date(), logger=logger)


# ---------------------------------------------------------------------------
# History & Deduplication (`seen_events.json`)
# ---------------------------------------------------------------------------


def load_seen_events(path: Path, logger: logging.Logger) -> dict[str, dict[str, str]]:
    """Load previously reported event URLs from `seen_events.json`."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read %s (%s); starting with empty history.", path, exc)
    return {}


def apply_history_and_sort(
    events: list[EventItem],
    seen_history: dict[str, dict[str, str]],
    today: date,
    retention_days: int,
) -> tuple[list[EventItem], dict[str, dict[str, str]]]:
    """
    Tag events as `[NEW]` vs `[STILL OPEN]`, sort them by priority, and produce
    the pruned, updated history dictionary.
    """
    today_iso = today.isoformat()
    cutoff = today - timedelta(days=retention_days)

    updated_history: dict[str, dict[str, str]] = {}
    for canon_url, meta in seen_history.items():
        if not isinstance(meta, dict):
            continue
        last_seen_str = meta.get("last_seen", today_iso)
        try:
            last_seen_dt = date.fromisoformat(last_seen_str)
        except ValueError:
            last_seen_dt = today
        if last_seen_dt >= cutoff:
            updated_history[canon_url] = dict(meta)

    for ev in events:
        if ev.canonical_url in seen_history:
            ev.is_new = False
            first_seen = seen_history[ev.canonical_url].get("first_seen", today_iso)
        else:
            ev.is_new = True
            first_seen = today_iso

        updated_history[ev.canonical_url] = {
            "name": ev.name,
            "category": ev.category,
            "status": ev.status,
            "first_seen": first_seen,
            "last_seen": today_iso,
        }

    # Sort within categories: [NEW] first, then Closing Soon > Ongoing > Open, then name
    events.sort(
        key=lambda e: (
            CATEGORIES.index(e.category),
            0 if e.is_new else 1,
            STATUS_PRIORITY.get(e.status, 99),
            e.name.lower(),
        )
    )
    return events, updated_history


def save_seen_events(
    path: Path,
    history: dict[str, dict[str, str]],
    logger: logging.Logger,
) -> None:
    """Atomically write updated `seen_events.json` with deterministic formatting."""
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(history, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(path)
    logger.info("Saved %d tracked URLs to %s.", len(history), path)


# ---------------------------------------------------------------------------
# Renderers (Plain-Text Terminal Preview & Interactive Static Webpage)
# ---------------------------------------------------------------------------


def _group_by_category(events: list[EventItem]) -> dict[str, list[EventItem]]:
    grouped: dict[str, list[EventItem]] = {cat: [] for cat in CATEGORIES}
    for ev in events:
        grouped.setdefault(ev.category, []).append(ev)
    return grouped


def _format_dates_line(ev: EventItem) -> str:
    parts = [f"Starts: {ev.start_date}"]
    if ev.end_date:
        parts.append(f"Ends: {ev.end_date}")
    if ev.registration_deadline:
        parts.append(f"Deadline: {ev.registration_deadline}")
    return " | ".join(parts)


def render_plain_text(events: list[EventItem], now_wat: datetime) -> str:
    """Generate a clean plain-text digest for terminal / dry-run preview."""
    date_label = now_wat.strftime("%B %d, %Y")
    new_count = sum(1 for e in events if e.is_new)
    lines = [
        f"WEEKLY OPPORTUNITY RADAR — {date_label}",
        "=" * 56,
        f"Total Active Events: {len(events)} ({new_count} NEW)",
        "Focus: Online/Global + Nigeria & Africa",
        "",
    ]

    if not events:
        lines.append("No qualifying upcoming or ongoing events were verified this week.")
        return "\n".join(lines)

    grouped = _group_by_category(events)
    for category in CATEGORIES:
        items = grouped.get(category, [])
        if not items:
            continue
        emoji = CATEGORY_EMOJI.get(category, "*")
        lines.append(f"{emoji} {category.upper()} ({len(items)})")
        lines.append("-" * 56)
        for ev in items:
            lines.append(f"{ev.badge} {ev.name} [{ev.status}]")
            lines.append(f"  Dates   : {_format_dates_line(ev)}")
            lines.append(f"  Format  : {ev.event_format} — {ev.location}")
            if ev.summary:
                lines.append(f"  Details : {ev.summary}")
            lines.append(f"  Link    : {ev.url}")
            lines.append("")

    lines.append("— Generated automatically by Weekly Event Tracker")
    return "\n".join(lines)


def _is_africa_event(ev: EventItem) -> bool:
    """Heuristic check for Nigeria / Africa regional events (used for quick filter chip)."""
    haystack = f"{ev.location} {ev.name} {ev.summary}".lower()
    keywords = (
        "nigeria",
        "lagos",
        "abuja",
        "ibadan",
        "port harcourt",
        "enugu",
        "kano",
        "africa",
        "kenya",
        "nairobi",
        "ghana",
        "accra",
        "south africa",
        "johannesburg",
        "cape town",
        "rwanda",
        "kigali",
        "egypt",
        "cairo",
        "morocco",
        "uganda",
        "tanzania",
        "senegal",
        "ethiopia",
    )
    return any(k in haystack for k in keywords)


def render_webpage_html(
    events: list[EventItem],
    now_wat: datetime,
    site_title: str = "Weekly Opportunity Radar",
) -> str:
    """
    Generate a self-contained Brutalist & Gen Z Editorial `index.html`
    in monochrome black, charcoal, white, and grey: raw structural grids,
    oversized mixed typography, cut-out sections, overlapping stamps,
    and an interactive Table-of-Contents footer.
    """
    date_short = now_wat.strftime("%d.%m.%Y")
    issue_stamp = now_wat.strftime("ED // %b %Y").upper()
    updated_label = now_wat.strftime("%a, %d %b %Y · %H:%M %Z").upper()
    new_count = sum(1 for e in events if e.is_new)
    closing_count = sum(1 for e in events if e.status == "Closing Soon")
    africa_count = sum(1 for e in events if _is_africa_event(e))

    short_labels = {
        "Hackathons": "Hackathons",
        "Coding & Computer Competitions": "Coding & CTF",
        "Gaming & Esports Tournaments": "Gaming & Esports",
        "Startup Pitching Events & Demo Days": "Startups & Pitch",
    }

    serialized_events = [
        {
            "id": ev.canonical_url or ev.url,
            "name": ev.name,
            "category": ev.category,
            "category_short": short_labels.get(ev.category, ev.category),
            "start_date": ev.start_date,
            "end_date": ev.end_date,
            "registration_deadline": ev.registration_deadline,
            "dates_line": _format_dates_line(ev),
            "status": ev.status,
            "event_format": ev.event_format,
            "location": ev.location,
            "url": ev.url,
            "summary": ev.summary,
            "is_new": ev.is_new,
            "is_africa": _is_africa_event(ev),
        }
        for ev in events
    ]
    safe_json = json.dumps(serialized_events, ensure_ascii=False).replace("</", r"<\/")
    safe_categories_json = json.dumps(
        [{"name": cat, "short": short_labels.get(cat, cat)} for cat in CATEGORIES],
        ensure_ascii=False,
    ).replace("</", r"<\/")
    safe_title = html.escape(site_title)
    safe_date = html.escape(date_short)
    safe_issue = html.escape(issue_stamp)
    safe_updated = html.escape(updated_label)

    noscript_items: list[str] = []
    for idx, ev in enumerate(events, start=1):
        noscript_items.append(
            f'<li><strong>{idx:02d}. {html.escape(ev.badge)}</strong> '
            f'<a href="{html.escape(ev.url, quote=True)}" target="_blank" rel="noopener noreferrer">'
            f"{html.escape(ev.name)}</a> ({html.escape(ev.status)}) — "
            f"{html.escape(ev.category)} · {html.escape(_format_dates_line(ev))} · "
            f"{html.escape(ev.event_format)} ({html.escape(ev.location)})</li>"
        )
    noscript_html = (
        f"<noscript><div style='max-width:1180px;margin:24px auto;padding:16px;'>"
        f"<h2>Active Listings ({len(events)})</h2><ul>{''.join(noscript_items)}</ul>"
        f"</div></noscript>"
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title}</title>
  <meta name="description" content="Weekly editorial directory of active hackathons, competitive coding, esports tournaments, and startup pitch events — Global/Online and Nigeria & Africa." />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=Instrument+Serif:ital@0;1&family=Space+Grotesk:wght@400;500;600;700&display=swap" rel="stylesheet" />
  <style>
    :root {{
      --bg: #0a0a0a;
      --surface: #121212;
      --surface-alt: #181818;
      --surface-cutout: #f2f2f0;
      --cutout-fg: #0a0a0a;
      --line: #2a2a2a;
      --line-strong: #f2f2f0;
      --text: #f2f2f0;
      --text-secondary: #a3a3a3;
      --text-muted: #737373;
      --inv-bg: #f2f2f0;
      --inv-fg: #0a0a0a;
      --shadow-hard: 5px 5px 0px #2a2a2a;
      --shadow-inv: 5px 5px 0px #f2f2f0;
      --sans: "Space Grotesk", -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      --serif: "Instrument Serif", Georgia, "Times New Roman", serif;
      --mono: "IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }}

    [data-theme="light"] {{
      --bg: #f2f1ed;
      --surface: #ffffff;
      --surface-alt: #e8e7e2;
      --surface-cutout: #0a0a0a;
      --cutout-fg: #f2f1ed;
      --line: #1a1a1a;
      --line-strong: #0a0a0a;
      --text: #0a0a0a;
      --text-secondary: #3f3f3f;
      --text-muted: #666666;
      --inv-bg: #0a0a0a;
      --inv-fg: #f2f1ed;
      --shadow-hard: 5px 5px 0px #0a0a0a;
      --shadow-inv: 5px 5px 0px #737373;
    }}

    *, *::before, *::after {{ box-sizing: border-box; }}

    html {{
      background: var(--bg);
      color: var(--text);
      scroll-behavior: smooth;
    }}

    body {{
      margin: 0;
      font-family: var(--sans);
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
      -webkit-font-smoothing: antialiased;
    }}

    /* Raw Outer Frame */
    .shell {{
      max-width: 1320px;
      margin: 0 auto;
      border-left: 1px solid var(--line);
      border-right: 1px solid var(--line);
      min-height: 100vh;
      display: flex;
      flex-direction: column;
    }}

    /* Sticky Utility Strip */
    .topbar {{
      position: sticky;
      top: 0;
      z-index: 40;
      background: var(--bg);
      border-bottom: 1px solid var(--line);
      display: grid;
      grid-template-columns: 1fr auto auto;
      align-items: stretch;
    }}

    .top-cell {{
      padding: 11px 18px;
      font-family: var(--mono);
      font-size: 11.5px;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      display: flex;
      align-items: center;
      gap: 10px;
    }}

    .top-cell + .top-cell {{
      border-left: 1px solid var(--line);
    }}

    .brand-link {{
      color: var(--text);
      text-decoration: none;
      font-weight: 600;
      display: inline-flex;
      align-items: center;
      gap: 10px;
    }}

    .brand-sq {{
      width: 10px;
      height: 10px;
      background: var(--text);
      display: inline-block;
    }}

    .theme-btn {{
      background: transparent;
      color: var(--text);
      border: none;
      padding: 11px 18px;
      font-family: var(--mono);
      font-size: 11.5px;
      font-weight: 600;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      cursor: pointer;
      border-left: 1px solid var(--line);
      transition: background 0.12s ease, color 0.12s ease;
    }}

    .theme-btn:hover {{
      background: var(--inv-bg);
      color: var(--inv-fg);
    }}

    /* Oversized Editorial Masthead */
    .masthead {{
      position: relative;
      display: grid;
      grid-template-columns: minmax(0, 1.85fr) minmax(260px, 0.85fr);
      border-bottom: 2px solid var(--line-strong);
      background: var(--bg);
    }}

    .masthead-left {{
      padding: 40px 28px 36px;
      border-right: 1px solid var(--line);
      position: relative;
    }}

    .issue-sticker {{
      position: absolute;
      top: 18px;
      right: 22px;
      background: var(--surface-cutout);
      color: var(--cutout-fg);
      font-family: var(--mono);
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.1em;
      padding: 6px 12px;
      border: 1px solid var(--line-strong);
      transform: rotate(2.5deg);
      box-shadow: var(--shadow-hard);
      z-index: 3;
    }}

    .kicker {{
      font-family: var(--mono);
      font-size: 11.5px;
      text-transform: uppercase;
      letter-spacing: 0.12em;
      color: var(--text-muted);
      margin-bottom: 14px;
    }}

    .masthead-title {{
      margin: 0;
      font-size: clamp(2.6rem, 6.8vw, 5.4rem);
      line-height: 0.94;
      letter-spacing: -0.04em;
      font-weight: 700;
      text-transform: uppercase;
    }}

    .masthead-title .serif-mix {{
      font-family: var(--serif);
      font-style: italic;
      font-weight: 400;
      text-transform: none;
      letter-spacing: -0.02em;
      font-size: 1.12em;
      padding: 0 4px;
    }}

    .masthead-title .outline-word {{
      color: transparent;
      -webkit-text-stroke: 1.5px var(--text);
    }}

    .masthead-deck {{
      margin: 22px 0 0;
      max-width: 560px;
      font-size: 15px;
      color: var(--text-secondary);
      line-height: 1.5;
    }}

    /* Cut-Out Ledger on Masthead Right */
    .masthead-right {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      grid-template-rows: 1fr 1fr;
      background: var(--surface);
    }}

    .ledger-cell {{
      padding: 20px 18px;
      border-bottom: 1px solid var(--line);
      border-right: 1px solid var(--line);
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      gap: 12px;
    }}

    .ledger-cell:nth-child(2n) {{ border-right: none; }}
    .ledger-cell:nth-child(n+3) {{ border-bottom: none; }}

    .ledger-cell.cutout {{
      background: var(--surface-cutout);
      color: var(--cutout-fg);
    }}

    .ledger-label {{
      font-family: var(--mono);
      font-size: 10.5px;
      letter-spacing: 0.1em;
      text-transform: uppercase;
      opacity: 0.72;
    }}

    .ledger-num {{
      font-family: var(--sans);
      font-size: clamp(2rem, 3.4vw, 3rem);
      font-weight: 700;
      line-height: 1;
      letter-spacing: -0.04em;
    }}

    /* Raw Category Index Bar */
    .cat-strip {{
      display: flex;
      border-bottom: 1px solid var(--line);
      overflow-x: auto;
      scrollbar-width: none;
      background: var(--surface);
    }}

    .cat-strip::-webkit-scrollbar {{ display: none; }}

    .tab-btn {{
      flex: 1 0 auto;
      background: transparent;
      border: none;
      border-right: 1px solid var(--line);
      color: var(--text-secondary);
      padding: 14px 18px;
      font-family: var(--mono);
      font-size: 12px;
      font-weight: 500;
      letter-spacing: 0.05em;
      text-transform: uppercase;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      transition: background 0.12s ease, color 0.12s ease;
    }}

    .tab-btn:last-child {{ border-right: none; }}

    .tab-btn:hover {{
      background: var(--surface-alt);
      color: var(--text);
    }}

    .tab-btn.active {{
      background: var(--inv-bg);
      color: var(--inv-fg);
      font-weight: 600;
    }}

    .tab-num {{
      opacity: 0.55;
      margin-right: 6px;
    }}

    .tab-count {{
      font-size: 11px;
      padding: 1px 6px;
      border: 1px solid currentColor;
    }}

    /* Overlapping Cut-Out Toolbar */
    .toolbar-wrap {{
      padding: 20px 24px;
      border-bottom: 1px solid var(--line);
      background: var(--bg);
      display: flex;
      flex-direction: column;
      gap: 14px;
    }}

    .toolbar-top {{
      display: flex;
      align-items: stretch;
      gap: 12px;
      flex-wrap: wrap;
    }}

    .search-box {{
      position: relative;
      flex: 1 1 300px;
      display: flex;
      align-items: center;
      border: 1px solid var(--line-strong);
      background: var(--surface);
      box-shadow: var(--shadow-hard);
    }}

    .search-prefix {{
      font-family: var(--mono);
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.08em;
      padding: 0 12px;
      height: 100%;
      display: inline-flex;
      align-items: center;
      border-right: 1px solid var(--line);
      color: var(--text-muted);
      user-select: none;
    }}

    .search-input {{
      flex: 1;
      height: 40px;
      border: none;
      background: transparent;
      color: var(--text);
      padding: 0 40px 0 14px;
      font-family: var(--mono);
      font-size: 13px;
      outline: none;
    }}

    .search-input::placeholder {{ color: var(--text-muted); }}

    .kbd-hint {{
      position: absolute;
      right: 10px;
      font-family: var(--mono);
      font-size: 11px;
      padding: 1px 6px;
      border: 1px solid var(--line);
      color: var(--text-muted);
      pointer-events: none;
    }}

    .view-toggle {{
      display: inline-flex;
      border: 1px solid var(--line-strong);
      background: var(--surface);
      box-shadow: var(--shadow-hard);
    }}

    .view-btn {{
      background: transparent;
      border: none;
      color: var(--text-secondary);
      padding: 0 14px;
      height: 40px;
      font-family: var(--mono);
      font-size: 11.5px;
      font-weight: 600;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }}

    .view-btn + .view-btn {{ border-left: 1px solid var(--line); }}

    .view-btn.active {{
      background: var(--inv-bg);
      color: var(--inv-fg);
    }}

    .filters-row {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }}

    .chips {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }}

    .chip-btn {{
      border: 1px solid var(--line);
      background: var(--surface);
      color: var(--text-secondary);
      padding: 6px 11px;
      font-family: var(--mono);
      font-size: 11.5px;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 7px;
      transition: all 0.1s ease;
    }}

    .chip-btn:hover {{
      border-color: var(--line-strong);
      color: var(--text);
    }}

    .chip-btn.active {{
      background: var(--inv-bg);
      color: var(--inv-fg);
      border-color: var(--inv-bg);
      font-weight: 600;
    }}

    .results-meta {{
      font-family: var(--mono);
      font-size: 11.5px;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--text-muted);
    }}

    /* RAW GRID VIEW (Zero-gap architectural grid with hairline borders) */
    .listings {{
      flex: 1 0 auto;
    }}

    .listings.view-grid {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      background: var(--line);
      gap: 1px;
      border-bottom: 1px solid var(--line);
    }}

    .card {{
      position: relative;
      background: var(--bg);
      padding: 26px 24px 22px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      gap: 20px;
      transition: background 0.12s ease;
    }}

    .card:hover {{
      background: var(--surface);
    }}

    /* Cut-Out Lead Feature Card (first visible item in grid mode) */
    .listings.view-grid .card.is-lead {{
      grid-column: 1 / -1;
      background: var(--surface);
      display: grid;
      grid-template-columns: minmax(0, 1.5fr) minmax(260px, 0.9fr);
      gap: 28px;
      padding: 32px 28px;
      border-bottom: 2px solid var(--line-strong);
    }}

    .listings.view-grid .card.is-lead .card-title {{
      font-size: clamp(1.65rem, 3vw, 2.35rem);
      line-height: 1.08;
    }}

    .listings.view-grid .card.is-lead .card-bottom {{
      border-top: none;
      border-left: 1px solid var(--line);
      padding-top: 0;
      padding-left: 24px;
      flex-direction: column;
      align-items: flex-start;
      justify-content: space-between;
    }}

    .card-header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 12px;
      margin-bottom: 14px;
    }}

    .index-cluster {{
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
    }}

    .idx-num {{
      font-family: var(--serif);
      font-style: italic;
      font-size: 26px;
      line-height: 1;
      color: var(--text-muted);
      margin-right: 4px;
    }}

    .cat-tag {{
      font-family: var(--mono);
      font-size: 10.5px;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--text-secondary);
      border: 1px solid var(--line);
      padding: 2px 7px;
    }}

    .stamp-new {{
      font-family: var(--mono);
      font-size: 10px;
      font-weight: 600;
      letter-spacing: 0.1em;
      text-transform: uppercase;
      background: var(--inv-bg);
      color: var(--inv-fg);
      padding: 3px 7px;
    }}

    .stamp-status {{
      font-family: var(--mono);
      font-size: 10px;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      padding: 2px 7px;
      border: 1px dashed var(--text-muted);
      color: var(--text-secondary);
    }}

    .stamp-status.closing {{
      border-style: solid;
      border-color: var(--line-strong);
      color: var(--text);
      font-weight: 600;
    }}

    .save-btn {{
      background: transparent;
      border: 1px solid var(--line);
      color: var(--text-muted);
      padding: 5px 9px;
      font-family: var(--mono);
      font-size: 10.5px;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 5px;
      flex-shrink: 0;
      transition: all 0.1s ease;
    }}

    .save-btn:hover, .save-btn.saved {{
      border-color: var(--line-strong);
      color: var(--text);
    }}

    .save-btn.saved {{
      background: var(--inv-bg);
      color: var(--inv-fg);
    }}

    .card-title {{
      margin: 0 0 10px 0;
      font-size: 20px;
      font-weight: 700;
      letter-spacing: -0.025em;
      line-height: 1.2;
    }}

    .card-title a {{
      color: var(--text);
      text-decoration: none;
    }}

    .card-title a:hover {{
      text-decoration: underline;
      text-underline-offset: 4px;
      text-decoration-thickness: 2px;
    }}

    .card-summary {{
      margin: 0;
      font-size: 14px;
      color: var(--text-secondary);
      line-height: 1.55;
    }}

    .card-bottom {{
      padding-top: 16px;
      border-top: 1px solid var(--line);
      display: flex;
      justify-content: space-between;
      align-items: flex-end;
      gap: 14px;
    }}

    .meta-table {{
      display: flex;
      flex-direction: column;
      gap: 5px;
      font-family: var(--mono);
      font-size: 11.5px;
      color: var(--text-muted);
      min-width: 0;
    }}

    .meta-row {{
      display: flex;
      gap: 8px;
      align-items: baseline;
    }}

    .meta-key {{
      color: var(--text-muted);
      opacity: 0.7;
      min-width: 48px;
      text-transform: uppercase;
      font-size: 10px;
      letter-spacing: 0.08em;
    }}

    .meta-val {{
      color: var(--text-secondary);
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }}

    .cta-link {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 9px 15px;
      background: var(--inv-bg);
      color: var(--inv-fg);
      border: 1px solid var(--line-strong);
      text-decoration: none;
      font-family: var(--mono);
      font-size: 11.5px;
      font-weight: 600;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      white-space: nowrap;
      flex-shrink: 0;
      transition: transform 0.1s ease, box-shadow 0.1s ease;
    }}

    .cta-link:hover {{
      transform: translate(-2px, -2px);
      box-shadow: 4px 4px 0px var(--text-muted);
    }}

    /* RAW INDEX (LIST) VIEW */
    .listings.view-list {{
      display: flex;
      flex-direction: column;
      border-bottom: 1px solid var(--line);
    }}

    .listings.view-list .card {{
      padding: 16px 24px;
      flex-direction: row;
      align-items: center;
      justify-content: space-between;
      gap: 20px;
      border-bottom: 1px solid var(--line);
    }}

    .listings.view-list .card:last-child {{ border-bottom: none; }}

    .listings.view-list .card-body {{
      flex: 1 1 auto;
      min-width: 0;
    }}

    .listings.view-list .card-header {{
      margin-bottom: 6px;
      justify-content: flex-start;
    }}

    .listings.view-list .card-header .save-btn {{ display: none; }}

    .listings.view-list .card-title {{ font-size: 17px; margin-bottom: 4px; }}

    .listings.view-list .card-bottom {{
      padding-top: 0;
      border-top: none;
      align-items: center;
      flex-shrink: 0;
      gap: 10px;
    }}

    .listings.view-list .meta-table {{
      max-width: 260px;
      margin-right: 8px;
    }}

    .list-save-btn {{ display: none; }}
    .listings.view-list .list-save-btn {{ display: inline-flex; }}

    /* Empty state */
    .empty-state {{
      grid-column: 1 / -1;
      background: var(--bg);
      padding: 72px 24px;
      text-align: center;
    }}

    .empty-state h3 {{
      margin: 0 0 10px;
      font-family: var(--serif);
      font-style: italic;
      font-size: 32px;
      font-weight: 400;
    }}

    .empty-state p {{
      margin: 0 0 18px;
      font-family: var(--mono);
      font-size: 12.5px;
      color: var(--text-muted);
    }}

    .reset-btn {{
      background: var(--inv-bg);
      color: var(--inv-fg);
      border: 1px solid var(--line-strong);
      padding: 9px 18px;
      font-family: var(--mono);
      font-size: 11.5px;
      font-weight: 600;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      cursor: pointer;
    }}

    /* UNCONVENTIONAL TABLE-OF-CONTENTS FOOTER */
    .toc-footer {{
      border-top: 2px solid var(--line-strong);
      background: var(--surface);
      margin-top: auto;
    }}

    .toc-banner {{
      padding: 20px 24px;
      border-bottom: 1px solid var(--line);
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      flex-wrap: wrap;
      gap: 12px;
    }}

    .toc-heading {{
      font-family: var(--serif);
      font-style: italic;
      font-size: clamp(1.8rem, 3.5vw, 2.6rem);
      line-height: 1;
      margin: 0;
    }}

    .toc-sub {{
      font-family: var(--mono);
      font-size: 11.5px;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--text-muted);
    }}

    .toc-grid {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
    }}

    .toc-col {{
      padding: 24px;
      border-right: 1px solid var(--line);
    }}

    .toc-col:last-child {{ border-right: none; }}

    .toc-col-title {{
      font-family: var(--mono);
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.12em;
      text-transform: uppercase;
      color: var(--text-muted);
      margin: 0 0 14px 0;
      padding-bottom: 8px;
      border-bottom: 1px solid var(--line);
    }}

    .toc-list {{
      list-style: none;
      margin: 0;
      padding: 0;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }}

    .toc-link {{
      width: 100%;
      background: transparent;
      border: none;
      padding: 4px 0;
      color: var(--text-secondary);
      font-family: var(--mono);
      font-size: 12px;
      text-align: left;
      cursor: pointer;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      text-decoration: none;
    }}

    .toc-link:hover {{
      color: var(--text);
    }}

    .toc-dots {{
      flex: 1;
      border-bottom: 1px dotted var(--line);
      margin: 0 6px;
    }}

    .colophon-text {{
      font-family: var(--mono);
      font-size: 12px;
      color: var(--text-secondary);
      line-height: 1.65;
      margin: 0 0 16px 0;
    }}

    .top-anchor {{
      display: inline-block;
      font-family: var(--mono);
      font-size: 11.5px;
      font-weight: 600;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--inv-fg);
      background: var(--inv-bg);
      padding: 7px 14px;
      text-decoration: none;
    }}

    .toc-bottom {{
      border-top: 1px solid var(--line);
      padding: 12px 24px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 10px;
      font-family: var(--mono);
      font-size: 11px;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      color: var(--text-muted);
    }}

    @media (max-width: 960px) {{
      .masthead {{ grid-template-columns: 1fr; }}
      .masthead-left {{ border-right: none; border-bottom: 1px solid var(--line); }}
      .listings.view-grid {{ grid-template-columns: 1fr; }}
      .listings.view-grid .card.is-lead {{
        grid-template-columns: 1fr;
        gap: 18px;
      }}
      .listings.view-grid .card.is-lead .card-bottom {{
        border-left: none;
        border-top: 1px solid var(--line);
        padding-left: 0;
        padding-top: 16px;
        flex-direction: row;
        align-items: flex-end;
      }}
      .toc-grid {{ grid-template-columns: 1fr; }}
      .toc-col {{ border-right: none; border-bottom: 1px solid var(--line); }}
      .toc-col:last-child {{ border-bottom: none; }}
    }}

    @media (max-width: 720px) {{
      .topbar {{ grid-template-columns: 1fr auto; }}
      .top-date-cell {{ display: none; }}
      .issue-sticker {{ position: static; display: inline-block; margin-bottom: 14px; transform: rotate(-1.5deg); }}
      .masthead-left {{ padding: 26px 18px; }}
      .toolbar-wrap {{ padding: 16px; }}
      .card {{ padding: 20px 18px; }}
      .listings.view-list .card {{
        flex-direction: column;
        align-items: stretch;
        gap: 14px;
      }}
      .listings.view-list .card-bottom {{
        border-top: 1px solid var(--line);
        padding-top: 14px;
        justify-content: space-between;
      }}
      .listings.view-list .meta-table {{ max-width: none; }}
      .kbd-hint {{ display: none; }}
    }}
  </style>
</head>
<body id="top">
  <div class="shell">
    <nav class="topbar" aria-label="Primary">
      <div class="top-cell">
        <a class="brand-link" href="#top">
          <span class="brand-sq" aria-hidden="true"></span>
          <span>{safe_title}</span>
        </a>
      </div>
      <div class="top-cell top-date-cell">REV {safe_date}</div>
      <button id="theme-toggle" class="theme-btn" type="button" aria-label="Toggle color theme">PAPER</button>
    </nav>

    <header class="masthead">
      <div class="masthead-left">
        <div class="issue-sticker">{safe_issue}</div>
        <div class="kicker">INDEX // GLOBAL ONLINE + NIGERIA &amp; AFRICA</div>
        <h1 class="masthead-title">
          WEEKLY<br />
          <span class="serif-mix">Opportunity</span> <span class="outline-word">RADAR</span>
        </h1>
        <p class="masthead-deck">
          Curated directory of active hackathons, competitive coding contests, esports tournaments, and startup pitch events. Refreshed every Monday; expired listings purged.
        </p>
      </div>

      <div class="masthead-right" aria-label="Directory metrics">
        <div class="ledger-cell cutout">
          <span class="ledger-label">01 // ACTIVE</span>
          <span id="stat-active" class="ledger-num">{len(events):02d}</span>
        </div>
        <div class="ledger-cell">
          <span class="ledger-label">02 // NEW THIS WK</span>
          <span id="stat-new" class="ledger-num">{new_count:02d}</span>
        </div>
        <div class="ledger-cell">
          <span class="ledger-label">03 // CLOSING SOON</span>
          <span id="stat-closing" class="ledger-num">{closing_count:02d}</span>
        </div>
        <div class="ledger-cell">
          <span class="ledger-label">04 // NG &amp; AFRICA</span>
          <span id="stat-africa" class="ledger-num">{africa_count:02d}</span>
        </div>
      </div>
    </header>

    <div id="category-tabs" class="cat-strip" role="tablist" aria-label="Categories"></div>

    <section class="toolbar-wrap" aria-label="Search and filters">
      <div class="toolbar-top">
        <div class="search-box">
          <span class="search-prefix">FIND //</span>
          <input
            id="search-input"
            class="search-input"
            type="search"
            placeholder="Search title, city, stack, prize..."
            autocomplete="off"
          />
          <span class="kbd-hint" aria-hidden="true">/</span>
        </div>

        <div class="view-toggle" role="group" aria-label="Layout mode">
          <button id="view-grid-btn" class="view-btn active" type="button">GRID</button>
          <button id="view-list-btn" class="view-btn" type="button">INDEX</button>
        </div>
      </div>

      <div class="filters-row">
        <div id="quick-chips" class="chips"></div>
        <div id="results-count" class="results-meta"></div>
      </div>
    </section>

    <main id="events-grid" class="listings view-grid" aria-live="polite"></main>

    <footer class="toc-footer">
      <div class="toc-banner">
        <h2 class="toc-heading">Table of Contents</h2>
        <span class="toc-sub">EDITION {safe_date} · {len(events)} VERIFIED ENTRIES</span>
      </div>

      <div class="toc-grid">
        <div class="toc-col">
          <h3 class="toc-col-title">§ 01 // SECTIONS</h3>
          <ul id="toc-categories" class="toc-list"></ul>
        </div>

        <div class="toc-col">
          <h3 class="toc-col-title">§ 02 // QUICK CUTS</h3>
          <ul id="toc-filters" class="toc-list"></ul>
        </div>

        <div class="toc-col">
          <h3 class="toc-col-title">§ 03 // COLOPHON</h3>
          <p class="colophon-text">
            {safe_title} tracks open builders' opportunities across software, competitive programming, gaming, and venture pitch stages. Updated weekly on Mondays at 08:00 WAT.
          </p>
          <a class="top-anchor" href="#top">↑ BACK TO TOP</a>
        </div>
      </div>

      <div class="toc-bottom">
        <span>{safe_title}</span>
        <span>LAST REFRESH // {safe_updated}</span>
      </div>
    </footer>
  </div>

  {noscript_html}

  <script id="events-data" type="application/json">{safe_json}</script>
  <script id="categories-data" type="application/json">{safe_categories_json}</script>
  <script>
    (() => {{
      const RAW_EVENTS = JSON.parse(document.getElementById("events-data").textContent || "[]");
      const CATEGORIES = JSON.parse(document.getElementById("categories-data").textContent || "[]");
      const SAVED_KEY = "hacksearch_saved_events_v1";
      const THEME_KEY = "hacksearch_theme_v3";
      const VIEW_KEY = "hacksearch_view_v1";

      // Real-time client-side expiry guard so ended events hide automatically mid-week
      function parseIsoDate(s) {{
        if (!s || typeof s !== "string") return null;
        const m = s.match(/^(\\d{{4}})-(\\d{{2}})-(\\d{{2}})/);
        if (!m) return null;
        return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
      }}

      const nowLocal = new Date();
      const todayStart = new Date(nowLocal.getFullYear(), nowLocal.getMonth(), nowLocal.getDate());
      const msPerDay = 86400000;

      const EVENTS = RAW_EVENTS.filter(ev => {{
        const due = parseIsoDate(ev.registration_deadline);
        const end = parseIsoDate(ev.end_date);
        const start = parseIsoDate(ev.start_date);
        if (due && due < todayStart) return false;
        if (end && end < todayStart) return false;
        if (!due && !end && start && start < todayStart) return false;
        return true;
      }}).map(ev => {{
        const due = parseIsoDate(ev.registration_deadline);
        const end = parseIsoDate(ev.end_date);
        const start = parseIsoDate(ev.start_date);
        const copy = {{ ...ev }};
        const daysUntil = dt => (dt ? Math.round((dt - todayStart) / msPerDay) : null);
        const dDue = daysUntil(due);
        const dEnd = daysUntil(end);
        const dStart = daysUntil(start);
        if ((dDue !== null && dDue >= 0 && dDue <= 7) || (dEnd !== null && dEnd >= 0 && dEnd <= 7)) {{
          copy.status = "Closing Soon";
        }} else if (start && end && start <= todayStart && todayStart <= end) {{
          copy.status = "Ongoing";
        }} else if (dStart !== null && dStart >= 0 && dStart <= 7) {{
          copy.status = "Closing Soon";
        }}
        return copy;
      }});

      const setStat = (id, val) => {{
        const el = document.getElementById(id);
        if (el) el.textContent = String(val).padStart(2, "0");
      }};
      setStat("stat-active", EVENTS.length);
      setStat("stat-new", EVENTS.filter(e => e.is_new).length);
      setStat("stat-closing", EVENTS.filter(e => e.status === "Closing Soon").length);
      setStat("stat-africa", EVENTS.filter(e => e.is_africa).length);

      let savedIds = new Set();
      try {{
        savedIds = new Set(JSON.parse(localStorage.getItem(SAVED_KEY) || "[]"));
      }} catch {{}}

      const state = {{
        query: "",
        category: "All",
        chip: "all",
        view: localStorage.getItem(VIEW_KEY) === "list" ? "list" : "grid",
      }};

      const elGrid = document.getElementById("events-grid");
      const elTabs = document.getElementById("category-tabs");
      const elChips = document.getElementById("quick-chips");
      const elSearch = document.getElementById("search-input");
      const elCount = document.getElementById("results-count");
      const elThemeBtn = document.getElementById("theme-toggle");
      const elGridBtn = document.getElementById("view-grid-btn");
      const elListBtn = document.getElementById("view-list-btn");
      const elTocCats = document.getElementById("toc-categories");
      const elTocFilters = document.getElementById("toc-filters");

      function esc(str) {{
        return String(str ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");
      }}

      function pad2(n) {{
        return String(n).padStart(2, "0");
      }}

      function applyTheme(theme) {{
        if (theme === "light") {{
          document.documentElement.setAttribute("data-theme", "light");
          elThemeBtn.textContent = "INK";
        }} else {{
          document.documentElement.removeAttribute("data-theme");
          elThemeBtn.textContent = "PAPER";
        }}
      }}

      applyTheme(localStorage.getItem(THEME_KEY) || "dark");

      elThemeBtn.addEventListener("click", () => {{
        const isLight = document.documentElement.getAttribute("data-theme") === "light";
        const next = isLight ? "dark" : "light";
        localStorage.setItem(THEME_KEY, next);
        applyTheme(next);
      }});

      function applyView(view) {{
        state.view = view;
        localStorage.setItem(VIEW_KEY, view);
        elGrid.classList.toggle("view-grid", view === "grid");
        elGrid.classList.toggle("view-list", view === "list");
        elGridBtn.classList.toggle("active", view === "grid");
        elListBtn.classList.toggle("active", view === "list");
      }}

      elGridBtn.addEventListener("click", () => applyView("grid"));
      elListBtn.addEventListener("click", () => applyView("list"));

      document.addEventListener("keydown", e => {{
        if (e.key === "/" && document.activeElement !== elSearch && !e.metaKey && !e.ctrlKey) {{
          e.preventDefault();
          elSearch.focus();
        }} else if (e.key === "Escape" && document.activeElement === elSearch) {{
          if (elSearch.value) {{
            elSearch.value = "";
            state.query = "";
            renderGrid();
          }} else {{
            elSearch.blur();
          }}
        }}
      }});

      function persistSaved() {{
        try {{
          localStorage.setItem(SAVED_KEY, JSON.stringify([...savedIds]));
        }} catch {{}}
      }}

      function matchesChip(ev, chip) {{
        if (chip === "new") return ev.is_new;
        if (chip === "closing") return ev.status === "Closing Soon";
        if (chip === "africa") return ev.is_africa;
        if (chip === "online") return ev.event_format === "Online";
        if (chip === "saved") return savedIds.has(ev.id);
        return true;
      }}

      function matchesQuery(ev, q) {{
        if (!q) return true;
        const hay = `${{ev.name}} ${{ev.category}} ${{ev.location}} ${{ev.event_format}} ${{ev.summary}} ${{ev.status}}`.toLowerCase();
        return q.split(/\\s+/).every(token => hay.includes(token));
      }}

      function getCategoryCounts() {{
        const counts = {{ All: EVENTS.length }};
        for (const ev of EVENTS) {{
          counts[ev.category] = (counts[ev.category] || 0) + 1;
        }}
        return counts;
      }}

      function renderTabs() {{
        const counts = getCategoryCounts();
        const tabs = [{{ name: "All", short: "All" }}, ...CATEGORIES];
        elTabs.innerHTML = tabs
          .map((t, i) => {{
            const active = state.category === t.name ? "active" : "";
            const c = counts[t.name] || 0;
            return `<button type="button" role="tab" aria-selected="${{state.category === t.name}}" class="tab-btn ${{active}}" data-cat="${{esc(t.name)}}"><span><span class="tab-num">${{pad2(i + 1)}}</span>${{esc(t.short)}}</span><span class="tab-count">${{pad2(c)}}</span></button>`;
          }})
          .join("");

        elTocCats.innerHTML = tabs
          .map((t, i) => {{
            const c = counts[t.name] || 0;
            return `<li><button type="button" class="toc-link" data-toc-cat="${{esc(t.name)}}"><span>${{pad2(i + 1)}} · ${{esc(t.short)}}</span><span class="toc-dots"></span><span>${{pad2(c)}}</span></button></li>`;
          }})
          .join("");
      }}

      function renderChips() {{
        const chipDefs = [
          {{ id: "all", label: "All" }},
          {{ id: "new", label: "New", count: EVENTS.filter(e => e.is_new).length }},
          {{ id: "closing", label: "Closing Soon", count: EVENTS.filter(e => e.status === "Closing Soon").length }},
          {{ id: "africa", label: "Nigeria & Africa", count: EVENTS.filter(e => e.is_africa).length }},
          {{ id: "online", label: "Online", count: EVENTS.filter(e => e.event_format === "Online").length }},
          {{ id: "saved", label: "Saved", count: EVENTS.filter(e => savedIds.has(e.id)).length }},
        ];
        elChips.innerHTML = chipDefs
          .map(ch => {{
            const active = state.chip === ch.id ? "active" : "";
            const countTxt = typeof ch.count === "number" ? `[${{pad2(ch.count)}}]` : "";
            return `<button type="button" class="chip-btn ${{active}}" data-chip="${{ch.id}}">${{ch.label}} ${{countTxt}}</button>`;
          }})
          .join("");

        elTocFilters.innerHTML = chipDefs
          .filter(ch => ch.id !== "all")
          .map(ch => `<li><button type="button" class="toc-link" data-toc-chip="${{ch.id}}"><span>${{ch.label}}</span><span class="toc-dots"></span><span>${{pad2(ch.count)}}</span></button></li>`)
          .join("");
      }}

      function renderGrid() {{
        const q = state.query.trim().toLowerCase();
        const filtered = EVENTS.filter(ev => {{
          if (state.category !== "All" && ev.category !== state.category) return false;
          if (!matchesChip(ev, state.chip)) return false;
          return matchesQuery(ev, q);
        }});

        elCount.textContent = `SHOWING ${{pad2(filtered.length)}} OF ${{pad2(EVENTS.length)}}`;

        if (!filtered.length) {{
          elGrid.innerHTML = `
            <div class="empty-state">
              <h3>Nothing in this cut.</h3>
              <p>NO ENTRIES MATCH YOUR ACTIVE QUERY OR FILTER SELECTION.</p>
              <button type="button" class="reset-btn" id="reset-filters-btn">RESET FILTERS</button>
            </div>`;
          return;
        }}

        elGrid.innerHTML = filtered
          .map((ev, idx) => {{
            const isSaved = savedIds.has(ev.id);
            const saveLabel = isSaved ? "SAVED" : "SAVE";
            const newTag = ev.is_new ? '<span class="stamp-new">NEW</span>' : "";
            const statusCls = ev.status === "Closing Soon" ? "closing" : "";
            const summaryHtml = ev.summary ? `<p class="card-summary">${{esc(ev.summary)}}</p>` : "";
            const leadCls = idx === 0 && filtered.length > 2 ? "is-lead" : "";
            return `
              <article class="card ${{leadCls}}">
                <div class="card-body">
                  <div class="card-header">
                    <div class="index-cluster">
                      <span class="idx-num">${{pad2(idx + 1)}}</span>
                      <span class="cat-tag">${{esc(ev.category_short)}}</span>
                      ${{newTag}}
                      <span class="stamp-status ${{statusCls}}">${{esc(ev.status)}}</span>
                    </div>
                    <button type="button" class="save-btn ${{isSaved ? "saved" : ""}}" data-save-id="${{esc(ev.id)}}">${{saveLabel}}</button>
                  </div>
                  <h2 class="card-title">
                    <a href="${{esc(ev.url)}}" target="_blank" rel="noopener noreferrer">${{esc(ev.name)}}</a>
                  </h2>
                  ${{summaryHtml}}
                </div>
                <div class="card-bottom">
                  <div class="meta-table">
                    <div class="meta-row">
                      <span class="meta-key">WHEN</span>
                      <span class="meta-val" title="${{esc(ev.dates_line)}}">${{esc(ev.dates_line)}}</span>
                    </div>
                    <div class="meta-row">
                      <span class="meta-key">WHERE</span>
                      <span class="meta-val" title="${{esc(ev.event_format)}} · ${{esc(ev.location)}}">${{esc(ev.event_format)}} · ${{esc(ev.location)}}</span>
                    </div>
                  </div>
                  <button type="button" class="save-btn list-save-btn ${{isSaved ? "saved" : ""}}" data-save-id="${{esc(ev.id)}}">${{saveLabel}}</button>
                  <a class="cta-link" href="${{esc(ev.url)}}" target="_blank" rel="noopener noreferrer">REGISTER ↗</a>
                </div>
              </article>
            `;
          }})
          .join("");
      }}

      elTabs.addEventListener("click", e => {{
        const btn = e.target.closest("[data-cat]");
        if (!btn) return;
        state.category = btn.getAttribute("data-cat");
        renderTabs();
        renderGrid();
      }});

      elChips.addEventListener("click", e => {{
        const btn = e.target.closest("[data-chip]");
        if (!btn) return;
        state.chip = btn.getAttribute("data-chip");
        renderChips();
        renderGrid();
      }});

      elTocCats.addEventListener("click", e => {{
        const btn = e.target.closest("[data-toc-cat]");
        if (!btn) return;
        state.category = btn.getAttribute("data-toc-cat");
        state.chip = "all";
        renderTabs();
        renderChips();
        renderGrid();
        window.scrollTo({{ top: 0, behavior: "smooth" }});
      }});

      elTocFilters.addEventListener("click", e => {{
        const btn = e.target.closest("[data-toc-chip]");
        if (!btn) return;
        state.category = "All";
        state.chip = btn.getAttribute("data-toc-chip");
        renderTabs();
        renderChips();
        renderGrid();
        window.scrollTo({{ top: 0, behavior: "smooth" }});
      }});

      elSearch.addEventListener("input", e => {{
        state.query = e.target.value;
        renderGrid();
      }});

      elGrid.addEventListener("click", e => {{
        if (e.target.id === "reset-filters-btn") {{
          state.query = "";
          state.category = "All";
          state.chip = "all";
          elSearch.value = "";
          renderTabs();
          renderChips();
          renderGrid();
          return;
        }}
        const btn = e.target.closest("[data-save-id]");
        if (!btn) return;
        const id = btn.getAttribute("data-save-id");
        if (savedIds.has(id)) {{
          savedIds.delete(id);
        }} else {{
          savedIds.add(id);
        }}
        persistSaved();
        renderChips();
        renderGrid();
      }});

      applyView(state.view);
      renderTabs();
      renderChips();
      renderGrid();
    }})();
  </script>
</body>
</html>
"""


def save_webpage_html(
    path: Path,
    html_content: str,
    logger: logging.Logger,
) -> None:
    """Atomically write the generated static webpage (e.g. `index.html`)."""
    tmp_path = path.with_suffix(".html.tmp")
    tmp_path.write_text(html_content, encoding="utf-8")
    tmp_path.replace(path)
    logger.info("Updated webpage at %s (%d bytes).", path, len(html_content.encode("utf-8")))


# ---------------------------------------------------------------------------
# CLI & Main Orchestration
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Automated weekly tech, gaming & startup event-tracking dashboard generator."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run search and Gemini extraction, print preview, and skip updating index.html/seen_events.json.",
    )
    parser.add_argument(
        "--save-preview",
        type=Path,
        default=None,
        help="Optional path to save the rendered HTML dashboard for local inspection (e.g. preview.html).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = Config.from_env()
    logger = configure_logging(config.log_level)

    try:
        config.validate(dry_run=args.dry_run)
    except ValueError as exc:
        logger.error("Configuration error: %s", exc)
        return 1

    now_wat = datetime.now(tz=WAT)
    today = now_wat.date()
    logger.info(
        "=== Weekly Event Tracker Run (%s, dry_run=%s) ===",
        now_wat.strftime("%Y-%m-%d %H:%M %Z"),
        args.dry_run,
    )

    # 1. Search web across all 4 categories
    raw_results = collect_raw_search_results(config=config, today=today, logger=logger)
    if not raw_results:
        logger.error("Web search returned 0 results across all queries.")
        return 1

    # 2. Extract candidate events from snippets, then verify each live webpage & dates
    candidates = extract_events_with_gemini(
        raw_results=raw_results,
        config=config,
        now_wat=now_wat,
        logger=logger,
    )
    events = verify_events_live(
        candidates=candidates,
        config=config,
        now_wat=now_wat,
        logger=logger,
    )

    # 3. Compare with history (`seen_events.json`) and tag [NEW] vs [STILL OPEN]
    seen_history = load_seen_events(config.seen_events_path, logger=logger)
    events, updated_history = apply_history_and_sort(
        events=events,
        seen_history=seen_history,
        today=today,
        retention_days=config.seen_retention_days,
    )

    rendered_html = render_webpage_html(
        events=events,
        now_wat=now_wat,
        site_title=config.site_title,
    )

    # 4. Optional local HTML preview export
    if args.save_preview:
        save_webpage_html(args.save_preview, rendered_html, logger=logger)

    # 5. Dry-run preview
    if args.dry_run:
        print("\n" + render_plain_text(events, now_wat) + "\n")
        logger.info(
            "Dry run complete: %d active events verified. %s and %s were not modified.",
            len(events),
            config.output_html_path,
            config.seen_events_path,
        )
        return 0

    if not events and not config.update_on_empty:
        logger.warning(
            "0 active events verified and UPDATE_ON_EMPTY=false; preserving existing %s.",
            config.output_html_path,
        )
        return 0

    # 6. Write updated index.html & persist seen_events.json
    save_webpage_html(config.output_html_path, rendered_html, logger=logger)
    save_seen_events(config.seen_events_path, updated_history, logger=logger)

    logger.info("=== Weekly Event Tracker completed cleanly (%d events) ===", len(events))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
