"""Maintainer failure alerting via a single deduplicated `[pipeline-health]` GitHub Issue (FR-6).

Can be invoked programmatically or as a standalone post-run step in GitHub Actions:
    python -m src.pipeline.alerts --outcome success --report .run_report.json
"""

from __future__ import annotations

import argparse
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from src.pipeline.report import RunReport

ISSUE_LABEL = "pipeline-health"
ISSUE_TITLE = "[pipeline-health] HackSearch pipeline health alert"
API_BASE = "https://api.github.com"
WAT = timezone(timedelta(hours=1), name="WAT")


@dataclass(frozen=True)
class HealthEvaluation:
    healthy: bool
    reasons: list[str] = field(default_factory=list)


def evaluate_health(
    step_outcome: str = "success",
    report: dict[str, Any] | None = None,
    consecutive_zero_threshold: int = 2,
) -> HealthEvaluation:
    """Determine whether the pipeline run requires maintainer intervention."""
    reasons: list[str] = []
    if step_outcome != "success":
        reasons.append(f"Pipeline execution step finished with outcome '{step_outcome}'.")

    if report is None:
        if step_outcome == "success":
            reasons.append("Missing `run_report.json` output from pipeline execution.")
        return HealthEvaluation(healthy=False, reasons=reasons)

    for msg in report.get("health_reasons") or []:
        if msg not in reasons:
            reasons.append(str(msg))

    mode = str(report.get("mode") or "refresh")
    sources = report.get("sources") or []
    total_fetched = sum(int(s.get("fetched", 0)) for s in sources if isinstance(s, dict))

    for src in sources:
        if not isinstance(src, dict):
            continue
        name = src.get("name", "unknown")
        if src.get("error"):
            reasons.append(f"Source '{name}' raised error: {src['error']}")
        if int(src.get("consecutive_zeros", 0)) >= consecutive_zero_threshold:
            reasons.append(
                f"Source '{name}' returned 0 results for "
                f"{src['consecutive_zeros']} consecutive discovery runs."
            )

    if mode == "discover":
        if sources and total_fetched == 0:
            reasons.append("Discovery run fetched 0 raw items across all configured sources.")
        if int(report.get("active_count", 0)) == 0:
            reasons.append("Store contains 0 active events after discovery run.")

    return HealthEvaluation(healthy=(len(reasons) == 0), reasons=reasons)


def _gh_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _ensure_label(repo: str, token: str) -> None:
    url = f"{API_BASE}/repos/{repo}/labels"
    try:
        resp = requests.get(f"{url}/{ISSUE_LABEL}", headers=_gh_headers(token), timeout=10)
        if resp.status_code == 404:
            requests.post(
                url,
                headers=_gh_headers(token),
                json={
                    "name": ISSUE_LABEL,
                    "color": "d93f0b",
                    "description": "Automated HackSearch pipeline health alerts",
                },
                timeout=10,
            )
    except requests.RequestException:
        pass


def _build_issue_body(health: HealthEvaluation, timestamp: str, run_url: str) -> str:
    bullets = "\n".join(f"- {r}" for r in health.reasons)
    run_line = f"\n**Workflow Run:** {run_url}\n" if run_url else "\n"
    return (
        "### ⚠️ HackSearch Automated Pipeline Alert\n\n"
        f"**Last Detected:** `{timestamp}`\n"
        f"{run_line}\n"
        "#### Diagnostic Reasons\n"
        f"{bullets}\n\n"
        "_This single deduplicated issue is updated automatically while unhealthy "
        "and closed automatically once a subsequent run succeeds._\n"
    )


def sync_github_health_issue(
    health: HealthEvaluation,
    repo: str,
    token: str,
    timestamp: str,
    run_url: str = "",
    logger: logging.Logger | None = None,
) -> str:
    """Create, update, or auto-close the single `[pipeline-health]` GitHub Issue.

    Returns an action tag: 'noop' | 'created:#N' | 'updated:#N' | 'closed:#N' | 'error'.
    """
    headers = _gh_headers(token)
    issues_url = f"{API_BASE}/repos/{repo}/issues"
    try:
        resp = requests.get(
            issues_url,
            headers=headers,
            params={"state": "open", "labels": ISSUE_LABEL, "per_page": 10},
            timeout=15,
        )
        resp.raise_for_status()
        open_issues = [i for i in resp.json() if "pull_request" not in i]
    except (requests.RequestException, ValueError) as exc:
        if logger:
            logger.error("Failed to query GitHub issues for %s: %s", repo, exc)
        return "error"

    existing = open_issues[0] if open_issues else None

    if health.healthy:
        if existing is None:
            return "noop"
        num = existing["number"]
        try:
            requests.post(
                f"{issues_url}/{num}/comments",
                headers=headers,
                json={"body": f"✅ Pipeline recovered cleanly at `{timestamp}`."},
                timeout=15,
            ).raise_for_status()
            requests.patch(
                f"{issues_url}/{num}",
                headers=headers,
                json={"state": "closed"},
                timeout=15,
            ).raise_for_status()
            return f"closed:#{num}"
        except requests.RequestException as exc:
            if logger:
                logger.error("Failed to close recovered health issue #%s: %s", num, exc)
            return "error"

    _ensure_label(repo, token)
    body = _build_issue_body(health, timestamp=timestamp, run_url=run_url)

    if existing is not None:
        num = existing["number"]
        comment = (
            f"🔄 Still unhealthy at `{timestamp}`"
            + (f" ([view run]({run_url}))" if run_url else "")
            + ":\n"
            + "\n".join(f"- {r}" for r in health.reasons)
        )
        try:
            requests.patch(
                f"{issues_url}/{num}", headers=headers, json={"body": body}, timeout=15
            ).raise_for_status()
            requests.post(
                f"{issues_url}/{num}/comments",
                headers=headers,
                json={"body": comment},
                timeout=15,
            ).raise_for_status()
            return f"updated:#{num}"
        except requests.RequestException as exc:
            if logger:
                logger.error("Failed to update health issue #%s: %s", num, exc)
            return "error"

    try:
        created = requests.post(
            issues_url,
            headers=headers,
            json={"title": ISSUE_TITLE, "body": body, "labels": [ISSUE_LABEL]},
            timeout=15,
        )
        created.raise_for_status()
        num = created.json().get("number", "?")
        return f"created:#{num}"
    except (requests.RequestException, ValueError) as exc:
        if logger:
            logger.error("Failed to open health issue: %s", exc)
        return "error"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate pipeline health and sync GitHub Issue.")
    parser.add_argument("--outcome", default="success", help="Prior workflow step outcome.")
    parser.add_argument("--report", type=Path, default=Path("dist/run_report.json"))
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-8s | %(message)s")
    logger = logging.getLogger("hacksearch.alerts")

    report = RunReport.load_json(args.report)
    health = evaluate_health(step_outcome=args.outcome, report=report)
    now_str = datetime.now(tz=WAT).isoformat(timespec="seconds")

    if health.healthy:
        logger.info("Pipeline health check passed.")
    else:
        for reason in health.reasons:
            logger.warning("Health alert: %s", reason)

    repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    token = os.getenv("GITHUB_TOKEN", "").strip()
    server = os.getenv("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    run_id = os.getenv("GITHUB_RUN_ID", "").strip()
    run_url = f"{server}/{repo}/actions/runs/{run_id}" if (repo and run_id) else ""

    if repo and token:
        action = sync_github_health_issue(
            health, repo=repo, token=token, timestamp=now_str, run_url=run_url, logger=logger
        )
        logger.info("GitHub health issue sync result: %s", action)
    else:
        logger.info("GITHUB_REPOSITORY/GITHUB_TOKEN not set; skipping GitHub Issue API call.")

    return 0 if health.healthy else 1


if __name__ == "__main__":
    raise SystemExit(main())
