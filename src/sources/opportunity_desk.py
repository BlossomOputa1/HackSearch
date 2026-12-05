"""Opportunity Desk & VC4A RSS structured adapter for Startup Pitches & Innovation Challenges."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date

from src.models import Event
from src.pipeline.dates import to_iso
from src.pipeline.normalize import canonicalize_url, clean_optional, infer_tags
from src.pipeline.rules import AFRICA_RE, NIGERIA_RE, is_https
from src.sources.http import fetch_https_text, strip_html

OPPORTUNITY_FEEDS: tuple[str, ...] = (
    "https://opportunitydesk.org/feed/",
    "https://opportunitydesk.org/category/competitions-and-awards/feed/",
)
_PITCH_MATCH_RE = re.compile(
    r"\b(startup|pitch(?:ing)?|demo day|venture|founders?|entrepreneur(?:s|ship)?|"
    r"hackathon|innovation challenge|seed fund|prize|competition)\b",
    re.I,
)
_HACK_RE = re.compile(r"\b(hackathon|coding contest|code challenge)\b", re.I)
_DEADLINE_RE = re.compile(
    r"\b(?:deadline|apply by|applications? close|closes?(?:\s+on)?)\s*[:\-–]?\s*"
    r"([A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+\d{4}|\d{4}-\d{2}-\d{2})",
    re.I,
)
_PRIZE_AMOUNT_RE = re.compile(
    r"((?:USD\s*|\$|€|£|₦)\s?\d[\d,]*(?:\s?(?:k|m|million|thousand))?)",
    re.I,
)
_CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}encoded"


def parse_opportunity_rss(xml_text: str) -> list[Event]:
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError:
        return []

    events: list[Event] = []
    for item in root.findall(".//item"):
        title = clean_optional(strip_html(item.findtext("title")), 160)
        link = (item.findtext("link") or "").strip()
        desc_html = item.findtext(_CONTENT_NS) or item.findtext("description") or ""
        desc = strip_html(desc_html)
        if not title or not is_https(link):
            continue

        combined = f"{title} {desc}"
        if not _PITCH_MATCH_RE.search(combined):
            continue

        deadline_match = _DEADLINE_RE.search(combined)
        deadline_iso = (
            to_iso(deadline_match.group(1), prefer_end_of_month=True) if deadline_match else None
        )
        if not deadline_iso:
            continue

        prize_match = _PRIZE_AMOUNT_RE.search(combined)
        prize = clean_optional(prize_match.group(1), 60) if prize_match else None
        category = "hackathon" if _HACK_RE.search(title) else "pitch"

        if NIGERIA_RE.search(title):
            location = "Nigeria (Online / Hybrid)"
        elif AFRICA_RE.search(title):
            location = "Africa (Online / Regional)"
        else:
            location = "Global (Online)"

        canon = canonicalize_url(link)
        if not canon:
            continue
        summary = clean_optional(desc, 260) or "Startup & innovation pitch opportunity."
        ev = Event(
            id=canon,
            name=title,
            url=link,
            category=category,
            format="online",
            location=location,
            start_date=None,
            end_date=deadline_iso,
            deadline=deadline_iso,
            summary=summary,
            prize_pool=prize,
            cost="Free" if "free" in combined.lower() else None,
            eligibility="Startups, students & founders",
            source="opportunity-desk",
        )
        ev.tags = infer_tags(ev)
        events.append(ev)
    return events


class OpportunityDeskSource:
    name = "opportunity-desk"

    def __init__(self, feed_urls: tuple[str, ...] = OPPORTUNITY_FEEDS) -> None:
        self.feed_urls = feed_urls

    def fetch(self, today: date) -> list[Event]:
        _ = today
        collected: dict[str, Event] = {}
        for feed_url in self.feed_urls:
            xml_text = fetch_https_text(feed_url)
            for ev in parse_opportunity_rss(xml_text):
                collected.setdefault(ev.id, ev)
        return list(collected.values())
