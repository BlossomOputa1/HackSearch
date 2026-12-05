"""Runtime settings loaded from environment variables (and `.env` locally)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


def _int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, "").strip() or default)
    except ValueError:
        return default


def _float(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, "").strip() or default)
    except ValueError:
        return default


def _str(key: str, default: str) -> str:
    return os.getenv(key, "").strip() or default


def _bool(key: str, default: bool) -> bool:
    raw = os.getenv(key)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


@dataclass(frozen=True)
class Config:
    # AI enrichment / verification (only required when web-search fallback runs)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"
    gemini_fallback_model: str = "gemini-3.5-flash-lite"

    # Optional structured source credentials / URLs
    kaggle_username: str = ""
    kaggle_key: str = ""
    luma_calendar_urls: tuple[str, ...] = ()

    # Web search fallback
    enable_web_search: bool = True
    search_provider: str = "auto"  # auto | ddgs | tavily
    tavily_api_key: str = ""
    max_results_per_query: int = 8
    ddgs_delay_seconds: float = 2.5
    ddgs_max_retries: int = 3
    max_events_per_category: int = 8

    # Store, schedule rules & output
    store_path: Path = field(default_factory=lambda: Path("data/events.json"))
    dist_dir: Path = field(default_factory=lambda: Path("dist"))
    site_title: str = "Weekly Opportunity Radar"
    site_url: str = ""
    repo_url: str = ""
    closing_window_days: int = 7
    new_window_days: int = 7
    retention_days: int = 90

    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> Config:
        load_dotenv()
        provider = _str("SEARCH_PROVIDER", "auto").lower()
        if provider not in {"auto", "ddgs", "tavily"}:
            provider = "auto"
        luma_raw = os.getenv("LUMA_CALENDAR_URLS", "")
        luma_urls = tuple(u.strip() for u in luma_raw.split(",") if u.strip())
        gh_repo = os.getenv("GITHUB_REPOSITORY", "").strip()
        default_repo_url = f"https://github.com/{gh_repo}" if "/" in gh_repo else ""
        default_site_url = ""
        if "/" in gh_repo:
            owner, repo_name = gh_repo.split("/", 1)
            default_site_url = f"https://{owner.lower()}.github.io/{repo_name}"
        return cls(
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=_str("GEMINI_MODEL", "gemini-3.8-flash"),
            gemini_fallback_model=_str("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite"),
            kaggle_username=os.getenv("KAGGLE_USERNAME", "").strip(),
            kaggle_key=os.getenv("KAGGLE_KEY", "").strip(),
            luma_calendar_urls=luma_urls,
            enable_web_search=_bool("ENABLE_WEB_SEARCH", True),
            search_provider=provider,
            tavily_api_key=os.getenv("TAVILY_API_KEY", "").strip(),
            max_results_per_query=max(3, _int("MAX_RESULTS_PER_QUERY", 8)),
            ddgs_delay_seconds=max(0.5, _float("DDGS_DELAY_SECONDS", 2.5)),
            ddgs_max_retries=max(1, _int("DDGS_MAX_RETRIES", 3)),
            max_events_per_category=max(1, _int("MAX_EVENTS_PER_CATEGORY", 8)),
            store_path=Path(_str("STORE_PATH", "data/events.json")),
            dist_dir=Path(_str("DIST_DIR", "dist")),
            site_title=_str("SITE_TITLE", "Weekly Opportunity Radar"),
            site_url=_str("SITE_URL", default_site_url).rstrip("/"),
            repo_url=_str("REPO_URL", default_repo_url).rstrip("/"),
            closing_window_days=max(1, _int("CLOSING_WINDOW_DAYS", 7)),
            new_window_days=max(1, _int("NEW_WINDOW_DAYS", 7)),
            retention_days=max(7, _int("RETENTION_DAYS", 90)),
            log_level=_str("LOG_LEVEL", "INFO").upper(),
        )

    def validate_for_web_search(self) -> None:
        if not self.gemini_api_key:
            raise ValueError(
                "Missing GEMINI_API_KEY (required for unstructured web-search enrichment). "
                "Get a free key at https://aistudio.google.com/apikey or pass --structured-only."
            )
        if self.search_provider == "tavily" and not self.tavily_api_key:
            raise ValueError("SEARCH_PROVIDER=tavily requires TAVILY_API_KEY.")
