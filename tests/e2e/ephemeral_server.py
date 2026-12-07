#!/usr/bin/env python3
"""
Ephemeral, Isolated Test Server Launcher for Playwright Browser E2E Tests.

Copies `dashboard/`, `scripts/`, `tests/`, `.githooks/`, and `.github/` into a fresh
temporary directory populated strictly with clean starter fixtures so browser tests
NEVER read or mutate the user's real applications, profile, resume, or live server.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_SOURCE_DIR = Path(__file__).resolve().parent.parent.parent

STARTER_PROFILE = {
    "candidate": {
        "name": "Your Name",
        "email": "your.email@example.com",
        "phone": "",
        "location": "Your City, State",
        "linkedin": "",
        "github": "",
        "portfolio": "",
    },
    "search_preferences": {
        "target_roles": ["Staff SRE / CloudOps Engineer", "Quality Engineering Lead"],
        "locations": ["United States", "Remote"],
        "work_arrangements": ["Remote"],
        "min_base_salary": 120000,
        "industries_of_interest": ["Observability", "EdTech"],
    },
    "standard_application_answers": {
        "work_authorization": "Authorized to work in the United States",
        "requires_sponsorship": "No",
        "willing_to_relocate": "No (Prefer Remote)",
        "earliest_start_date": "2 weeks",
    },
    "work_search_reporting": {
        "state_code": "generic",
        "agency_short": "UI Work Search",
        "agency_name": "State Unemployment Insurance Work Search",
        "portal_url": "",
        "weekly_quota": 3,
    },
    "ai_settings": {
        "enabled": False,
        "preferred_cli": "none",
    },
}

STARTER_MASTER_MD = (
    "# Your Name\n\n"
    "Replace this file with your canonical Markdown resume in Setup Step 2.\n"
)

STARTER_COVER_MD = (
    "# Your Name\n\n"
    "{{DATE}}\n\n"
    "Hiring Team\n"
    "{{COMPANY}}\n\n"
    "**Re: {{ROLE}}**\n\n"
    "Dear Hiring Team,\n"
)

STARTER_QA_TRACK_MD = """# Jordan Taylor

**Quality Engineering & Release Governance Lead**
Denver, CO · 555-234-5678 · jordan.taylor@example.org

## Professional Summary

Quality engineering leader specializing in Playwright E2E automation, CI/CD release gates, and observability telemetry.

## Core Competencies

- **QA Automation:** Playwright, TypeScript, pytest, API contract testing, CI/CD gates
- **Observability:** OpenTelemetry, Grafana, Prometheus, incident reduction

## Professional Experience

### Lead QA Engineer | Northstar EdTech – Remote
2020 – Present

- Built Playwright E2E regression suites guarding release pipelines and API integrations.
"""


def _build_ephemeral_workspace(source_dir: Path) -> Path:
    ws = Path(tempfile.mkdtemp(prefix="jscc-e2e-"))
    ignore = shutil.ignore_patterns(
        "__pycache__",
        "*.pyc",
        ".DS_Store",
        "node_modules",
        "playwright-report",
        "test-results",
    )

    for folder in ("dashboard", "scripts", "tests", ".githooks", ".github"):
        src = source_dir / folder
        if src.exists():
            shutil.copytree(src, ws / folder, ignore=ignore)

    for fname in ("package.json", "playwright.config.js", "README.md"):
        src_f = source_dir / fname
        if src_f.exists() and src_f.is_file():
            shutil.copy2(src_f, ws / fname)

    (ws / "master" / "tracks").mkdir(parents=True, exist_ok=True)
    (ws / "master" / "exports").mkdir(parents=True, exist_ok=True)
    (ws / "tracker" / "reports").mkdir(parents=True, exist_ok=True)
    (ws / "applications").mkdir(parents=True, exist_ok=True)

    (ws / "master" / "profile.json").write_text(json.dumps(STARTER_PROFILE, indent=2) + "\n", encoding="utf-8")
    (ws / "master" / "master-resume.md").write_text(STARTER_MASTER_MD, encoding="utf-8")
    (ws / "master" / "cover-letter-template.md").write_text(STARTER_COVER_MD, encoding="utf-8")
    (ws / "master" / "tracks" / "qa-release-leadership-resume.md").write_text(STARTER_QA_TRACK_MD, encoding="utf-8")
    (ws / "tracker" / "applications.json").write_text(json.dumps({"applications": []}, indent=2) + "\n", encoding="utf-8")
    (ws / "tracker" / "sync_state.json").write_text("{}\n", encoding="utf-8")
    return ws


def main() -> int:
    parser = argparse.ArgumentParser(description="Launch isolated ephemeral test server for Playwright E2E.")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "18089")))
    parser.add_argument(
        "--source-dir",
        default=os.environ.get("E2E_SOURCE_DIR") or str(DEFAULT_SOURCE_DIR),
        help="Source repository directory to copy dashboard/scripts/tests from.",
    )
    args = parser.parse_args()

    src_dir = Path(args.source_dir).resolve()
    ws = _build_ephemeral_workspace(src_dir)
    env = os.environ.copy()
    env["PORT"] = str(args.port)
    env["JOBSEARCH_NO_BG"] = "1"
    env.setdefault("JOBSEARCH_DISABLE_BROWSER_SCOUT", "1")
    env.setdefault("JOBSEARCH_DISABLE_GMAIL_ALERTS", "1")
    env["PYTHONUNBUFFERED"] = "1"

    child = subprocess.Popen(
        [sys.executable, str(ws / "dashboard" / "server.py"), "--port", str(args.port), "--no-bg"],
        cwd=str(ws),
        env=env,
    )

    def _cleanup_and_exit(signum: int, _frame: object) -> None:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
        shutil.rmtree(ws, ignore_errors=True)
        raise SystemExit(0)

    signal.signal(signal.SIGINT, _cleanup_and_exit)
    signal.signal(signal.SIGTERM, _cleanup_and_exit)

    try:
        return child.wait()
    finally:
        if child.poll() is None:
            child.kill()
        shutil.rmtree(ws, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
