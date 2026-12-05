"""HTTPS-enforced HTTP helpers shared by structured source adapters."""

from __future__ import annotations

import html
import re
from typing import Any

import requests

from src.pipeline.rules import is_https

DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html, application/rss+xml, application/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def strip_html(raw: str | None) -> str:
    """Remove HTML tags and normalize whitespace."""
    if not raw:
        return ""
    cleaned = re.sub(r"<[^>]+>", " ", str(raw))
    return re.sub(r"\s+", " ", html.unescape(cleaned)).strip()


def fetch_https_json(
    url: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    auth: tuple[str, str] | None = None,
    timeout: int = 15,
) -> Any:
    """Perform an HTTPS-only GET and return decoded JSON."""
    if not is_https(url):
        raise ValueError(f"Refusing non-HTTPS source URL: {url}")
    merged_headers = {**DEFAULT_HEADERS, **(headers or {})}
    resp = requests.get(
        url, params=params, headers=merged_headers, auth=auth, timeout=timeout, allow_redirects=True
    )
    if not is_https(resp.url):
        resp.close()
        raise ValueError(f"Source redirected to non-HTTPS URL: {resp.url}")
    resp.raise_for_status()
    return resp.json()


def fetch_https_text(
    url: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 15,
    max_bytes: int = 600_000,
) -> str:
    """Perform an HTTPS-only GET and return bounded text."""
    if not is_https(url):
        raise ValueError(f"Refusing non-HTTPS source URL: {url}")
    merged_headers = {**DEFAULT_HEADERS, **(headers or {})}
    resp = requests.get(
        url,
        params=params,
        headers=merged_headers,
        timeout=timeout,
        allow_redirects=True,
        stream=True,
    )
    try:
        if not is_https(resp.url):
            raise ValueError(f"Source redirected to non-HTTPS URL: {resp.url}")
        resp.raise_for_status()
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=32768):
            chunks.append(chunk)
            total += len(chunk)
            if total >= max_bytes:
                break
        return b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")
    finally:
        resp.close()
