"""Canonical event schema shared by every pipeline stage and the persistent store."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any

# key -> (full label, short label)
CATEGORIES: dict[str, tuple[str, str]] = {
    "hackathon": ("Hackathons", "Hackathons"),
    "coding": ("Coding & Computer Competitions", "Coding & CTF"),
    "esports": ("Gaming & Esports Tournaments", "Gaming & Esports"),
    "pitch": ("Startup Pitching Events & Demo Days", "Startups & Pitch"),
}
CATEGORY_ORDER: tuple[str, ...] = tuple(CATEGORIES)

FORMATS: tuple[str, ...] = ("online", "in-person", "hybrid")
FORMAT_LABELS: dict[str, str] = {"online": "Online", "in-person": "In-Person", "hybrid": "Hybrid"}
REGIONS: tuple[str, ...] = ("global", "nigeria", "africa")

ACTIVE_STATUSES: tuple[str, ...] = ("closing_soon", "ongoing", "open")
STATUS_LABELS: dict[str, str] = {
    "closing_soon": "Closing Soon",
    "ongoing": "Ongoing",
    "open": "Open",
    "expired": "Expired",
}
STATUS_PRIORITY: dict[str, int] = {"closing_soon": 0, "ongoing": 1, "open": 2, "expired": 9}


@dataclass
class Event:
    """A single verified opportunity, as persisted in `data/events.json`."""

    id: str
    name: str
    url: str
    category: str
    format: str = "online"
    location: str = "Global (Online)"
    region: str = "global"
    start_date: str | None = None
    end_date: str | None = None
    deadline: str | None = None
    status: str = "open"
    summary: str = ""
    prize_pool: str | None = None
    cost: str | None = None
    eligibility: str | None = None
    team_size: str | None = None
    tags: list[str] = field(default_factory=list)
    source: str = "web-search"
    first_seen: str = ""
    last_verified: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Event:
        known = {f.name for f in fields(cls)}
        payload = {k: v for k, v in data.items() if k in known}
        payload["tags"] = list(payload.get("tags") or [])
        return cls(**payload)

    @property
    def category_label(self) -> str:
        return CATEGORIES.get(self.category, (self.category, self.category))[0]

    @property
    def category_short(self) -> str:
        return CATEGORIES.get(self.category, (self.category, self.category))[1]

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status.title())

    @property
    def format_label(self) -> str:
        return FORMAT_LABELS.get(self.format, self.format.title())

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES
