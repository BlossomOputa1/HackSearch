"""Hard, tested gatekeeping rules applied to every candidate regardless of LLM output.

Policy (FR-4):
  * Allowed: online/hybrid events open internationally, and any-format events located
    in Nigeria or elsewhere in Africa.
  * Blocked: in-person/local-hybrid events outside Africa, region-restricted online events
    (e.g. "US only", "open only to residents of the UK"), directory index homepages, blog
    reposts, past-year editions, and non-competitive event types (conferences, expos,
    summits, bootcamps...) unless clearly paired with an active competition.
  * Only HTTPS links are accepted.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlparse

from src.models import CATEGORIES, FORMATS, Event
from src.pipeline.dates import has_stale_edition_year


def _terms_re(terms: tuple[str, ...]) -> re.Pattern[str]:
    escaped = sorted((re.escape(t) for t in terms), key=len, reverse=True)
    return re.compile(r"\b(?:" + "|".join(escaped) + r")\b", re.I)


NIGERIA_RE = _terms_re(
    (
        "nigeria",
        "nigerian",
        "lagos",
        "abuja",
        "ibadan",
        "port harcourt",
        "enugu",
        "kano",
        "kaduna",
        "benin city",
        "uyo",
        "jos",
        "ilorin",
        "owerri",
        "abeokuta",
        "calabar",
        "akure",
    )
)
AFRICA_RE = _terms_re(
    (
        "africa",
        "african",
        "pan-african",
        "sub-saharan",
        "east africa",
        "west africa",
        "north africa",
        "southern africa",
        "south africa",
        "kenya",
        "nairobi",
        "mombasa",
        "ghana",
        "accra",
        "kumasi",
        "rwanda",
        "kigali",
        "egypt",
        "cairo",
        "alexandria",
        "morocco",
        "casablanca",
        "rabat",
        "uganda",
        "kampala",
        "tanzania",
        "dar es salaam",
        "senegal",
        "dakar",
        "ethiopia",
        "addis ababa",
        "tunisia",
        "tunis",
        "algeria",
        "algiers",
        "cameroon",
        "douala",
        "yaounde",
        "ivory coast",
        "cote d'ivoire",
        "abidjan",
        "zambia",
        "lusaka",
        "zimbabwe",
        "harare",
        "botswana",
        "gaborone",
        "namibia",
        "windhoek",
        "mozambique",
        "maputo",
        "malawi",
        "benin",
        "togo",
        "lome",
        "niger",
        "mali",
        "bamako",
        "sudan",
        "somalia",
        "mauritius",
        "johannesburg",
        "cape town",
        "durban",
        "pretoria",
        "sierra leone",
        "freetown",
        "liberia",
        "gambia",
    )
)
ONLINE_RE = _terms_re(("online", "virtual", "remote", "global", "worldwide", "anywhere"))

_RESTRICTED_PLACES = (
    r"(?:us|usa|u\.s\.?|united states|north america|uk|u\.k\.|united kingdom|britain|"
    r"eu|europe|european union|india|indian|canada|canadian|australia|australian|"
    r"singapore|japan|japanese|china|brazil|latam|latin america)"
)
RESTRICTED_RE = re.compile(
    rf"(?:\b{_RESTRICTED_PLACES}[\s-]+(?:only|residents?|citizens?| nationals?|based|"
    rf"students?\s+only|undergraduates?\s+only)\b|"
    rf"\b(?:only\s+(?:open\s+)?(?:to|for)|open\s+only\s+to|exclusively\s+for|"
    rf"restricted\s+to|must\s+(?:reside|be\s+based|be\s+located)\s+in|"
    rf"legal\s+residents?\s+of)\s+(?:the\s+)?(?:students?\s+(?:in|of|from)\s+(?:the\s+)?)?"
    rf"{_RESTRICTED_PLACES}\b)",
    re.I,
)

NON_COMPETITIVE_RE = re.compile(
    r"\b(conferences?|expos?|exposition|exhibitions?|summits?|trade ?shows?|fairs?|forums?|"
    r"meet-?ups?|webinars?|workshops?|bootcamps?|masterclass(?:es)?|networking|awards?|gala|"
    r"festivals?|showcases?|symposiums?|seminars?|courses?|fellowships?|internships?)\b",
    re.I,
)
COMPETITION_RE = re.compile(
    r"\b(hackathons?|hacks?|ctfs?|capture the flag|challenges?|competitions?|contests?|"
    r"tournaments?|cup|league|qualifiers?|championships?|olympiads?|pitch(?:ing)?|"
    r"demo days?|prize pool|bounty|game jam|kaggle|zindi|codeforces|scrims?)\b",
    re.I,
)

_DIRECTORY_PATHS: tuple[tuple[str, set[str]], ...] = (
    ("devpost.com", {"", "/hackathons", "/software"}),
    ("dorahacks.io", {"", "/hackathon", "/buidl"}),
    ("mlh.io", {"", "/events"}),
    ("kaggle.com", {"", "/competitions"}),
    ("zindi.africa", {"", "/competitions"}),
    ("ctftime.org", {"", "/event/list", "/event/list/upcoming"}),
    ("devhunt.org", {"", "/hackathons", "/hackathons/ai"}),
    ("tensorhack.com", {"", "/hackathons"}),
)
_BLOG_HOSTS = ("medium.com", "substack.com", "hashnode.dev", "dev.to")

# Recruitment calls for event staff are not opportunities to participate.
STAFFING_CALL_RE = re.compile(
    r"\b(?:(?:judges?|mentors?|volunteers?|speakers?|sponsors?)\s+(?:needed|wanted)|"
    r"call\s+for\s+(?:judges?|mentors?|volunteers?|speakers?|sponsors?)|"
    r"(?:become|apply\s+(?:as|to\s+be))\s+an?\s+(?:judge|mentor|volunteer|sponsor))\b",
    re.I,
)


@dataclass(frozen=True)
class RuleResult:
    accepted: bool
    reason: str = ""
    region: str | None = None


def is_https(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    return parsed.scheme == "https" and bool(parsed.netloc)


def normalize_format(raw_format: str | None, location: str = "") -> str:
    value = (raw_format or "").strip().lower().replace("_", "-").replace(" ", "-")
    if value in {"inperson", "in-person", "offline", "physical", "onsite", "on-site"}:
        return "in-person"
    if value in FORMATS:
        return value
    return "online" if ONLINE_RE.search(location or "") else "in-person"


def classify_region(
    location: str,
    event_format: str,
    extra_text: str = "",
    title: str = "",
) -> str | None:
    """Return 'nigeria' | 'africa' | 'global' when in scope, else None."""
    loc = location or ""
    primary = f"{loc} {title}"
    if NIGERIA_RE.search(primary):
        return "nigeria"
    if AFRICA_RE.search(primary):
        return "africa"
    if RESTRICTED_RE.search(f"{loc} {extra_text} {title}"):
        return None
    if event_format == "online":
        return "global"
    if event_format == "hybrid" and ONLINE_RE.search(f"{loc} {extra_text}"):
        return "global"
    return None


def non_competitive_reason(name: str, summary: str = "") -> str | None:
    text = f"{name} {summary}"
    hit = NON_COMPETITIVE_RE.search(text)
    if hit and not COMPETITION_RE.search(text):
        return f"non-competitive event type ('{hit.group(0).lower()}')"
    return None


def is_aggregator_or_directory_url(url: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")
    path = parsed.path.rstrip("/").lower()
    if (
        host.endswith(".blog")
        or host.startswith("blog.")
        or path.startswith("/blog/")
        or any(host == bh or host.endswith("." + bh) for bh in _BLOG_HOSTS)
    ):
        return "blog/repost page, not an official event page"
    for domain, bad_paths in _DIRECTORY_PATHS:
        if host == domain and path in bad_paths:
            return f"generic directory index page ({host}{path or '/'})"
    return None


def evaluate(event: Event, today: date | None = None) -> RuleResult:
    if not is_https(event.url):
        return RuleResult(False, "non-HTTPS or malformed URL")
    url_issue = is_aggregator_or_directory_url(event.url)
    if url_issue:
        return RuleResult(False, url_issue)
    if event.category not in CATEGORIES:
        return RuleResult(False, f"unknown category '{event.category}'")
    if event.format not in FORMATS:
        return RuleResult(False, f"unknown format '{event.format}'")
    if today is not None and has_stale_edition_year(event.name, today):
        return RuleResult(False, f"past edition year in title ('{event.name}')")
    if STAFFING_CALL_RE.search(event.name):
        return RuleResult(False, "staffing call (judges/mentors/volunteers), not for entrants")
    reason = non_competitive_reason(event.name, event.summary)
    if reason:
        return RuleResult(False, reason)
    region = classify_region(
        event.location,
        event.format,
        extra_text=f"{event.eligibility or ''} {event.summary}",
        title=event.name,
    )
    if region is None:
        return RuleResult(False, f"outside geography scope ({event.format}, '{event.location}')")
    return RuleResult(True, region=region)


def apply_rules_detailed(
    events: list[Event],
    today: date | None = None,
    logger: logging.Logger | None = None,
) -> tuple[list[Event], list[tuple[Event, str]]]:
    """Return `(kept_events, [(rejected_event, reason), ...])`, stamping normalized regions."""
    kept: list[Event] = []
    rejected: list[tuple[Event, str]] = []
    for event in events:
        result = evaluate(event, today=today)
        if not result.accepted:
            rejected.append((event, result.reason))
            if logger:
                logger.info("Rule rejected '%s': %s", event.name, result.reason)
            continue
        event.region = result.region or event.region
        kept.append(event)
    return kept, rejected


def apply_rules(
    events: list[Event],
    logger: logging.Logger | None = None,
    today: date | None = None,
) -> list[Event]:
    """Keep only events passing every rule, stamping the normalized region."""
    kept, _ = apply_rules_detailed(events, today=today, logger=logger)
    return kept
