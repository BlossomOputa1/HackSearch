"""Static RSS 2.0 (`feed.xml`) and iCalendar (`calendar.ics`) generators."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from xml.sax.saxutils import escape as xml_escape

from src.models import Event
from src.pipeline.dates import parse_flexible_date


def _ics_escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _fold_ics_line(line: str, max_octets: int = 73) -> str:
    """Fold content lines to <=75 UTF-8 octets per RFC 5545 Section 3.1."""
    if len(line.encode("utf-8")) <= max_octets:
        return line
    segments: list[str] = []
    buf: list[str] = []
    buf_bytes = 0
    for ch in line:
        ch_bytes = len(ch.encode("utf-8"))
        if buf and buf_bytes + ch_bytes > max_octets:
            segments.append("".join(buf))
            buf = [" ", ch]
            buf_bytes = 1 + ch_bytes
        else:
            buf.append(ch)
            buf_bytes += ch_bytes
    if buf:
        segments.append("".join(buf))
    return "\r\n".join(segments)


def render_rss(events: list[Event], now: datetime, site_title: str, site_url: str = "") -> str:
    """Render an RSS 2.0 XML feed for active events."""
    channel_link = site_url or "https://github.com/"
    build_date = format_datetime(now.astimezone(UTC))
    items_xml: list[str] = []

    for ev in events:
        if not ev.is_active:
            continue
        desc_parts = [
            f"[{ev.status_label}] {ev.category_label} · {ev.format_label} ({ev.location})"
        ]
        if ev.prize_pool:
            desc_parts.append(f"Prize: {ev.prize_pool}")
        if ev.deadline:
            desc_parts.append(f"Deadline: {ev.deadline}")
        if ev.summary:
            desc_parts.append(ev.summary)
        pub_dt = parse_flexible_date(ev.first_seen)
        pub_str = (
            format_datetime(datetime(pub_dt.year, pub_dt.month, pub_dt.day, tzinfo=UTC))
            if pub_dt
            else build_date
        )
        items_xml.append(
            "    <item>\n"
            f"      <title>{xml_escape(ev.name)}</title>\n"
            f"      <link>{xml_escape(ev.url)}</link>\n"
            f'      <guid isPermaLink="true">{xml_escape(ev.id)}</guid>\n'
            f"      <category>{xml_escape(ev.category_label)}</category>\n"
            f"      <pubDate>{pub_str}</pubDate>\n"
            f"      <description>{xml_escape(' — '.join(desc_parts))}</description>\n"
            "    </item>"
        )

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n'
        "  <channel>\n"
        f"    <title>{xml_escape(site_title)}</title>\n"
        f"    <link>{xml_escape(channel_link)}</link>\n"
        "    <description>Active hackathons, coding contests, esports tournaments, and startup "
        "pitch events (Global/Online + Nigeria &amp; Africa).</description>\n"
        f"    <lastBuildDate>{build_date}</lastBuildDate>\n"
        + ("\n".join(items_xml) + "\n" if items_xml else "")
        + "  </channel>\n"
        "</rss>\n"
    )


def render_ics(events: list[Event], now: datetime, site_title: str) -> str:
    """Render an RFC 5545 `.ics` calendar file for active events with concrete dates."""
    dtstamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//HackSearch//Weekly Opportunity Radar v2.0//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_escape(site_title)}",
    ]

    for ev in events:
        if not ev.is_active:
            continue
        start = parse_flexible_date(ev.deadline) or parse_flexible_date(ev.start_date)
        end = parse_flexible_date(ev.end_date) if not ev.deadline else None
        if start is None:
            continue
        dtend = (end + timedelta(days=1)) if (end and end >= start) else (start + timedelta(days=1))
        uid = f"{hashlib.sha1(ev.id.encode('utf-8')).hexdigest()[:16]}@hacksearch.local"
        summary_prefix = "[Deadline] " if ev.deadline else ""
        desc = " | ".join(
            filter(
                None,
                [
                    f"Category: {ev.category_label}",
                    f"Format: {ev.format_label}",
                    f"Prize: {ev.prize_pool}" if ev.prize_pool else "",
                    ev.summary,
                    f"Apply: {ev.url}",
                ],
            )
        )
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{dtstamp}",
                f"DTSTART;VALUE=DATE:{start.strftime('%Y%m%d')}",
                f"DTEND;VALUE=DATE:{dtend.strftime('%Y%m%d')}",
                f"SUMMARY:{_ics_escape(summary_prefix + ev.name)}",
                f"CATEGORIES:{_ics_escape(ev.category_label)}",
                "STATUS:CONFIRMED",
                f"LOCATION:{_ics_escape(f'{ev.format_label} - {ev.location}')}",
                f"DESCRIPTION:{_ics_escape(desc)}",
                f"URL:{ev.url}",
                "END:VEVENT",
            ]
        )

    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold_ics_line(line) for line in lines) + "\r\n"
