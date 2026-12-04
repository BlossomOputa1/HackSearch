"""Structured run summary & rejection-reason reporting (NFR Transparency / FR-6).

Generates both a machine-readable `run_report.json` (consumed by `alerts.py`) and a
GitHub-Flavored Markdown report appended to `$GITHUB_STEP_SUMMARY`.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from src.models import Event
from src.store.repository import is_new_event


@dataclass
class DropRecord:
    name: str
    url: str
    source: str
    stage: str
    reason: str


@dataclass
class SourceStat:
    name: str
    fetched: int = 0
    kept: int = 0
    consecutive_zeros: int = 0
    error: str | None = None


@dataclass
class RunReport:
    mode: str
    timestamp: str
    healthy: bool = True
    health_reasons: list[str] = field(default_factory=list)
    active_count: int = 0
    new_count: int = 0
    closing_count: int = 0
    ongoing_count: int = 0
    expired_count: int = 0
    sources: list[SourceStat] = field(default_factory=list)
    dropped: list[DropRecord] = field(default_factory=list)

    def record_drop(
        self, name: str, url: str, stage: str, reason: str, source: str = "web-search"
    ) -> None:
        self.dropped.append(
            DropRecord(name=name, url=url, source=source, stage=stage, reason=reason)
        )

    def populate_counts(self, events: list[Event], today: date, new_window_days: int = 7) -> None:
        active = [e for e in events if e.is_active]
        self.active_count = len(active)
        self.new_count = sum(1 for e in active if is_new_event(e, today, new_window_days))
        self.closing_count = sum(1 for e in active if e.status == "closing_soon")
        self.ongoing_count = sum(1 for e in active if e.status == "ongoing")
        self.expired_count = sum(1 for e in events if e.status == "expired")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n", "utf-8")

    @classmethod
    def load_json(cls, path: Path) -> dict[str, Any] | None:
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    def to_markdown(self) -> str:
        badge = "✅ HEALTHY" if self.healthy else "⚠️ ATTENTION REQUIRED"
        lines = [
            f"## HackSearch Pipeline Summary — `{self.mode.upper()}` ({badge})",
            f"- **Timestamp:** `{self.timestamp}`",
            (
                f"- **Store Counts:** `{self.active_count}` active "
                f"(`{self.new_count}` new · `{self.closing_count}` closing soon · "
                f"`{self.ongoing_count}` ongoing) · `{self.expired_count}` expired retained"
            ),
        ]
        if self.health_reasons:
            lines.append("- **Health Warnings:**")
            for reason in self.health_reasons:
                lines.append(f"  - `{reason}`")
        lines.append("")

        if self.sources:
            lines.extend(
                [
                    "### Source Telemetry",
                    "| Source | Raw Fetched | Verified Kept | Consecutive 0s | Status |",
                    "| --- | ---: | ---: | ---: | --- |",
                ]
            )
            for src in self.sources:
                status = f"❌ `{src.error}`" if src.error else "✅ OK"
                lines.append(
                    f"| `{src.name}` | {src.fetched} | {src.kept} | "
                    f"{src.consecutive_zeros} | {status} |"
                )
            lines.append("")

        lines.append(f"### Dropped / Rejected Candidates ({len(self.dropped)})")
        if not self.dropped:
            lines.append("_No candidates were rejected during this run._")
        else:
            lines.extend(
                [
                    "| Event | Source | Stage | Explicit Rejection Reason |",
                    "| --- | --- | --- | --- |",
                ]
            )
            for item in self.dropped[:50]:
                safe_name = item.name.replace("|", "\\|")[:70]
                safe_reason = item.reason.replace("|", "\\|")
                link = (
                    f"[{safe_name}]({item.url})" if item.url.startswith("https://") else safe_name
                )
                lines.append(f"| {link} | `{item.source}` | `{item.stage}` | {safe_reason} |")
            if len(self.dropped) > 50:
                lines.append(f"\n_...and {len(self.dropped) - 50} additional dropped items._")
        lines.append("")
        return "\n".join(lines)

    def write_step_summary(self, explicit_path: Path | None = None) -> Path | None:
        target = explicit_path
        if target is None:
            env_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
            if env_path:
                target = Path(env_path)
        if target is None:
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(self.to_markdown() + "\n")
        return target
