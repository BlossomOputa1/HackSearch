"""Long-tail web search fallback (DuckDuckGo via `ddgs`, optional Tavily)."""

from __future__ import annotations

import logging
import random
import time
from datetime import date, timedelta

import requests

from src.config import Config
from src.pipeline.normalize import canonicalize_url
from src.pipeline.rules import is_https
from src.sources.base import RawResult


def build_search_queries(today: date) -> list[tuple[str, str]]:
    """Date-aware (category_key, query) pairs covering global/online and Nigeria/Africa."""
    year = today.year
    next_month = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    window = f"{today.strftime('%B')} {next_month.strftime('%B')} {year}"
    years = f"{year} OR {year + 1}" if today.month >= 11 else str(year)
    return [
        ("hackathon", f"online hackathon registration open {window} prizes"),
        ("hackathon", f"devpost OR dorahacks OR mlh hackathon {years} register"),
        ("hackathon", f"Nigeria OR Africa hackathon {years} registration open Lagos Nairobi"),
        ("coding", f"competitive programming OR data science competition {window} Kaggle Zindi"),
        ("coding", f"CTF cybersecurity competition registration open {window}"),
        ("coding", f"Africa Nigeria AI data science challenge {years} Zindi"),
        ("esports", f"online esports tournament open registration {years}"),
        ("esports", f"Nigeria OR Africa esports tournament {years} registration"),
        ("pitch", f"startup pitch competition applications open {years}"),
        ("pitch", f"Africa Nigeria startup pitch competition demo day {years} apply"),
    ]


def _search_ddgs(query: str, hint: str, config: Config, logger: logging.Logger) -> list[RawResult]:
    from ddgs import DDGS

    for attempt in range(1, config.ddgs_max_retries + 1):
        try:
            with DDGS() as client:
                items = list(client.text(query, max_results=config.max_results_per_query))
            return [
                RawResult(
                    query,
                    hint,
                    (i.get("title") or "").strip(),
                    (i.get("href") or i.get("url") or "").strip(),
                    (i.get("body") or "").strip(),
                    "ddgs",
                )
                for i in items
            ]
        except Exception as exc:  # noqa: BLE001
            wait = config.ddgs_delay_seconds * (2 ** (attempt - 1)) + random.uniform(0.5, 1.5)
            logger.warning("DDGS attempt %d failed for '%s': %s", attempt, query[:60], exc)
            if attempt < config.ddgs_max_retries:
                time.sleep(wait)
    return []


def _search_tavily(
    query: str, hint: str, config: Config, logger: logging.Logger
) -> list[RawResult]:
    try:
        resp = requests.post(
            "https://api.tavily.com/search",
            json={
                "api_key": config.tavily_api_key,
                "query": query,
                "search_depth": "basic",
                "max_results": config.max_results_per_query,
            },
            timeout=20,
        )
        resp.raise_for_status()
        items = resp.json().get("results", [])
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Tavily search failed for '%s': %s", query[:60], exc)
        return []
    return [
        RawResult(
            query,
            hint,
            (i.get("title") or "").strip(),
            (i.get("url") or "").strip(),
            (i.get("content") or "").strip(),
            "tavily",
        )
        for i in items
    ]


def collect_search_results(config: Config, today: date, logger: logging.Logger) -> list[RawResult]:
    """Run all queries politely; keep unique HTTPS results only."""
    queries = build_search_queries(today)
    results: list[RawResult] = []
    seen: set[str] = set()
    for idx, (hint, query) in enumerate(queries, start=1):
        logger.info("[%d/%d] Searching (%s): %s", idx, len(queries), hint, query)
        if config.search_provider == "tavily":
            batch = _search_tavily(query, hint, config, logger)
        else:
            batch = _search_ddgs(query, hint, config, logger)
            if not batch and config.search_provider == "auto" and config.tavily_api_key:
                batch = _search_tavily(query, hint, config, logger)
        for item in batch:
            canon = canonicalize_url(item.url)
            if item.title and canon and is_https(item.url) and canon not in seen:
                seen.add(canon)
                results.append(item)
        if idx < len(queries) and config.search_provider != "tavily":
            time.sleep(config.ddgs_delay_seconds + random.uniform(0.4, 1.4))
    logger.info("Collected %d unique HTTPS search results.", len(results))
    return results
