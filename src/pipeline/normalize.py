"""URL canonicalization, deterministic tagging, and LLM-payload -> Event conversion."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from src.models import CATEGORIES, Event
from src.pipeline.dates import to_iso
from src.pipeline.rules import normalize_format

TRACKING_PARAMS = frozenset(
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
_NULLISH = {"", "tba", "tbd", "n/a", "na", "none", "null", "unknown", "not specified", "-"}

CATEGORY_ALIASES: dict[str, str] = {
    "hackathon": "hackathon",
    "hackathons": "hackathon",
    "coding": "coding",
    "coding & computer competitions": "coding",
    "ctf": "coding",
    "esports": "esports",
    "gaming & esports tournaments": "esports",
    "gaming": "esports",
    "pitch": "pitch",
    "startup pitching events & demo days": "pitch",
    "startup": "pitch",
}

TAG_PATTERNS: dict[str, re.Pattern[str]] = {
    "ai": re.compile(
        r"\b(ai|artificial intelligence|machine learning|ml|llms?|"
        r"gen ?ai|generative ai|deep learning)\b",
        re.I,
    ),
    "web3": re.compile(r"\b(web3|blockchain|crypto|defi|solana|ethereum|nfts?|on-?chain)\b", re.I),
    "cybersecurity": re.compile(
        r"\b(ctfs?|capture the flag|cyber ?security|infosec|pentest(?:ing)?)\b", re.I
    ),
    "data-science": re.compile(
        r"\b(data science|kaggle|zindi|analytics|prediction challenge|data challenge)\b", re.I
    ),
    "student-only": re.compile(
        r"\b(students? only|only (?:for )?students|university students|"
        r"undergraduates?|college students)\b",
        re.I,
    ),
    "beginner-friendly": re.compile(
        r"\b(beginner[- ]friendly|beginners? welcome|"
        r"no experience (?:needed|required)|first[- ]time(?:rs| hackers)?)\b",
        re.I,
    ),
}
_PRIZE_TEXT_RE = re.compile(
    r"(\$\s?\d|₦\s?\d|€\s?\d|£\s?\d|\bprize pool\b|\bcash prizes?\b|\bin prizes\b)", re.I
)


def canonicalize_url(raw_url: str) -> str:
    """Lowercase scheme/host, drop tracking params, fragments, and trailing slashes."""
    url = (raw_url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    query = [(k, v) for k, v in parse_qsl(parsed.query) if k.lower() not in TRACKING_PARAMS]
    return urlunparse(
        parsed._replace(
            scheme=parsed.scheme.lower(),
            netloc=parsed.netloc.lower(),
            path=parsed.path.rstrip("/"),
            query=urlencode(query, doseq=True),
            fragment="",
        )
    )


def clean_optional(value: Any, max_chars: int = 120) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if text.lower() in _NULLISH:
        return None
    return text[:max_chars]


def normalize_category(raw: Any) -> str | None:
    key = str(raw or "").strip().lower()
    if key in CATEGORIES:
        return key
    return CATEGORY_ALIASES.get(key)


def name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def infer_tags(event: Event) -> list[str]:
    text = " ".join(filter(None, [event.name, event.summary, event.eligibility or ""]))
    tags = {tag for tag, pattern in TAG_PATTERNS.items() if pattern.search(text)}
    if event.category == "coding" and re.search(r"\b(ctfs?|capture the flag)\b", event.name, re.I):
        tags.add("cybersecurity")
    if event.prize_pool or _PRIZE_TEXT_RE.search(event.summary or ""):
        tags.add("has-prize")
    tags.update(t for t in event.tags if t)
    return sorted(tags)


def candidates_from_payload(
    payload: dict[str, Any],
    allowed_urls: set[str],
    source: str = "web-search",
) -> list[Event]:
    """Convert a Gemini extraction payload into Events, enforcing URL grounding & dedupe.

    Any event whose canonical URL was not present in the scraped inputs is discarded,
    which neutralizes hallucinated or injected links.
    """
    raw_events = payload.get("events") if isinstance(payload, dict) else None
    if not isinstance(raw_events, list):
        return []

    seen_urls: set[str] = set()
    seen_names: set[str] = set()
    out: list[Event] = []
    for entry in raw_events:
        if not isinstance(entry, dict):
            continue
        name = clean_optional(entry.get("name"), 160)
        url = str(entry.get("url") or "").strip()
        canon = canonicalize_url(url)
        category = normalize_category(entry.get("category"))
        if not name or not canon or category is None:
            continue
        if allowed_urls and canon not in allowed_urls:
            continue
        key = name_key(name)
        if canon in seen_urls or (key and key in seen_names):
            continue
        seen_urls.add(canon)
        seen_names.add(key)

        location = clean_optional(entry.get("location"), 120) or "Global (Online)"
        event = Event(
            id=canon,
            name=name,
            url=url,
            category=category,
            format=normalize_format(entry.get("event_format") or entry.get("format"), location),
            location=location,
            start_date=to_iso(entry.get("start_date")),
            end_date=to_iso(entry.get("end_date"), prefer_end_of_month=True),
            deadline=to_iso(
                entry.get("registration_deadline") or entry.get("deadline"),
                prefer_end_of_month=True,
            ),
            summary=clean_optional(entry.get("summary"), 400) or "",
            prize_pool=clean_optional(entry.get("prize_pool")),
            cost=clean_optional(entry.get("cost")),
            eligibility=clean_optional(entry.get("eligibility"), 160),
            team_size=clean_optional(entry.get("team_size"), 40),
            source=source,
        )
        event.tags = infer_tags(event)
        out.append(event)
    return out
