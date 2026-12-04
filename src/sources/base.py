"""Shared types for discovery sources.

Phase 2 structured sources (CTFtime, Devpost, MLH, Codeforces, Zindi, VC4A/Opportunity Desk,
Challengermode, opt-in Kaggle/Luma) will implement `StructuredSource` and yield Events directly;
the web-search fallback yields `RawResult` snippets that go through Gemini extraction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Protocol

from src.models import Event


@dataclass(frozen=True)
class RawResult:
    """A single web search snippet (untrusted text)."""

    query: str
    category_hint: str
    title: str
    url: str
    snippet: str
    source: str


class StructuredSource(Protocol):
    name: str

    def fetch(self, today: date) -> list[Event]: ...
