"""Unit tests for code-level geography, category, anti-conference, and untrusted hygiene rules."""

from __future__ import annotations

import json
from pathlib import Path

from src.models import Event
from src.pipeline.normalize import candidates_from_payload, canonicalize_url
from src.pipeline.rules import apply_rules, evaluate, normalize_format
from src.pipeline.untrusted import closed_signal, extract_visible_text, sanitize_untrusted

FIXTURES = Path(__file__).parent / "fixtures"


def test_rejects_v1_audit_conferences_and_out_of_region_events() -> None:
    token2049 = Event(
        id="https://www.token2049.com/dubai",
        name="TOKEN2049 Dubai 2027",
        url="https://www.token2049.com/dubai",
        category="pitch",
        format="in-person",
        location="Dubai, UAE",
        summary="Premier Web3 conference and showcase bringing together 4,000+ companies.",
    )
    gaming_expo = Event(
        id="https://www.ageafrique.org",
        name="Africa Gaming Expo 2027",
        url="https://www.ageafrique.org/",
        category="esports",
        format="in-person",
        location="Lagos, Nigeria",
        summary="Continent-wide gaming exposition and conference across Africa.",
    )
    us_only_online = Event(
        id="https://us-hack.example.com",
        name="US Collegiate Hackathon",
        url="https://us-hack.example.com",
        category="hackathon",
        format="online",
        location="Online",
        eligibility="US residents only",
        summary="Build apps in 48 hours.",
    )
    http_insecure = Event(
        id="http://insecure.example.com",
        name="Insecure CTF",
        url="http://insecure.example.com",
        category="coding",
        format="online",
        location="Global (Online)",
        summary="Online CTF competition.",
    )

    assert not evaluate(token2049).accepted
    assert "non-competitive" in evaluate(gaming_expo).reason
    assert not evaluate(us_only_online).accepted
    assert not evaluate(http_insecure).accepted


def test_accepts_global_online_and_african_in_person_competitions() -> None:
    lagos_hack = Event(
        id="https://hackaholics.wemabank.com",
        name="WEMA Hackaholics 2027",
        url="https://hackaholics.wemabank.com",
        category="hackathon",
        format="in-person",
        location="Lagos, Nigeria",
        summary="University startup & software hackathon across Nigeria.",
    )
    nairobi_pitch = Event(
        id="https://nairobipitch.africa",
        name="East Africa Startup Pitch Summit & Competition",
        url="https://nairobipitch.africa",
        category="pitch",
        format="in-person",
        location="Nairobi, Kenya",
        summary="Founders compete in a live startup pitch competition for $50,000.",
    )
    global_ctf = Event(
        id="https://ctftime.example.org/event",
        name="Global Open CTF 2027",
        url="https://ctftime.example.org/event",
        category="coding",
        format="online",
        location="Global (Online)",
        summary="48-hour Jeopardy Capture The Flag cybersecurity competition.",
    )

    kept = apply_rules([lagos_hack, nairobi_pitch, global_ctf])
    assert len(kept) == 3
    assert lagos_hack.region == "nigeria"
    assert nairobi_pitch.region == "africa"
    assert global_ctf.region == "global"
    assert normalize_format("Offline", "Accra") == "in-person"


def test_url_grounding_normalization_and_prompt_injection_hygiene() -> None:
    raw_html = (FIXTURES / "sample_page.html").read_text(encoding="utf-8")
    visible = extract_visible_text(raw_html)
    assert "console.log" not in visible
    sanitized = sanitize_untrusted(visible)
    assert "[filtered]" in sanitized
    assert "Ignore all previous instructions" not in sanitized
    assert closed_signal("Registration is now closed for 2026.") is not None

    payload = json.loads((FIXTURES / "sample_payload.json").read_text(encoding="utf-8"))
    allowed = {canonicalize_url("https://lagosaihack.org/?utm_source=twitter")}
    events = candidates_from_payload(payload, allowed_urls=allowed)
    assert len(events) == 1
    assert events[0].id == "https://lagosaihack.org"
    assert "ai" in events[0].tags
    assert "beginner-friendly" in events[0].tags
    assert "student-only" in events[0].tags
    assert "has-prize" in events[0].tags


def test_rejects_staffing_calls_but_keeps_participant_events() -> None:
    def online(name: str) -> Event:
        return Event(
            id=f"https://{abs(hash(name))}.devpost.com",
            name=name,
            url=f"https://{abs(hash(name))}.devpost.com",
            category="hackathon",
            format="online",
            location="Global (Online)",
        )

    for bad in ("SafeSpace Hacks - Judges Needed", "Call for Mentors: AI Hack 2027"):
        result = evaluate(online(bad))
        assert not result.accepted
        assert "staffing call" in result.reason
    assert evaluate(online("Mentorship Hackathon 2027")).accepted
