"""Hard, tested gatekeeping rules applied to every candidate regardless of LLM output.

Policy (FR-4):
  * Allowed: online/hybrid events open internationally, and any-format events located
    in Nigeria or elsewhere in Africa.
  * Blocked: in-person events outside Africa, region-restricted online events (e.g. "US only"),
    and non-competitive event types (conferences, expos, summits...) unless the text clearly
    describes a competition (hackathon, CTF, tournament, pitch competition...).
  * Only HTTPS links are accepted.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from urllib.parse import urlparse

from src.models import CATEGORIES, FORMATS, Event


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
RESTRICTED_RE = re.compile(
    r"\b(?:us|usa|u\.s\.?|united states|uk|u\.k\.|eu|europe|european|india|indian|canada|"
    r"canadian|australia|australian)[\s-]*(?:only|residents?|citizens?|based)\b",
    re.I,
)
NON_COMPETITIVE_RE = re.compile(
    r"\b(conferences?|expos?|exposition|exhibitions?|summits?|trade ?shows?|fairs?|forums?|"
    r"meet-?ups?|webinars?|workshops?|bootcamps?|masterclass(?:es)?|networking|awards?|gala|"
    r"festivals?|showcases?)\b",
    re.I,
)
COMPETITION_RE = re.compile(
    r"\b(hackathons?|hacks?|ctfs?|capture the flag|challenges?|competitions?|contests?|"
    r"tournaments?|cup|league|qualifiers?|championships?|olympiads?|pitch(?:ing)?|demo days?|"
    r"prize pool|bounty|game jam|jam|kaggle|zindi|codeforces|scrims?)\b",
    re.I,
)


@dataclass(frozen=True)
class RuleResult:
    accepted: bool
    reason: str = ""
    region: str | None = None


def is_https(url: str) -> bool:
    parsed = urlparse(url.strip())
    return parsed.scheme == "https" and bool(parsed.netloc)


def normalize_format(raw_format: str | None, location: str = "") -> str:
    value = (raw_format or "").strip().lower().replace("_", "-").replace(" ", "-")
    if value in {"inperson", "in-person", "offline", "physical", "onsite", "on-site"}:
        return "in-person"
    if value in FORMATS:
        return value
    return "online" if ONLINE_RE.search(location or "") else "in-person"


def classify_region(location: str, event_format: str, extra_text: str = "") -> str | None:
    """Return 'nigeria' | 'africa' | 'global' when in scope, else None."""
    loc = location or ""
    if NIGERIA_RE.search(loc):
        return "nigeria"
    if AFRICA_RE.search(loc):
        return "africa"
    if RESTRICTED_RE.search(f"{loc} {extra_text}"):
        return None
    if event_format in {"online", "hybrid"}:
        return "global"
    return None


def non_competitive_reason(name: str, summary: str = "") -> str | None:
    text = f"{name} {summary}"
    hit = NON_COMPETITIVE_RE.search(text)
    if hit and not COMPETITION_RE.search(text):
        return f"non-competitive event type ('{hit.group(0).lower()}')"
    return None


def is_aggregator_url(url: str) -> bool:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    return (
        host.endswith(".blog")
        or host.startswith("blog.")
        or parsed.path.lower().startswith("/blog/")
    )


def evaluate(event: Event) -> RuleResult:
    if not is_https(event.url):
        return RuleResult(False, "non-HTTPS or malformed URL")
    if is_aggregator_url(event.url):
        return RuleResult(False, "blog/aggregator page, not an official event page")
    if event.category not in CATEGORIES:
        return RuleResult(False, f"unknown category '{event.category}'")
    if event.format not in FORMATS:
        return RuleResult(False, f"unknown format '{event.format}'")
    reason = non_competitive_reason(event.name, event.summary)
    if reason:
        return RuleResult(False, reason)
    region = classify_region(
        event.location, event.format, f"{event.eligibility or ''} {event.summary}"
    )
    if region is None:
        return RuleResult(False, f"outside geography scope ({event.format}, '{event.location}')")
    return RuleResult(True, region=region)


def apply_rules(events: list[Event], logger: logging.Logger | None = None) -> list[Event]:
    """Keep only events passing every rule, stamping the normalized region."""
    kept: list[Event] = []
    for event in events:
        result = evaluate(event)
        if not result.accepted:
            if logger:
                logger.info("Rule rejected '%s': %s", event.name, result.reason)
            continue
        event.region = result.region or event.region
        kept.append(event)
    return kept
