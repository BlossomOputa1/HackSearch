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

    logger.info("Validated %d active, deduplicated events.", len(valid_events))
    return valid_events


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
    Generate a self-contained, interactive static `index.html` dashboard
    with live search, category tabs, status/region filters, bookmarks, and
    dark/light theme toggle — ready for GitHub Pages or local viewing.
    """
    date_label = now_wat.strftime("%B %d, %Y")
    updated_label = now_wat.strftime("%a, %b %d, %Y · %H:%M %Z")
    new_count = sum(1 for e in events if e.is_new)
    closing_count = sum(1 for e in events if e.status == "Closing Soon")
    africa_count = sum(1 for e in events if _is_africa_event(e))

    serialized_events = [
        {
            "id": ev.canonical_url or ev.url,
            "name": ev.name,
            "category": ev.category,
            "emoji": CATEGORY_EMOJI.get(ev.category, "✨"),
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
    # Escape "</" so embedded JSON can never prematurely close the <script> tag
    safe_json = json.dumps(serialized_events, ensure_ascii=False).replace("</", "<\\/")
    safe_categories_json = json.dumps(
        [{"name": cat, "emoji": CATEGORY_EMOJI.get(cat, "✨")} for cat in CATEGORIES],
        ensure_ascii=False,
    ).replace("</", "<\\/")
    safe_title = html.escape(site_title)
    safe_date = html.escape(date_label)
    safe_updated = html.escape(updated_label)

    # Server-rendered noscript fallback so content is readable even without JS
    noscript_items: list[str] = []
    for ev in events:
        noscript_items.append(
            f'<li><strong>{html.escape(ev.badge)}</strong> '
            f'<a href="{html.escape(ev.url, quote=True)}" target="_blank" rel="noopener noreferrer">'
            f"{html.escape(ev.name)}</a> ({html.escape(ev.status)}) — "
            f"{html.escape(ev.category)} · {html.escape(_format_dates_line(ev))} · "
            f"{html.escape(ev.event_format)} ({html.escape(ev.location)})</li>"
        )
    noscript_html = (
        f"<noscript><div style='max-width:960px;margin:24px auto;padding:16px;'>"
        f"<h2>Active Events ({len(events)})</h2><ul>{''.join(noscript_items)}</ul>"
        f"</div></noscript>"
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title} — {safe_date}</title>
  <meta name="description" content="Weekly curated tech hackathons, coding competitions, esports tournaments, and startup pitch events (Global/Online + Nigeria & Africa)." />
  <style>
    :root {{
      --bg: #0b1120;
      --surface: #111827;
      --surface-hover: #172033;
      --border: #1f2937;
      --text: #f3f4f6;
      --text-muted: #9ca3af;
      --accent: #3b82f6;
      --accent-hover: #2563eb;
      --accent-soft: rgba(59, 130, 246, 0.14);
      --badge-new-bg: #10b981;
      --badge-new-fg: #022c22;
      --badge-open-bg: rgba(34, 197, 94, 0.16);
      --badge-open-fg: #86efac;
      --badge-ongoing-bg: rgba(59, 130, 246, 0.18);
      --badge-ongoing-fg: #93c5fd;
      --badge-closing-bg: rgba(239, 68, 68, 0.18);
      --badge-closing-fg: #fca5a5;
      --badge-still-bg: #1f2937;
      --badge-still-fg: #d1d5db;
      --shadow: 0 8px 24px rgba(0, 0, 0, 0.25);
    }}

    [data-theme="light"] {{
      --bg: #f8fafc;
      --surface: #ffffff;
      --surface-hover: #f1f5f9;
      --border: #e2e8f0;
      --text: #0f172a;
      --text-muted: #475569;
      --accent: #2563eb;
      --accent-hover: #1d4ed8;
      --accent-soft: rgba(37, 99, 235, 0.1);
      --badge-new-bg: #0f172a;
      --badge-new-fg: #ffffff;
      --badge-open-bg: #dcfce7;
      --badge-open-fg: #166534;
      --badge-ongoing-bg: #dbeafe;
      --badge-ongoing-fg: #1e40af;
      --badge-closing-bg: #fee2e2;
      --badge-closing-fg: #991b1b;
      --badge-still-bg: #e2e8f0;
      --badge-still-fg: #334155;
      --shadow: 0 4px 16px rgba(15, 23, 42, 0.06);
    }}

    * {{ box-sizing: border-box; }}

    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Helvetica, Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
      -webkit-font-smoothing: antialiased;
    }}

    .container {{
      max-width: 1120px;
      margin: 0 auto;
      padding: 28px 18px 64px;
    }}

    header.hero {{
      background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%);
      border: 1px solid #334155;
      border-radius: 18px;
      padding: 28px 28px 24px;
      color: #f8fafc;
      box-shadow: var(--shadow);
      margin-bottom: 24px;
    }}

    .hero-top {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 16px;
      flex-wrap: wrap;
    }}

    .eyebrow {{
      font-size: 12px;
      font-weight: 600;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: #93c5fd;
      margin-bottom: 6px;
    }}

    .hero h1 {{
      margin: 0 0 8px 0;
      font-size: clamp(1.5rem, 3vw, 2.1rem);
      line-height: 1.2;
      color: #ffffff;
    }}

    .hero-sub {{
      margin: 0;
      font-size: 14px;
      color: #cbd5e1;
    }}

    .theme-btn {{
      background: rgba(255, 255, 255, 0.1);
      color: #f8fafc;
      border: 1px solid rgba(255, 255, 255, 0.18);
      border-radius: 10px;
      padding: 8px 14px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      transition: background 0.15s ease;
    }}

    .theme-btn:hover {{
      background: rgba(255, 255, 255, 0.18);
    }}

    .stats-row {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
      gap: 12px;
      margin-top: 20px;
    }}

    .stat-card {{
      background: rgba(15, 23, 42, 0.55);
      border: 1px solid rgba(148, 163, 184, 0.2);
      border-radius: 12px;
      padding: 12px 16px;
    }}

    .stat-num {{
      font-size: 24px;
      font-weight: 700;
      line-height: 1.2;
      color: #ffffff;
    }}

    .stat-label {{
      font-size: 12px;
      color: #94a3b8;
      margin-top: 2px;
    }}

    .controls {{
      display: flex;
      flex-direction: column;
      gap: 14px;
      margin-bottom: 22px;
    }}

    .search-row {{
      display: flex;
      gap: 10px;
      flex-wrap: wrap;
      align-items: center;
    }}

    .search-input {{
      flex: 1 1 260px;
      padding: 11px 16px;
      border-radius: 12px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      font-size: 14px;
      outline: none;
      transition: border-color 0.15s ease;
    }}

    .search-input:focus {{
      border-color: var(--accent);
    }}

    .tabs, .chips {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }}

    .tab-btn, .chip-btn {{
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text-muted);
      padding: 7px 13px;
      border-radius: 999px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      transition: all 0.15s ease;
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }}

    .tab-btn:hover, .chip-btn:hover {{
      color: var(--text);
      border-color: var(--accent);
    }}

    .tab-btn.active, .chip-btn.active {{
      background: var(--accent);
      border-color: var(--accent);
      color: #ffffff;
    }}

    .count-pill {{
      font-size: 11px;
      padding: 1px 6px;
      border-radius: 999px;
      background: rgba(128, 128, 128, 0.2);
    }}

    .tab-btn.active .count-pill, .chip-btn.active .count-pill {{
      background: rgba(255, 255, 255, 0.22);
    }}

    .results-meta {{
      font-size: 13px;
      color: var(--text-muted);
      margin-bottom: 14px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
    }}

    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
      gap: 16px;
    }}

    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 18px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      gap: 12px;
      transition: transform 0.15s ease, border-color 0.15s ease, background 0.15s ease;
      box-shadow: var(--shadow);
    }}

    .card:hover {{
      transform: translateY(-2px);
      border-color: var(--accent);
      background: var(--surface-hover);
    }}

    .card-header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 8px;
    }}

    .badges {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }}

    .badge {{
      display: inline-block;
      padding: 2px 9px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.02em;
    }}

    .badge-new {{ background: var(--badge-new-bg); color: var(--badge-new-fg); }}
    .badge-still {{ background: var(--badge-still-bg); color: var(--badge-still-fg); }}
    .badge-closing {{ background: var(--badge-closing-bg); color: var(--badge-closing-fg); }}
    .badge-ongoing {{ background: var(--badge-ongoing-bg); color: var(--badge-ongoing-fg); }}
    .badge-open {{ background: var(--badge-open-bg); color: var(--badge-open-fg); }}

    .star-btn {{
      background: transparent;
      border: 1px solid var(--border);
      color: var(--text-muted);
      border-radius: 8px;
      width: 32px;
      height: 32px;
      cursor: pointer;
      font-size: 16px;
      line-height: 1;
      flex-shrink: 0;
      transition: all 0.15s ease;
    }}

    .star-btn:hover {{
      border-color: #f59e0b;
      color: #f59e0b;
    }}

    .star-btn.saved {{
      background: rgba(245, 158, 11, 0.16);
      border-color: #f59e0b;
      color: #fbbf24;
    }}

    .card-cat {{
      font-size: 12px;
      font-weight: 600;
      color: var(--accent);
      margin-bottom: 4px;
    }}

    .card-title {{
      margin: 0 0 8px 0;
      font-size: 16px;
      line-height: 1.35;
    }}

    .card-title a {{
      color: var(--text);
      text-decoration: none;
    }}

    .card-title a:hover {{
      color: var(--accent);
    }}

    .card-meta {{
      font-size: 13px;
      color: var(--text-muted);
      display: flex;
      flex-direction: column;
      gap: 4px;
    }}

    .card-summary {{
      margin: 8px 0 0;
      font-size: 13.5px;
      color: var(--text);
      opacity: 0.9;
    }}

    .card-footer {{
      padding-top: 8px;
      border-top: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
    }}

    .cta-link {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 8px 14px;
      border-radius: 8px;
      background: var(--accent);
      color: #ffffff;
      text-decoration: none;
      font-size: 13px;
      font-weight: 600;
      transition: background 0.15s ease;
    }}

    .cta-link:hover {{
      background: var(--accent-hover);
    }}

    .empty-state {{
      text-align: center;
      padding: 48px 20px;
      background: var(--surface);
      border: 1px dashed var(--border);
      border-radius: 14px;
      color: var(--text-muted);
    }}

    footer {{
      margin-top: 40px;
      padding-top: 18px;
      border-top: 1px solid var(--border);
      font-size: 12.5px;
      color: var(--text-muted);
      text-align: center;
    }}

    @media (max-width: 600px) {{
      .container {{ padding: 16px 12px 48px; }}
      header.hero {{ padding: 20px 18px; }}
      .grid {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <header class="hero">
      <div class="hero-top">
        <div>
          <div class="eyebrow">📡 Auto-Updated Weekly · {safe_updated}</div>
          <h1>{safe_title}</h1>
          <p class="hero-sub">
            Verified upcoming &amp; ongoing tech hackathons, coding contests, esports tournaments &amp; startup pitch events — Global/Online + Nigeria &amp; Africa.
          </p>
        </div>
        <button id="theme-toggle" class="theme-btn" type="button" aria-label="Toggle color theme">☀️ Light Mode</button>
      </div>
      <div class="stats-row">
        <div class="stat-card">
          <div class="stat-num">{len(events)}</div>
          <div class="stat-label">Active Opportunities</div>
        </div>
        <div class="stat-card">
          <div class="stat-num">{new_count}</div>
          <div class="stat-label">New This Week</div>
        </div>
        <div class="stat-card">
          <div class="stat-num">{closing_count}</div>
          <div class="stat-label">Closing Soon</div>
        </div>
        <div class="stat-card">
          <div class="stat-num">{africa_count}</div>
          <div class="stat-label">Nigeria &amp; Africa</div>
        </div>
      </div>
    </header>

    <section class="controls" aria-label="Filter opportunities">
      <div class="search-row">
        <input
          id="search-input"
          class="search-input"
          type="search"
          placeholder="Search events, prizes, locations, topics (e.g. AI, Lagos, CTF, Web3)..."
          autocomplete="off"
        />
      </div>
      <div id="category-tabs" class="tabs" role="tablist"></div>
      <div id="quick-chips" class="chips"></div>
    </section>

    <div class="results-meta">
      <span id="results-count">Loading opportunities...</span>
      <span>Expired events are removed automatically every Monday.</span>
    </div>

    <main id="events-grid" class="grid" aria-live="polite"></main>

    <footer>
      Automated weekly radar powered by Python, DuckDuckGo Search &amp; Gemini · Last refreshed {safe_updated}
    </footer>
  </div>

  {noscript_html}

  <script id="events-data" type="application/json">{safe_json}</script>
  <script id="categories-data" type="application/json">{safe_categories_json}</script>
  <script>
    (() => {{
      const EVENTS = JSON.parse(document.getElementById("events-data").textContent || "[]");
      const CATEGORIES = JSON.parse(document.getElementById("categories-data").textContent || "[]");
      const SAVED_KEY = "hacksearch_saved_events_v1";
      const THEME_KEY = "hacksearch_theme_v1";

      let savedIds = new Set();
      try {{
        savedIds = new Set(JSON.parse(localStorage.getItem(SAVED_KEY) || "[]"));
      }} catch {{}}

      const state = {{
        query: "",
        category: "All",
        chip: "all",
      }};

      const elGrid = document.getElementById("events-grid");
      const elTabs = document.getElementById("category-tabs");
      const elChips = document.getElementById("quick-chips");
      const elSearch = document.getElementById("search-input");
      const elCount = document.getElementById("results-count");
      const elThemeBtn = document.getElementById("theme-toggle");

      function esc(str) {{
        return String(str ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");
      }}

      function applyTheme(theme) {{
        if (theme === "light") {{
          document.documentElement.setAttribute("data-theme", "light");
          elThemeBtn.textContent = "🌙 Dark Mode";
        }} else {{
          document.documentElement.removeAttribute("data-theme");
          elThemeBtn.textContent = "☀️ Light Mode";
        }}
      }}

      const storedTheme = localStorage.getItem(THEME_KEY);
      const prefersLight = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
      applyTheme(storedTheme || (prefersLight ? "light" : "dark"));

      elThemeBtn.addEventListener("click", () => {{
        const isLight = document.documentElement.getAttribute("data-theme") === "light";
        const next = isLight ? "dark" : "light";
        localStorage.setItem(THEME_KEY, next);
        applyTheme(next);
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

      function renderTabs() {{
        const counts = {{ All: EVENTS.length }};
        for (const ev of EVENTS) {{
          counts[ev.category] = (counts[ev.category] || 0) + 1;
        }}
        const tabs = [{{ name: "All", emoji: "🌐" }}, ...CATEGORIES];
        elTabs.innerHTML = tabs
          .map(t => {{
            const active = state.category === t.name ? "active" : "";
            const c = counts[t.name] || 0;
            return `<button type="button" class="tab-btn ${{active}}" data-cat="${{esc(t.name)}}">${{esc(t.emoji)}} ${{esc(t.name)}} <span class="count-pill">${{c}}</span></button>`;
          }})
          .join("");
      }}

      function renderChips() {{
        const chipDefs = [
          {{ id: "all", label: "All Statuses" }},
          {{ id: "new", label: "✨ New This Week", count: EVENTS.filter(e => e.is_new).length }},
          {{ id: "closing", label: "⏰ Closing Soon", count: EVENTS.filter(e => e.status === "Closing Soon").length }},
          {{ id: "africa", label: "🌍 Nigeria & Africa", count: EVENTS.filter(e => e.is_africa).length }},
          {{ id: "online", label: "💻 Online", count: EVENTS.filter(e => e.event_format === "Online").length }},
          {{ id: "saved", label: "★ Saved", count: EVENTS.filter(e => savedIds.has(e.id)).length }},
        ];
        elChips.innerHTML = chipDefs
          .map(ch => {{
            const active = state.chip === ch.id ? "active" : "";
            const pill = typeof ch.count === "number" ? `<span class="count-pill">${{ch.count}}</span>` : "";
            return `<button type="button" class="chip-btn ${{active}}" data-chip="${{ch.id}}">${{ch.label}} ${{pill}}</button>`;
          }})
          .join("");
      }}

      function statusBadgeClass(status) {{
        if (status === "Closing Soon") return "badge-closing";
        if (status === "Ongoing") return "badge-ongoing";
        return "badge-open";
      }}

      function renderGrid() {{
        const q = state.query.trim().toLowerCase();
        const filtered = EVENTS.filter(ev => {{
          if (state.category !== "All" && ev.category !== state.category) return false;
          if (!matchesChip(ev, state.chip)) return false;
          return matchesQuery(ev, q);
        }});

        elCount.textContent = `Showing ${{filtered.length}} of ${{EVENTS.length}} active opportunities`;

        if (!filtered.length) {{
          elGrid.innerHTML = `
            <div class="empty-state" style="grid-column: 1 / -1;">
              <strong>No matching opportunities found.</strong>
              <p style="margin:6px 0 0;">Try clearing your search or switching category/filter tabs.</p>
            </div>`;
          return;
        }}

        elGrid.innerHTML = filtered
          .map(ev => {{
            const isSaved = savedIds.has(ev.id);
            const newBadge = ev.is_new
              ? '<span class="badge badge-new">NEW</span>'
              : '<span class="badge badge-still">STILL OPEN</span>';
            const statusBadge = `<span class="badge ${{statusBadgeClass(ev.status)}}">${{esc(ev.status)}}</span>`;
            const summaryHtml = ev.summary ? `<p class="card-summary">${{esc(ev.summary)}}</p>` : "";
            return `
              <article class="card">
                <div>
                  <div class="card-header">
                    <div class="badges">${{newBadge}}${{statusBadge}}</div>
                    <button
                      type="button"
                      class="star-btn ${{isSaved ? "saved" : ""}}"
                      data-save-id="${{esc(ev.id)}}"
                      title="${{isSaved ? "Remove bookmark" : "Bookmark event"}}"
                      aria-label="${{isSaved ? "Remove bookmark" : "Bookmark event"}}"
                    >${{isSaved ? "★" : "☆"}}</button>
                  </div>
                  <div class="card-cat" style="margin-top:10px;">${{esc(ev.emoji)}} ${{esc(ev.category)}}</div>
                  <h2 class="card-title">
                    <a href="${{esc(ev.url)}}" target="_blank" rel="noopener noreferrer">${{esc(ev.name)}}</a>
                  </h2>
                  <div class="card-meta">
                    <div>📅 ${{esc(ev.dates_line)}}</div>
                    <div>📍 ${{esc(ev.event_format)}} · ${{esc(ev.location)}}</div>
                  </div>
                  ${{summaryHtml}}
                </div>
                <div class="card-footer">
                  <a class="cta-link" href="${{esc(ev.url)}}" target="_blank" rel="noopener noreferrer">View / Register &rarr;</a>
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

      elSearch.addEventListener("input", e => {{
        state.query = e.target.value;
        renderGrid();
      }});

      elGrid.addEventListener("click", e => {{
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

    # 2. Extract, verify, and deduplicate with Gemini
    events = extract_events_with_gemini(
        raw_results=raw_results,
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
