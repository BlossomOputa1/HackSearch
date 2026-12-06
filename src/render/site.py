"""Jinja2 static site builder (`dist/`) and terminal plain-text preview renderer."""

from __future__ import annotations

import logging
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from jinja2 import Environment, FileSystemLoader, select_autoescape

from src.models import CATEGORIES, CATEGORY_ORDER, Event
from src.pipeline.dates import days_until
from src.render.api import write_public_api
from src.render.feeds import render_ics, render_rss
from src.render.geo import resolve_event_coords
from src.store.repository import is_new_event, sort_events

DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "templates"

SOURCE_LABELS: dict[str, str] = {
    "ctftime": "CTFtime",
    "devpost": "Devpost",
    "mlh": "MLH",
    "codeforces": "Codeforces",
    "zindi": "Zindi",
    "opportunity-desk": "Opportunity Desk",
    "challengermode": "Challengermode",
    "kaggle": "Kaggle",
    "luma": "Luma",
    "web-search": "Web Search",
    "community": "Community",
}
REGION_LABELS: dict[str, str] = {
    "nigeria": "Nigeria",
    "africa": "Africa",
    "global": "Global",
}


def format_dates_line(ev: Event) -> str:
    parts = [f"Starts: {ev.start_date or 'TBA'}"]
    if ev.end_date:
        parts.append(f"Ends: {ev.end_date}")
    if ev.deadline:
        parts.append(f"Deadline: {ev.deadline}")
    return " | ".join(parts)


def countdown_label(ev: Event, today: date) -> str:
    target = ev.deadline or ev.end_date or ev.start_date
    delta = days_until(target, today)
    if delta is None or delta < 0:
        return ""
    if delta == 0:
        return "Due today"
    if delta == 1:
        return "1d left"
    if delta <= 60:
        return f"{delta}d left"
    return f"{max(2, round(delta / 30))}mo left"


def _build_card_view(ev: Event, idx: int, today: date, new_window_days: int) -> dict[str, Any]:
    is_new = is_new_event(ev, today, new_window_days)
    is_africa = ev.region in {"nigeria", "africa"}
    source_label = SOURCE_LABELS.get(ev.source, ev.source.replace("-", " ").title())
    region_label = REGION_LABELS.get(ev.region, ev.region.title())
    verified_date = ev.last_verified or today.isoformat()
    display_tags = [t for t in ev.tags if t != "has-prize"]
    lat, lon, pin_label = resolve_event_coords(ev)
    search_blob = " ".join(
        filter(
            None,
            [
                ev.name,
                ev.category_label,
                ev.category_short,
                ev.location,
                region_label,
                ev.format_label,
                ev.summary,
                ev.status_label,
                ev.prize_pool or "",
                ev.eligibility or "",
                ev.source,
                source_label,
                " ".join(ev.tags),
            ],
        )
    ).lower()
    return {
        "index_pad": f"{idx:02d}",
        "id": ev.id,
        "name": ev.name,
        "url": ev.url,
        "category": ev.category,
        "category_label": ev.category_label,
        "category_short": ev.category_short,
        "format": ev.format,
        "format_label": ev.format_label,
        "location": ev.location,
        "region": ev.region,
        "region_label": region_label,
        "is_africa": is_africa,
        "is_new": is_new,
        "status": ev.status,
        "status_label": ev.status_label,
        "start_date": ev.start_date or "",
        "end_date": ev.end_date or "",
        "deadline": ev.deadline or "",
        "dates_line": format_dates_line(ev),
        "countdown": countdown_label(ev, today),
        "summary": ev.summary,
        "prize_pool": ev.prize_pool,
        "cost": ev.cost,
        "eligibility": ev.eligibility,
        "team_size": ev.team_size,
        "tags": display_tags,
        "all_tags_csv": ",".join(ev.tags),
        "source": ev.source,
        "source_label": source_label,
        "last_verified": verified_date,
        "lat": lat,
        "lon": lon,
        "pin_label": pin_label,
        "search_blob": search_blob,
    }


def render_site_html(
    events: list[Event],
    now: datetime,
    site_title: str = "HackSearch",
    repo_url: str = "",
    new_window_days: int = 7,
    templates_dir: Path = DEFAULT_TEMPLATES_DIR,
) -> str:
    """Render `index.html` with pre-rendered event cards via Jinja2."""
    today = now.date()
    active = sort_events([e for e in events if e.is_active], today, new_window_days)
    cards = [
        _build_card_view(ev, i, today, new_window_days) for i, ev in enumerate(active, start=1)
    ]
    clean_repo = repo_url.rstrip("/")
    submit_url = f"{clean_repo}/issues/new?template=submit-event.yml" if clean_repo else ""
    for card in cards:
        card["report_url"] = (
            f"{clean_repo}/issues/new?title={quote_plus('[Report] ' + card['name'])}"
            if clean_repo
            else ""
        )

    cat_counts = {key: 0 for key in CATEGORY_ORDER}
    for ev in active:
        if ev.category in cat_counts:
            cat_counts[ev.category] += 1

    categories_meta = [
        {"key": "all", "label": "All", "short": "All", "count": len(active)},
        *[
            {
                "key": key,
                "label": CATEGORIES[key][0],
                "short": CATEGORIES[key][1],
                "count": cat_counts[key],
            }
            for key in CATEGORY_ORDER
        ],
    ]

    topic_defs = (
        ("all", "All Topics"),
        ("beginner-friendly", "Beginner Friendly"),
        ("has-prize", "Has Prize"),
        ("ai", "AI / ML"),
        ("cybersecurity", "Cybersecurity"),
        ("data-science", "Data Science"),
        ("web3", "Web3"),
        ("student-only", "Student Only"),
    )
    topics_meta = [
        {
            "key": t_key,
            "label": t_label,
            "count": len(active) if t_key == "all" else sum(1 for e in active if t_key in e.tags),
        }
        for t_key, t_label in topic_defs
    ]

    metrics = {
        "active": len(active),
        "new": sum(1 for c in cards if c["is_new"]),
        "closing": sum(1 for c in cards if c["status"] == "closing_soon"),
        "africa": sum(1 for c in cards if c["is_africa"]),
        "nigeria": sum(1 for c in cards if c["region"] == "nigeria"),
        "global": sum(1 for c in cards if c["region"] == "global"),
        "online": sum(1 for c in cards if c["format"] == "online"),
        "in_person": sum(1 for c in cards if c["format"] != "online"),
    }

    env = Environment(
        loader=FileSystemLoader(str(templates_dir)),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    template = env.get_template("index.html")
    return template.render(
        site_title=site_title,
        date_short=now.strftime("%d.%m.%Y"),
        issue_stamp=now.strftime("ED // %b %Y").upper(),
        updated_label=now.strftime("%a, %d %b %Y · %H:%M %Z").upper(),
        cards=cards,
        categories=categories_meta,
        topics=topics_meta,
        metrics=metrics,
        submit_url=submit_url,
        repo_url=clean_repo,
    )


def build_static_site(
    events: list[Event],
    now: datetime,
    dist_dir: Path,
    site_title: str = "HackSearch",
    site_url: str = "",
    repo_url: str = "",
    new_window_days: int = 7,
    templates_dir: Path = DEFAULT_TEMPLATES_DIR,
    source_health: dict[str, dict[str, Any]] | None = None,
    logger: logging.Logger | None = None,
) -> None:
    """Build `dist/index.html`, assets, `feed.xml`, `calendar.ics`, and `api/v1/*.json`."""
    dist_dir.mkdir(parents=True, exist_ok=True)
    active = sort_events([e for e in events if e.is_active], now.date(), new_window_days)

    html_out = render_site_html(
        active,
        now=now,
        site_title=site_title,
        repo_url=repo_url,
        new_window_days=new_window_days,
        templates_dir=templates_dir,
    )
    (dist_dir / "index.html").write_text(html_out, encoding="utf-8")
    shutil.copyfile(templates_dir / "styles.css", dist_dir / "styles.css")
    shutil.copyfile(templates_dir / "app.js", dist_dir / "app.js")
    globe_src = templates_dir / "globe.js"
    if globe_src.exists():
        shutil.copyfile(globe_src, dist_dir / "globe.js")
    (dist_dir / "feed.xml").write_text(
        render_rss(active, now=now, site_title=site_title, site_url=site_url),
        encoding="utf-8",
    )
    with (dist_dir / "calendar.ics").open("w", encoding="utf-8", newline="") as handle:
        handle.write(render_ics(active, now=now, site_title=site_title))
    write_public_api(
        active,
        now=now,
        dist_dir=dist_dir,
        site_title=site_title,
        site_url=site_url,
        new_window_days=new_window_days,
        source_labels=SOURCE_LABELS,
        region_labels=REGION_LABELS,
        countdown_fn=countdown_label,
        source_health=source_health,
    )
    if logger:
        logger.info(
            "Built static bundle in %s (%d active events, index.html=%d bytes).",
            dist_dir,
            len(active),
            len(html_out.encode("utf-8")),
        )


def render_plain_text(events: list[Event], now: datetime, new_window_days: int = 7) -> str:
    """Compact terminal digest for `--dry-run` inspection."""
    today = now.date()
    active = sort_events([e for e in events if e.is_active], today, new_window_days)
    new_count = sum(1 for e in active if is_new_event(e, today, new_window_days))
    lines = [
        f"HACKSEARCH — {now.strftime('%B %d, %Y')}",
        "=" * 56,
        f"Total Active Events: {len(active)} ({new_count} NEW)",
        "Focus: Online/Global + Nigeria & Africa",
        "",
    ]
    if not active:
        lines.append("No active qualifying events in store.")
        return "\n".join(lines)

    for key in CATEGORY_ORDER:
        items = [e for e in active if e.category == key]
        if not items:
            continue
        lines.append(f"# {CATEGORIES[key][0].upper()} ({len(items)})")
        lines.append("-" * 56)
        for ev in items:
            badge = "[NEW]" if is_new_event(ev, today, new_window_days) else "[OPEN]"
            lines.append(f"{badge} {ev.name} [{ev.status_label}]")
            lines.append(f"  Dates  : {format_dates_line(ev)}")
            lines.append(f"  Format : {ev.format_label} — {ev.location} ({ev.region})")
            if ev.prize_pool:
                lines.append(f"  Prize  : {ev.prize_pool}")
            lines.append(f"  Link   : {ev.url}")
            lines.append("")
    return "\n".join(lines)
