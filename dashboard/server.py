#!/usr/bin/env python3
"""
Local Web Dashboard Server + Gmail Auto-Poller for the Job Search Command Center.
Run:
  python3 dashboard/server.py
Then open http://localhost:8080 in your browser.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import gzip
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import shutil
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from apply_helper import generate_autofill_snippet  # noqa: E402
from build_docs import build_application_docs, build_single_markdown, get_candidate_file_prefix  # noqa: E402
from email_sender import (  # noqa: E402
    build_gmail_web_compose_url,
    build_hiring_manager_outreach_kit,
    get_default_update_email,
    get_followup_queue,
    log_outreach_touchpoint,
    resolve_company_outreach_profile,
    resolve_followup_companies_batch,
    send_or_draft_application_email,
)
from gdrive_sync import (  # noqa: E402
    load_profile,
    pull_master_from_google_doc,
    push_application_to_drive,
    push_master_and_tracks_to_drive,
    save_profile,
)
from gmail_sync import (  # noqa: E402
    clear_simulated_events,
    simulate_incoming_email,
    sync_gmail_inbox,
)
from interview_engine import (  # noqa: E402
    ensure_interviews_list,
    generate_interview_prep_sheet,
    sync_interview_action_summary,
)
from job_manager import (  # noqa: E402
    APPS_DIR,
    MASTER_MD_PATH,
    TRACK_LABELS,
    add_timeline_event,
    create_or_update_application,
    delete_timeline_event,
    get_track_labels,
    load_application_record,
    load_timeline,
    load_tracker,
    now_iso,
    permanently_delete_application,
    rescore_application,
    save_tracker,
    switch_application_track,
    update_application_status,
)
from slack_notify import (  # noqa: E402
    get_slack_config,
    load_sync_state,
    save_slack_config,
    send_test_slack_notification,
)
from job_discovery import (  # noqa: E402
    load_cached_discovered_jobs,
    run_github_backup,
)
from passion_scout import (  # noqa: E402
    add_watchlist_boards,
    agent_auto_populate_watchlists,
    agent_expand_watchlist,
    delete_feedback_rule,
    load_passion_profile,
    load_scout_feedback,
    record_job_feedback,
    run_morning_scout_digest,
    run_passion_scout,
    save_passion_profile,
)
from log_auditor import (  # noqa: E402
    _load_audit_state,
    create_manual_bug,
    list_bugs_summary,
    scan_server_logs,
    update_bug_status,
)
from question_crafter import clarify_application_question, craft_application_answer  # noqa: E402
import story_bank  # noqa: E402
from resume_importer import import_resume_file  # noqa: E402
from resume_tailor import (  # noqa: E402
    _resolve_local_ai_binaries,
    check_local_ai_cli_health,
    fetch_job_posting_from_url,
    tailor_application_materials,
)
from run_quality_gates import (  # noqa: E402
    load_last_gate_report,
    run_all_gates,
)
from unemployment_report import (  # noqa: E402
    generate_unemployment_report,
    get_work_search_config,
    save_work_search_config,
)

_TRACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,60}$")


def _deep_merge_dicts(base: dict, updates: dict) -> dict:
    """Recursively merge dict updates into base without dropping untouched nested keys."""
    out = dict(base or {})
    for k, v in (updates or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_dicts(out[k], v)
        else:
            out[k] = v
    return out


def _compute_setup_status(profile: Optional[dict] = None, include_files: bool = False) -> dict:
    """Inspect onboarding completion checklist, local AI CLI availability, and editable templates."""
    prof = profile if profile is not None else load_profile()
    cand = prof.get("candidate") or {}
    cand_name = str(cand.get("name") or "").strip()
    cand_email = str(cand.get("email") or "").strip().lower()
    profile_done = bool(
        cand_name
        and cand_name.lower() != "your name"
        and cand_email
        and cand_email != "your.email@example.com"
    )

    master_md = MASTER_MD_PATH.read_text(encoding="utf-8", errors="replace") if MASTER_MD_PATH.exists() else ""
    resume_done = bool(
        master_md.strip()
        and "# Your Name" not in master_md
        and "Replace this file with your canonical" not in master_md
        and len(master_md.strip()) >= 120
    )

    tracks_dir = ROOT_DIR / "master" / "tracks"
    track_files = sorted(tracks_dir.glob("*.md")) if tracks_dir.exists() else []
    tracks_count = len(track_files)

    cover_path = ROOT_DIR / "master" / "cover-letter-template.md"
    cover_md = cover_path.read_text(encoding="utf-8", errors="replace") if cover_path.exists() else ""
    cover_done = bool(cover_md.strip() and "Your Name" not in cover_md)

    ws_cfg = get_work_search_config()
    work_search_done = bool(ws_cfg.get("state_code", "generic") != "generic" or profile_done)

    slack_cfg = get_slack_config()
    slack_configured = bool((slack_cfg.get("slack_webhook_url") or "").strip())

    gd_cfg = prof.get("google_drive") or {}
    gdrive_configured = bool((gd_cfg.get("apps_script_webhook_url") or "").strip())

    agy_bin, claude_bin, gemini_bin = _resolve_local_ai_binaries()
    ai_cfg = prof.get("ai_settings") or {}
    ai_enabled = True if ai_cfg.get("enabled") is None else bool(ai_cfg.get("enabled"))
    preferred_cli = str(ai_cfg.get("preferred_cli") or "auto").strip().lower()
    if preferred_cli not in ("auto", "agy", "claude", "gemini", "none"):
        preferred_cli = "auto"

    res = {
        "is_unconfigured": not (profile_done and resume_done),
        "profile_done": profile_done,
        "resume_done": resume_done,
        "tracks_count": tracks_count,
        "cover_done": cover_done,
        "work_search_done": work_search_done,
        "slack_configured": slack_configured,
        "gdrive_configured": gdrive_configured,
        "agy_installed": bool(agy_bin),
        "gemini_installed": bool(gemini_bin),
        "claude_installed": bool(claude_bin),
        "ai_cli_available": bool(agy_bin or claude_bin or gemini_bin),
        "ai_settings": {"enabled": ai_enabled, "preferred_cli": preferred_cli},
    }

    if include_files:
        labels = get_track_labels()
        tracks_list = [
            {
                "id": p.stem,
                "filename": p.name,
                "label": labels.get(p.stem, p.stem),
                "content": p.read_text(encoding="utf-8", errors="replace"),
            }
            for p in track_files
        ]
        gs_path = ROOT_DIR / "scripts" / "GoogleDriveBridge.gs"
        apps_script_code = gs_path.read_text(encoding="utf-8", errors="replace") if gs_path.exists() else ""
        res["tracks"] = tracks_list
        res["cover_letter_template"] = cover_md
        res["master_resume"] = master_md
        res["apps_script_code"] = apps_script_code
    return res

DASHBOARD_DIR = Path(__file__).resolve().parent
AUTH_SECRET_PATH = ROOT_DIR / "tracker" / "auth_secret.key"
SESSION_COOKIE_NAME = "jscc_session"
STATE_COOKIE_NAME = "jscc_oauth_state"
MAX_JSON_BODY_BYTES = 15 * 1024 * 1024  # 15 MB cap (allows 10 MB base64 uploads)
ALLOWED_EXPORT_EXTENSIONS = frozenset({".pdf", ".docx", ".html", ".csv", ".md", ".png", ".svg"})
_SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
)


class PayloadTooLargeError(ValueError):
    """Raised when an HTTP request Content-Length exceeds MAX_JSON_BODY_BYTES."""


_APP_TASKS: dict[str, dict] = {}
_APP_TASKS_LOCK = threading.Lock()
_TASK_ID_RE = re.compile(r"^[a-f0-9]{12,32}$")

_CREATE_PIPELINE_STEPS: list[tuple[str, str]] = [
    ("init", "Initializing application workspace"),
    ("fetch_jd", "Fetching job posting & salary details"),
    ("select_track", "Selecting optimal resume track"),
    ("company_research", "Researching company & role context"),
    ("tailor_resume", "Creating custom resume"),
    ("tailor_cover", "Creating custom cover letter"),
    ("ats_fit", "Computing ATS keyword fit & Q&A prep"),
    ("build_exports", "Exporting HTML, DOCX & PDF files"),
    ("finalize", "Saving tracker & opening workspace"),
]

_TAILOR_PIPELINE_STEPS: list[tuple[str, str]] = [
    ("fetch_jd", "Fetching job posting & salary details"),
    ("select_track", "Selecting optimal resume track"),
    ("tailor_resume", "Creating custom resume"),
    ("tailor_cover", "Creating custom cover letter"),
    ("ats_fit", "Computing ATS keyword fit score"),
    ("build_exports", "Exporting HTML, DOCX & PDF files"),
    ("finalize", "Updating pipeline tracker"),
]


def _prune_expired_tasks_locked(now_ts: float, max_age_sec: int = 1800, max_items: int = 100) -> None:
    """Prune completed/errored tasks older than max_age_sec or over max_items (lock held)."""
    expired = [
        tid
        for tid, item in _APP_TASKS.items()
        if item.get("finished_at") and (now_ts - float(item["finished_at"])) > max_age_sec
    ]
    for tid in expired:
        _APP_TASKS.pop(tid, None)
    if len(_APP_TASKS) > max_items:
        ordered = sorted(_APP_TASKS.items(), key=lambda kv: float(kv[1].get("started_at") or 0.0))
        for tid, _ in ordered[: len(_APP_TASKS) - max_items]:
            _APP_TASKS.pop(tid, None)


def _create_async_task(
    kind: str,
    title: str,
    subtitle: str,
    step_defs: list[tuple[str, str]],
) -> tuple[str, Callable[[str, str, int, str], None]]:
    """Register an async UI task and return `(task_id, progress_cb)`."""
    task_id = secrets.token_hex(12)
    now_ts = time.time()
    steps = [
        {
            "key": k,
            "label": lbl,
            "status": "active" if idx == 0 else "pending",
            "detail": "",
            "duration_s": None,
        }
        for idx, (k, lbl) in enumerate(step_defs)
    ]
    first_key = step_defs[0][0] if step_defs else ""
    first_lbl = step_defs[0][1] if step_defs else title
    with _APP_TASKS_LOCK:
        _prune_expired_tasks_locked(now_ts)
        _APP_TASKS[task_id] = {
            "task_id": task_id,
            "kind": kind,
            "title": title,
            "subtitle": subtitle,
            "status": "running",
            "percent": 4,
            "current_step": first_key,
            "current_label": first_lbl,
            "detail": "Starting...",
            "steps": steps,
            "started_at": now_ts,
            "step_started_at": now_ts,
            "finished_at": None,
            "result": None,
            "error": "",
        }

    def _progress_cb(step_key: str, label: str, percent: int, detail: str = "") -> None:
        now = time.time()
        with _APP_TASKS_LOCK:
            task = _APP_TASKS.get(task_id)
            if not task or task.get("status") != "running":
                return
            steps_list = task.get("steps") or []
            idx = next((i for i, s in enumerate(steps_list) if s.get("key") == step_key), -1)
            prev_step = task.get("current_step") or ""
            prev_step_ts = float(task.get("step_started_at") or now)
            if idx >= 0:
                for i, step in enumerate(steps_list):
                    if i < idx:
                        if step.get("status") == "active" and step.get("duration_s") is None:
                            step["duration_s"] = round(max(0.0, now - prev_step_ts), 1)
                        step["status"] = "done"
                    elif i == idx:
                        step["status"] = "active"
                        if label:
                            step["label"] = label
                        if detail:
                            step["detail"] = detail
                    else:
                        if step.get("status") != "done":
                            step["status"] = "pending"
                if step_key != prev_step:
                    task["step_started_at"] = now
            task["current_step"] = step_key
            if label:
                task["current_label"] = label
            if detail:
                task["detail"] = detail
            clamped_pct = max(int(task.get("percent") or 0), min(99, int(percent)))
            task["percent"] = clamped_pct

    return task_id, _progress_cb


def _finish_async_task(
    task_id: str,
    ok: bool,
    result: Optional[dict] = None,
    error: str = "",
) -> None:
    now = time.time()
    with _APP_TASKS_LOCK:
        task = _APP_TASKS.get(task_id)
        if not task:
            return
        task["finished_at"] = now
        prev_step_ts = float(task.get("step_started_at") or now)
        steps_list = task.get("steps") or []
        if ok:
            task["status"] = "done"
            task["percent"] = 100
            task["current_label"] = "Workspace ready!"
            task["detail"] = "All tailored documents and exports are complete."
            task["result"] = result or {"ok": True}
            task["error"] = ""
            for step in steps_list:
                if step.get("status") == "active" and step.get("duration_s") is None:
                    step["duration_s"] = round(max(0.0, now - prev_step_ts), 1)
                step["status"] = "done"
        else:
            task["status"] = "error"
            task["error"] = error or "Operation failed"
            task["detail"] = task["error"]
            for step in steps_list:
                if step.get("status") == "active":
                    if step.get("duration_s") is None:
                        step["duration_s"] = round(max(0.0, now - prev_step_ts), 1)
                    step["status"] = "error"


def _get_async_task_snapshot(task_id: str) -> Optional[dict]:
    now = time.time()
    with _APP_TASKS_LOCK:
        task = _APP_TASKS.get(task_id)
        if not task:
            return None
        end_ts = float(task.get("finished_at") or now)
        started_ts = float(task.get("started_at") or now)
        step_started_ts = float(task.get("step_started_at") or now)
        return {
            "task_id": task["task_id"],
            "kind": task["kind"],
            "title": task["title"],
            "subtitle": task["subtitle"],
            "status": task["status"],
            "percent": task["percent"],
            "current_step": task["current_step"],
            "current_label": task["current_label"],
            "detail": task["detail"],
            "steps": [dict(s) for s in (task.get("steps") or [])],
            "elapsed_s": round(max(0.0, end_ts - started_ts), 1),
            "step_elapsed_s": round(max(0.0, end_ts - step_started_ts), 1),
            "result": task.get("result"),
            "error": task.get("error", ""),
        }


def _is_loopback_origin(origin: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(origin)
        return parsed.scheme == "http" and (parsed.hostname or "").lower() in ("localhost", "127.0.0.1")
    except Exception:
        return False


def resolve_safe_export_file(root_dir: Path, rel_path: str) -> Optional[Path]:
    """
    Strictly resolve `/files/...` requests to an explicit allowlist of generated
    export and report artifacts ONLY (never config, secrets, OAuth keys, or source code).
    """
    clean_rel = (rel_path or "").strip()
    if not clean_rel or "\x00" in clean_rel or "\\" in clean_rel or clean_rel.startswith("/"):
        return None
    base_root = root_dir.resolve()
    try:
        target = (base_root / clean_rel).resolve()
    except Exception:
        return None
    if not target.is_file() or target.suffix.lower() not in ALLOWED_EXPORT_EXTENSIONS:
        return None

    master_exports = (base_root / "master" / "exports").resolve()
    tracker_reports = (base_root / "tracker" / "reports").resolve()
    apps_root = (base_root / "applications").resolve()

    if target.is_relative_to(master_exports) and target.parent == master_exports:
        return target
    if target.is_relative_to(tracker_reports) and target.parent == tracker_reports:
        return target
    if target.is_relative_to(apps_root):
        rel_parts = target.relative_to(apps_root).parts
        if len(rel_parts) == 3 and rel_parts[1] == "exports":
            return target
    return None


def _get_auth_secret() -> bytes:
    env_sec = (os.environ.get("AUTH_SESSION_SECRET") or "").strip()
    if env_sec:
        return env_sec.encode("utf-8")
    if AUTH_SECRET_PATH.exists():
        return AUTH_SECRET_PATH.read_text(encoding="utf-8").strip().encode("utf-8")
    AUTH_SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
    new_sec = secrets.token_hex(32)
    AUTH_SECRET_PATH.write_text(new_sec, encoding="utf-8")
    try:
        os.chmod(AUTH_SECRET_PATH, 0o600)
    except Exception:
        pass
    return new_sec.encode("utf-8")


def _get_google_oauth_config() -> dict:
    profile = load_profile() or {}
    go = profile.get("google_oauth") or {}
    client_id = (os.environ.get("GOOGLE_OAUTH_CLIENT_ID") or go.get("client_id") or "").strip()
    client_secret = (os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET") or go.get("client_secret") or "").strip()
    raw_allowed = os.environ.get("ALLOWED_EMAILS") or go.get("allowed_emails") or []
    if isinstance(raw_allowed, str):
        allowed = [e.strip().lower() for e in raw_allowed.split(",") if e.strip()]
    else:
        allowed = [str(e).strip().lower() for e in raw_allowed if str(e).strip()]
    if not allowed and profile.get("email"):
        allowed = [str(profile.get("email")).strip().lower()]
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "allowed_emails": allowed,
        "configured": bool(client_id and client_secret and allowed),
    }


def _sign_token(payload: dict, ttl_seconds: int = 86400 * 7) -> str:
    data = dict(payload)
    data["exp"] = int(time.time()) + ttl_seconds
    raw = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_get_auth_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _verify_token(token: str) -> dict | None:
    if not token or "." not in token:
        return None
    b64, sig = token.rsplit(".", 1)
    expected = hmac.new(_get_auth_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        pad = "=" * (-len(b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(b64 + pad).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return data
    except Exception:
        return None


def _get_request_origin(handler: BaseHTTPRequestHandler) -> tuple[str, str]:
    fwd_host = (handler.headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
    host = fwd_host or (handler.headers.get("Host") or "localhost:8080").strip()
    fwd_proto = (handler.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    if not fwd_proto:
        cf_visitor = (handler.headers.get("CF-Visitor") or "").lower()
        if "https" in cf_visitor:
            fwd_proto = "https"
    host_only = host.split(":")[0].strip().lower()
    if fwd_proto:
        scheme = fwd_proto
    elif host_only.endswith((".ts.net", ".ngrok-free.dev", ".ngrok.io", ".trycloudflare.com")) or "ngrok" in host_only:
        scheme = "https"
    else:
        scheme = "http"
    return scheme, host


def _is_local_request(handler: BaseHTTPRequestHandler) -> bool:
    if any(
        handler.headers.get(h)
        for h in ("X-Forwarded-Host", "X-Forwarded-For", "CF-Connecting-IP", "CF-Ray", "Tailscale-User-Login")
    ):
        return False
    host = (handler.headers.get("Host") or "").split(":")[0].strip().lower()
    return host in {"localhost", "127.0.0.1", "::1"}


def _is_verified_tailscale_serve_request(handler: BaseHTTPRequestHandler, cfg: dict) -> bool:
    client_ip = (handler.client_address[0] if handler.client_address else "").strip()
    if client_ip not in {"127.0.0.1", "::1"}:
        return False
    _, host = _get_request_origin(handler)
    host_only = host.split(":")[0].strip().lower()
    if not host_only.endswith(".ts.net"):
        return False
    ts_user = (handler.headers.get("Tailscale-User-Login") or "").strip().lower()
    if not ts_user:
        return False
    allowed = cfg.get("allowed_emails") or set()
    if allowed:
        return ts_user in allowed
    return True


def _get_cookie(handler: BaseHTTPRequestHandler, name: str) -> str:
    raw = handler.headers.get("Cookie") or ""
    if not raw:
        return ""
    c = SimpleCookie()
    try:
        c.load(raw)
        return c[name].value if name in c else ""
    except Exception:
        return ""


def start_gmail_auto_poller() -> None:
    """
    Background daemon thread that checks Gmail every N minutes (default: 10 minutes),
    classifies new emails, updates job timelines & statuses, generates interview prep kits,
    and sends Slack Webhook notifications.
    """

    def _poller_loop() -> None:
        # Wait 15s after boot so restarts don't immediately burn Apps Script quota
        time.sleep(15)
        while True:
            try:
                cfg = get_slack_config()
                interval_mins = max(20, int(cfg.get("gmail_poll_interval_minutes", 20)))
                res = sync_gmail_inbox(days=2, auto_discover=True, max_threads=20)
                print(
                    f"[{now_iso()}] [Auto-Poller] Checked Gmail: {res.get('matched_emails', 0)} matched, "
                    f"{res.get('new_emails', 0)} new, next check in {interval_mins}m",
                    flush=True,
                )
            except Exception as exc:
                msg = str(exc)
                print(f"[{now_iso()}] [Auto-Poller Warning] {msg}", flush=True)
                interval_mins = 120 if "too many times" in msg.lower() else 20
            try:
                from company_identity import backfill_missing_domains

                n_dom = backfill_missing_domains(limit=3)
                if n_dom:
                    print(f"[{now_iso()}] [CompanyIdentity] Resolved logo domain for {n_dom} application(s)", flush=True)
            except Exception as exc:
                print(f"[{now_iso()}] [CompanyIdentity Warning] {str(exc)[:140]}", flush=True)
            time.sleep(interval_mins * 60)

    t = threading.Thread(target=_poller_loop, name="GmailAutoPoller", daemon=True)
    t.start()


def start_github_auto_backup() -> None:
    """
    Background daemon thread that commits and pushes new/updated applications,
    timelines, and reports to GitHub every 8 hours.
    """

    def _backup_loop() -> None:
        time.sleep(90)
        while True:
            try:
                res = run_github_backup(commit_prefix="Scheduled 8h Auto-Backup")
                print(
                    f"[{now_iso()}] [GitHub 8h Auto-Backup] {res.get('status')} (next in 8h)",
                    flush=True,
                )
            except Exception as exc:
                print(f"[{now_iso()}] [GitHub Auto-Backup Warning] {exc}", flush=True)
            time.sleep(8 * 3600)

    t = threading.Thread(target=_backup_loop, name="GitHubAutoBackup", daemon=True)
    t.start()


def start_morning_scout_scheduler() -> None:
    """
    Background daemon thread that checks every 10 minutes whether the daily
    Morning Passion Job Scout digest is due (default: 07:30 local time).
    """

    def _scout_loop() -> None:
        time.sleep(45)
        while True:
            try:
                prof = load_passion_profile()
                daily_digest = prof.get("daily_digest") or {}
                if daily_digest.get("enabled", True):
                    now_local = datetime.datetime.now().astimezone()
                    raw_time = str(daily_digest.get("time_local") or "07:30").strip()
                    if ":" in raw_time:
                        hh, mm = raw_time.split(":", 1)
                        time_local = f"{hh.strip().zfill(2)}:{mm.strip().zfill(2)}"
                    else:
                        time_local = "07:30"
                    sync_state = load_sync_state()
                    today_str = now_local.date().isoformat()
                    if (
                        now_local.strftime("%H:%M") >= time_local
                        and sync_state.get("last_morning_scout_date") != today_str
                    ):
                        res = run_morning_scout_digest(force=False)
                        if res.get("skipped"):
                            print(
                                f"[{now_iso()}] [Morning Scout] Skipped: {res.get('reason', 'already processed')}",
                                flush=True,
                            )
                        else:
                            matches_n = res.get("match_count")
                            if matches_n is None and isinstance(res.get("matches"), list):
                                matches_n = len(res["matches"])
                            slack_res = res.get("slack_result") or res.get("slack") or {}
                            print(
                                f"[{now_iso()}] [Morning Scout] Digest sent: {matches_n or 0} matches "
                                f"(slack ok={slack_res.get('ok')})",
                                flush=True,
                            )
            except Exception as exc:
                print(f"[{now_iso()}] [Morning Scout Warning] {exc}", flush=True)
            time.sleep(600)

    t = threading.Thread(target=_scout_loop, name="MorningScoutScheduler", daemon=True)
    t.start()


def start_log_audit_scheduler() -> None:
    """
    Background daemon thread that checks every 10 minutes whether a twice-daily
    log audit slot (default 08:00 & 18:00 local time) is due, generates Bug Markdown
    files in `bugs/`, runs Antigravity triage on new Open errors, and alerts Slack.
    """

    def _audit_loop() -> None:
        time.sleep(60)
        while True:
            try:
                prof = load_profile()
                notif = prof.get("notifications") or {}
                if notif.get("bug_audit_enabled", True):
                    raw_slots = notif.get("bug_audit_times") or ["08:00", "18:00"]
                    slots = sorted(
                        {
                            f"{s.split(':', 1)[0].strip().zfill(2)}:{s.split(':', 1)[1].strip().zfill(2)}"
                            for s in raw_slots
                            if ":" in str(s)
                        },
                        reverse=True,
                    ) or ["18:00", "08:00"]
                    now_local = datetime.datetime.now().astimezone()
                    hhmm = now_local.strftime("%H:%M")
                    today_str = now_local.date().isoformat()
                    due_slot = next((sl for sl in slots if hhmm >= sl), "")
                    if due_slot:
                        slot_key = f"{today_str}:{due_slot}"
                        audit_state = _load_audit_state()
                        completed = set(audit_state.get("completed_slots") or [])
                        if slot_key not in completed:
                            res = scan_server_logs(
                                force_full=False,
                                run_ai_triage=True,
                                send_slack=True,
                                slot_key=slot_key,
                            )
                            summ = res.get("summary") or {}
                            slack_res = res.get("slack_result") or {}
                            print(
                                f"[{now_iso()}] [Log Auditor] Slot {slot_key} complete: "
                                f"new={len(res.get('new_bugs') or [])}, open={summ.get('open_count', 0)} "
                                f"(slack ok={slack_res.get('ok')})",
                                flush=True,
                            )
            except Exception as exc:
                print(f"[{now_iso()}] [Log Auditor Warning] {exc}", flush=True)
            time.sleep(600)

    t = threading.Thread(target=_audit_loop, name="TwiceDailyLogAuditor", daemon=True)
    t.start()


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        pass

    def _allowed_cors_origin(self) -> Optional[str]:
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return None
        if _is_loopback_origin(origin):
            return origin
        try:
            parsed = urllib.parse.urlparse(origin)
            req_host = (self.headers.get("Host") or "").strip().lower()
            if req_host and parsed.scheme in ("http", "https") and parsed.netloc.lower() == req_host:
                return origin
        except Exception:
            pass
        return None

    def _is_trusted_request_origin(self) -> bool:
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        return self._allowed_cors_origin() is not None

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = 200,
        extra_headers: list[tuple[str, str]] | None = None,
        cache_control: str = "no-store, no-cache, must-revalidate, max-age=0",
        enable_etag: bool = False,
    ) -> None:
        headers: list[tuple[str, str]] = list(_SECURITY_HEADERS) + list(extra_headers or [])
        cors_origin = self._allowed_cors_origin()
        etag = ""
        if enable_etag and status == 200:
            etag = f'"{hashlib.sha256(body).hexdigest()[:24]}"'
            inm = (self.headers.get("If-None-Match") or "").strip()
            inm_tags = [t.strip() for t in inm.split(",") if t.strip()]
            if any(t == etag or t == f"W/{etag}" for t in inm_tags):
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Vary", "Accept-Encoding, Origin")
                for hk, hv in _SECURITY_HEADERS:
                    self.send_header(hk, hv)
                if cors_origin:
                    self.send_header("Access-Control-Allow-Origin", cors_origin)
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type, If-None-Match")
                    self.send_header("Access-Control-Expose-Headers", "ETag")
                self.send_header("Content-Length", "0")
                try:
                    self.end_headers()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            cache_control = "no-cache"

        accept_enc = (self.headers.get("Accept-Encoding") or "").lower()
        if len(body) > 1024 and "gzip" in accept_enc:
            body = gzip.compress(body, compresslevel=6)
            headers.append(("Content-Encoding", "gzip"))
            headers.append(("Vary", "Accept-Encoding"))

        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", cache_control)
            if cors_origin:
                self.send_header("Access-Control-Allow-Origin", cors_origin)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, If-None-Match")
                self.send_header("Access-Control-Expose-Headers", "ETag")
                self.send_header("Vary", "Origin")
            if etag:
                self.send_header("ETag", etag)
            for k, v in headers:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, payload: dict, status: int = 200, enable_etag: bool = False) -> None:
        body = json.dumps(payload).encode("utf-8")
        self._send_bytes(
            body,
            content_type="application/json; charset=utf-8",
            status=status,
            cache_control="no-store, no-cache, must-revalidate, max-age=0",
            enable_etag=enable_etag,
        )

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        for hk, hv in _SECURITY_HEADERS:
            self.send_header(hk, hv)
        cors_origin = self._allowed_cors_origin()
        if cors_origin:
            self.send_header("Access-Control-Allow-Origin", cors_origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, If-None-Match")
            self.send_header("Vary", "Origin")
        self.end_headers()

    def _read_json_body(self) -> dict:
        raw_len = (self.headers.get("Content-Length") or "0").strip()
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header") from exc
        if length <= 0:
            return {}
        if length > MAX_JSON_BODY_BYTES:
            raise PayloadTooLargeError(f"Request body exceeds {MAX_JSON_BODY_BYTES // (1024 * 1024)} MB limit")
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw)

    def _send_html(
        self,
        html: str,
        status: int = 200,
        extra_headers: list[tuple[str, str]] | None = None,
        enable_etag: bool = False,
    ) -> None:
        raw = html.encode("utf-8")
        self._send_bytes(
            raw,
            content_type="text/html; charset=utf-8",
            status=status,
            extra_headers=extra_headers,
            cache_control="no-store",
            enable_etag=enable_etag,
        )

    def _redirect(self, location: str, extra_headers: list[tuple[str, str]] | None = None) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()

    def _require_auth(self, is_api: bool = False) -> bool:
        if _is_local_request(self):
            return True
        cfg = _get_google_oauth_config()
        if _is_verified_tailscale_serve_request(self, cfg):
            return True
        token = _get_cookie(self, SESSION_COOKIE_NAME)
        claims = _verify_token(token)
        if claims and cfg["configured"]:
            email = str(claims.get("email") or "").strip().lower()
            if email and email in cfg["allowed_emails"]:
                return True
        if is_api:
            self._send_json({"ok": False, "error": "Authentication required"}, status=401)
            return False
        self._redirect("/auth/login")
        return False

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/auth/login":
            cfg = _get_google_oauth_config()
            scheme, host = _get_request_origin(self)
            redirect_uri = f"{scheme}://{host}/auth/callback"
            if not cfg["configured"]:
                self._send_html(
                    f"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
                    <title>Google Sign-In Setup Required</title>
                    <style>body{{margin:0;background:#111315;color:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,Inter,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;padding:20px}}
                    .card{{max-width:520px;background:#181a1d;border:1px solid rgba(255,255,255,0.1);border-radius:14px;padding:26px;line-height:1.6}}
                    code{{background:#202327;padding:2px 6px;border-radius:5px;color:#5eead4;word-break:break-all}}</style></head>
                    <body><div class="card">
                    <h2 style="margin:0 0 8px">Google OAuth Not Configured Yet</h2>
                    <p style="color:#a1a1aa;font-size:13.5px">External access via <code>{host}</code> is blocked until Google OAuth is configured in <code>master/profile.json</code> (under <code>google_oauth</code>) or environment variables (<code>GOOGLE_OAUTH_CLIENT_ID</code>, <code>GOOGLE_OAUTH_CLIENT_SECRET</code>, <code>ALLOWED_EMAILS</code>).</p>
                    <p style="font-size:13px">Authorized Redirect URI to add in Google Cloud Console:<br><code>{redirect_uri}</code></p>
                    </div></body></html>""",
                    status=403,
                )
                return
            state = secrets.token_urlsafe(24)
            state_cookie = _sign_token({"state": state}, ttl_seconds=600)
            secure_attr = "; Secure" if scheme == "https" else ""
            params = urllib.parse.urlencode(
                {
                    "client_id": cfg["client_id"],
                    "redirect_uri": redirect_uri,
                    "response_type": "code",
                    "scope": "openid email profile",
                    "state": state,
                    "prompt": "select_account",
                }
            )
            self._redirect(
                f"https://accounts.google.com/o/oauth2/v2/auth?{params}",
                extra_headers=[("Set-Cookie", f"{STATE_COOKIE_NAME}={state_cookie}; Path=/; HttpOnly; SameSite=Lax{secure_attr}")],
            )
            return

        if path == "/auth/callback":
            cfg = _get_google_oauth_config()
            qs = urllib.parse.parse_qs(parsed.query)
            code = (qs.get("code") or [""])[0]
            state = (qs.get("state") or [""])[0]
            state_claims = _verify_token(_get_cookie(self, STATE_COOKIE_NAME))
            if not cfg["configured"] or not code or not state_claims or state_claims.get("state") != state:
                self._send_html("<h2>Invalid or expired OAuth state. <a href='/auth/login'>Try again</a>.</h2>", status=400)
                return
            scheme, host = _get_request_origin(self)
            redirect_uri = f"{scheme}://{host}/auth/callback"
            token_req = urllib.request.Request(
                "https://oauth2.googleapis.com/token",
                data=urllib.parse.urlencode(
                    {
                        "code": code,
                        "client_id": cfg["client_id"],
                        "client_secret": cfg["client_secret"],
                        "redirect_uri": redirect_uri,
                        "grant_type": "authorization_code",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(token_req, timeout=12) as resp:
                    tok_data = json.loads(resp.read().decode("utf-8"))
                access_token = tok_data.get("access_token") or ""
                info_req = urllib.request.Request(
                    "https://www.googleapis.com/oauth2/v3/userinfo",
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                with urllib.request.urlopen(info_req, timeout=12) as resp:
                    uinfo = json.loads(resp.read().decode("utf-8"))
            except Exception as exc:
                self._send_html(f"<h2>Google OAuth error: {exc}</h2>", status=502)
                return

            email = str(uinfo.get("email") or "").strip().lower()
            if not uinfo.get("email_verified") or email not in cfg["allowed_emails"]:
                self._send_html(f"<h2>Access denied for {email or 'unknown account'}.</h2>", status=403)
                return
            session_tok = _sign_token({"email": email}, ttl_seconds=86400 * 7)
            secure_attr = "; Secure" if scheme == "https" else ""
            self._redirect(
                "/",
                extra_headers=[
                    ("Set-Cookie", f"{SESSION_COOKIE_NAME}={session_tok}; Path=/; Max-Age=604800; HttpOnly; SameSite=Lax{secure_attr}"),
                    ("Set-Cookie", f"{STATE_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{secure_attr}"),
                ],
            )
            return

        if path == "/auth/logout":
            scheme, _ = _get_request_origin(self)
            secure_attr = "; Secure" if scheme == "https" else ""
            self._redirect(
                "/auth/login",
                extra_headers=[("Set-Cookie", f"{SESSION_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{secure_attr}")],
            )
            return

        if not self._require_auth(is_api=path.startswith("/api/")):
            return

        if path == "/" or path == "/index.html":
            html_bytes = (DASHBOARD_DIR / "index.html").read_bytes()
            self._send_bytes(
                html_bytes,
                content_type="text/html; charset=utf-8",
                status=200,
                cache_control="no-cache",
                enable_etag=True,
            )
            return

        if path == "/api/state":
            qs = urllib.parse.parse_qs(parsed.query)
            lite = qs.get("lite", ["0"])[0] == "1"
            tracker = load_tracker()
            profile = load_profile()
            sync_state = load_sync_state()
            slack_cfg = get_slack_config()
            log_path = ROOT_DIR / "tracker" / "server.log"
            server_log = ""
            if log_path.exists():
                try:
                    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                    server_log = "\n".join(lines[-40:])
                except Exception:
                    server_log = ""
            setup_status = _compute_setup_status(profile, include_files=False)
            bug_all = list_bugs_summary()
            bug_compact = {
                "open_count": bug_all.get("open_count", 0),
                "p1_count": bug_all.get("p1_count", 0),
                "p2_count": bug_all.get("p2_count", 0),
                "p3_count": bug_all.get("p3_count", 0),
                "total_count": bug_all.get("total_count", 0),
                "last_run_at": bug_all.get("last_run_at", ""),
            }
            sb_md = story_bank.load_story_bank_markdown()
            sb_list = story_bank.parse_story_bank(sb_md)
            payload = {
                "ok": True,
                "lite": lite,
                "tracker": tracker,
                "followup_queue": get_followup_queue(tracker.get("applications", [])),
                "profile": profile,
                "sync_state": sync_state,
                "slack_config": slack_cfg,
                "tracks": get_track_labels(),
                "setup_summary": setup_status,
                "server_log": server_log,
                "bug_summary": bug_compact,
                "story_bank_count": len(sb_list),
            }
            if not lite:
                master_md = MASTER_MD_PATH.read_text(encoding="utf-8") if MASTER_MD_PATH.exists() else ""
                linkedin_path = ROOT_DIR / "master" / "linkedin-profile.md"
                linkedin_md = linkedin_path.read_text(encoding="utf-8") if linkedin_path.exists() else ""
                payload["master_resume"] = master_md
                payload["linkedin_profile"] = linkedin_md
                payload["story_bank_md"] = sb_md
                payload["story_bank_stories"] = sb_list
                payload["discovered_jobs"] = load_cached_discovered_jobs()
                payload["scout_feedback"] = load_scout_feedback()
            self._send_json(payload, enable_etag=True)
            return

        if path == "/api/bugs":
            self._send_json(list_bugs_summary())
            return

        if path.startswith("/api/bugs/attachment/"):
            rel_parts = path.split("/api/bugs/attachment/", 1)[1].strip("/").split("/")
            if len(rel_parts) != 2 or any(".." in p or not p for p in rel_parts):
                self._send_json({"ok": False, "error": "Invalid attachment path"}, status=400)
                return
            att_root = (ROOT_DIR / "bugs" / "attachments").resolve()
            target_file = (att_root / rel_parts[0] / rel_parts[1]).resolve()
            try:
                target_file.relative_to(att_root)
            except ValueError:
                self._send_json({"ok": False, "error": "Forbidden"}, status=403)
                return
            if not target_file.is_file():
                self._send_json({"ok": False, "error": "Attachment not found"}, status=404)
                return
            ctype, _ = mimetypes.guess_type(str(target_file))
            data_bytes = target_file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data_bytes)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data_bytes)
            return

        if path == "/api/story-bank":
            sb_md = story_bank.load_story_bank_markdown()
            self._send_json(
                {
                    "ok": True,
                    "markdown": sb_md,
                    "stories": story_bank.parse_story_bank(sb_md),
                }
            )
            return

        if path == "/api/setup/status":
            profile = load_profile()
            slack_cfg = get_slack_config()
            status_data = _compute_setup_status(profile, include_files=True)
            self._send_json(
                {
                    "ok": True,
                    "setup": status_data,
                    "profile": profile,
                    "slack_config": slack_cfg,
                    "tracks_map": get_track_labels(),
                }
            )
            return

        if path == "/api/qa/status":
            self._send_json(
                {
                    "ok": True,
                    "report": load_last_gate_report(),
                    "hooks_available": (ROOT_DIR / ".githooks" / "pre-commit").exists(),
                    "ci_available": (ROOT_DIR / ".github" / "workflows" / "ci.yml").exists(),
                    "e2e_available": (ROOT_DIR / "tests" / "e2e" / "dashboard.spec.js").exists(),
                }
            )
            return

        if path == "/api/scout/profile":
            tracker = load_tracker()
            benchmark_candidates = [
                {
                    "slug": a["slug"],
                    "company": a.get("company"),
                    "role": a.get("role"),
                    "status": a.get("status"),
                }
                for a in tracker.get("applications", [])
                if a.get("slug")
            ]
            self._send_json(
                {
                    "ok": True,
                    "passion_profile": load_passion_profile(),
                    "feedback": load_scout_feedback(),
                    "benchmark_candidates": benchmark_candidates,
                }
            )
            return

        if path.startswith("/api/report/unemployment"):
            qs = urllib.parse.parse_qs(parsed.query)
            days_val = qs.get("days", [None])[0]
            days_int = int(days_val) if days_val and str(days_val).isdigit() else None
            start_date = qs.get("start_date", [None])[0] or None
            end_date = qs.get("end_date", [None])[0] or None
            inc_corr = qs.get("include_correspondence", ["1"])[0] != "0"

            try:
                rep = generate_unemployment_report(
                    days=days_int,
                    start_date=start_date,
                    end_date=end_date,
                    include_correspondence=inc_corr,
                )
                if path == "/api/report/unemployment/print":
                    html_bytes = rep["printable_html"].encode("utf-8")
                    self._send_bytes(
                        html_bytes,
                        content_type="text/html; charset=utf-8",
                        status=200,
                        cache_control="no-store, no-cache, must-revalidate, max-age=0",
                    )
                    return
                if path == "/api/report/unemployment/csv":
                    csv_bytes = rep["csv"].encode("utf-8")
                    ws_cfg = rep.get("work_search_config") or get_work_search_config()
                    agency_slug = re.sub(r"[^A-Za-z0-9]+", "_", str(ws_cfg.get("agency_short") or "UI_Work_Search")).strip("_")
                    fname = f"{agency_slug}_Work_Search_Log_{rep['date_range']['start_date']}_to_{rep['date_range']['end_date']}.csv"
                    self._send_bytes(
                        csv_bytes,
                        content_type="text/csv; charset=utf-8",
                        status=200,
                        extra_headers=[
                            (
                                "Content-Disposition",
                                f'attachment; filename="{fname}"',
                            )
                        ],
                        cache_control="no-store, no-cache, must-revalidate, max-age=0",
                    )
                    return

                self._send_json(rep)
                return
            except Exception as exc:
                self._send_json({"ok": False, "error": f"Failed to generate unemployment report: {exc}"}, status=500)
                return

        if path.startswith("/api/tasks/"):
            task_id = path.split("/api/tasks/", 1)[1].strip("/")
            if not _TASK_ID_RE.match(task_id):
                self._send_json({"ok": False, "error": "Invalid task ID"}, status=400)
                return
            snap = _get_async_task_snapshot(task_id)
            if not snap:
                self._send_json({"ok": False, "error": "Task not found"}, status=404)
                return
            self._send_json({"ok": True, **snap})
            return

        if path.startswith("/api/app/"):
            slug = path.split("/api/app/", 1)[1].strip("/")
            app_dir = APPS_DIR / slug
            if not app_dir.exists():
                self._send_json({"ok": False, "error": "Application not found"}, status=404)
                return

            def read_opt(name: str) -> str:
                p = app_dir / name
                return p.read_text(encoding="utf-8") if p.exists() else ""

            meta = load_application_record(slug)
            if not (app_dir / "interview-prep.md").exists():
                generate_interview_prep_sheet(
                    slug=slug,
                    company=meta.get("company", slug),
                    role=meta.get("role", "Role"),
                )

            autofill = generate_autofill_snippet(slug)
            timeline = load_timeline(slug)
            default_email = get_default_update_email(slug)
            default_email["gmail_compose_url"] = build_gmail_web_compose_url(
                default_email.get("to", ""),
                default_email.get("subject", ""),
                default_email.get("body", ""),
            )
            outreach_kit = build_hiring_manager_outreach_kit(slug, app_rec=meta, timeline_events=timeline)
            self._send_json(
                {
                    "ok": True,
                    "slug": slug,
                    "meta": meta,
                    "timeline": timeline,
                    "job_description": read_opt("job-description.md"),
                    "company_research": read_opt("company-research.md"),
                    "correspondence": read_opt("correspondence.md"),
                    "interview_prep": read_opt("interview-prep.md"),
                    "interview_notes": read_opt("interview-notes.md"),
                    "resume": read_opt("resume.md"),
                    "cover_letter": read_opt("cover-letter.md"),
                    "analysis": read_opt("analysis.md"),
                    "qa_responses": read_opt("qa-responses.md"),
                    "default_update_email": default_email,
                    "outreach_kit": outreach_kit,
                    "autofill": autofill,
                }
            )
            return

        if path.startswith("/files/"):
            rel = urllib.parse.unquote(path.split("/files/", 1)[1])
            target = resolve_safe_export_file(ROOT_DIR, rel)
            if target is None:
                self.send_error(404, "File not found")
                return
            mime, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self._send_bytes(
                data,
                content_type=mime or "application/octet-stream",
                status=200,
                cache_control="private, max-age=300",
            )
            return

        self.send_error(404, "Not found")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if not self._is_trusted_request_origin():
            self._send_json({"ok": False, "error": "Cross-origin POST blocked"}, status=403)
            return
        if not self._require_auth(is_api=True):
            return
        try:
            body = self._read_json_body()

            if path == "/api/gmail/sync":
                days = int(body.get("days", 30))
                auto_discover = bool(body.get("auto_discover", True))
                res = sync_gmail_inbox(days=days, auto_discover=auto_discover)
                self._send_json(res)
                return

            if path == "/api/jobs/discover":
                query = (body.get("query") or "").strip()
                track_filter = (body.get("track_filter") or body.get("track") or "").strip()
                domain_id = (body.get("domain_id") or body.get("domain_filter") or "").strip()
                include_open = True if body.get("include_open_boards") is None else bool(body.get("include_open_boards"))
                include_browser = True if body.get("include_browser_scout") is None else bool(body.get("include_browser_scout"))
                enrich_ai = True if body.get("enrich_ai") is None else bool(body.get("enrich_ai"))
                res = run_passion_scout(
                    custom_query=query,
                    track_filter=track_filter,
                    domain_filter=domain_id,
                    include_open_boards=include_open,
                    include_browser_scout=include_browser,
                    enrich_ai=enrich_ai,
                )
                self._send_json(res)
                return

            if path == "/api/scout/profile":
                profile_payload = body["passion_profile"] if "passion_profile" in body else body
                if not isinstance(profile_payload, dict) or not profile_payload:
                    self._send_json({"ok": False, "error": "passion_profile must be a non-empty JSON object"}, status=400)
                    return
                saved = save_passion_profile(profile_payload)
                print(
                    f"[{now_iso()}] [Scout Profile Audit] Saved passion profile "
                    f"(domains={len(saved.get('domains') or [])}, watchlist={len(saved.get('watchlist') or [])})",
                    flush=True,
                )
                self._send_json({"ok": True, "passion_profile": saved})
                return

            if path == "/api/scout/digest":
                force = True if body.get("force") is None else bool(body.get("force"))
                test = bool(body.get("test", False))
                res = run_morning_scout_digest(force=force, test=test)
                self._send_json(res)
                return

            if path == "/api/scout/sync-sheet":
                from passion_scout import sync_discover_jobs_to_sheet
                backfill = bool(body.get("backfill", False))
                res = sync_discover_jobs_to_sheet(backfill=backfill)
                self._send_json(res)
                return

            if path == "/api/scout/feedback":
                res = record_job_feedback(
                    job_id=str(body.get("job_id") or ""),
                    company=str(body.get("company") or ""),
                    role=str(body.get("role") or ""),
                    domain_id=str(body.get("domain_id") or ""),
                    action=str(body.get("action") or ""),
                    reason=str(body.get("reason") or ""),
                    note=str(body.get("note") or "").strip()[:600],
                    scope=str(body.get("scope") or "auto").strip(),
                    hard_hide=bool(body.get("hard_hide", False)),
                )
                self._send_json(res)
                return

            if path == "/api/scout/feedback/rule-delete":
                res = delete_feedback_rule(rule_id=str(body.get("rule_id") or ""))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/scout/expand-watchlist":
                interest = (body.get("interest") or "").strip()[:1000]
                if not interest:
                    self._send_json({"ok": False, "error": "interest is required"}, status=400)
                    return
                domain_id = (body.get("domain_id") or "").strip()
                raw_roles = body.get("target_roles")
                if isinstance(raw_roles, str):
                    target_roles = [r.strip() for r in raw_roles.split(",") if r.strip()]
                elif isinstance(raw_roles, list):
                    target_roles = [str(r).strip() for r in raw_roles if str(r or "").strip()]
                else:
                    target_roles = None
                res = agent_expand_watchlist(interest, domain_id=domain_id, target_roles=target_roles or None)
                self._send_json(res)
                return

            if path == "/api/scout/watchlist/add":
                if isinstance(body.get("boards"), list):
                    boards_in = body.get("boards") or []
                elif body.get("ats") or body.get("token") or body.get("company"):
                    boards_in = [
                        {
                            "company": body.get("company") or "",
                            "ats": body.get("ats") or "",
                            "token": body.get("token") or "",
                            "domain_id": body.get("domain_id") or "general-tech",
                            "enabled": True if body.get("enabled") is None else bool(body.get("enabled")),
                        }
                    ]
                else:
                    self._send_json({"ok": False, "error": "boards or board details are required"}, status=400)
                    return
                if not boards_in:
                    self._send_json({"ok": False, "error": "boards list is empty"}, status=400)
                    return
                res = add_watchlist_boards(boards_in)
                if (
                    res.get("added_count", 0) == 0
                    and res.get("skipped_duplicate", 0) == 0
                    and res.get("skipped_limit", 0) == 0
                    and res.get("skipped_invalid", 0) > 0
                ):
                    self._send_json(
                        {"ok": False, "error": "No valid ATS board token provided.", **res},
                        status=400,
                    )
                    return
                self._send_json(res)
                return

            if path == "/api/scout/auto-populate-watchlist":
                def _as_list(val):
                    if isinstance(val, str):
                        return [x.strip() for x in val.split(",") if x.strip()]
                    if isinstance(val, list):
                        return [str(x).strip() for x in val if str(x or "").strip()]
                    return None

                domain_ids = _as_list(body.get("domain_ids"))
                target_roles = _as_list(body.get("target_roles"))
                try:
                    max_per_domain = max(1, min(15, int(body.get("max_per_domain") or 8)))
                except (TypeError, ValueError):
                    max_per_domain = 8
                save_to_profile = True if body.get("save_to_profile") is None else bool(body.get("save_to_profile"))
                res = agent_auto_populate_watchlists(
                    domain_ids=domain_ids or None,
                    target_roles=target_roles or None,
                    max_per_domain=max_per_domain,
                    save_to_profile=save_to_profile,
                )
                self._send_json(res)
                return

            if path == "/api/github/backup":
                res = run_github_backup(commit_prefix="Manual Dashboard Backup")
                print(f"[{now_iso()}] [GitHub Manual Backup] {res.get('status')}", flush=True)
                self._send_json(res)
                return

            if path == "/api/slack/save":
                cfg = save_slack_config(
                    webhook_url=body.get("slack_webhook_url"),
                    enabled=body.get("slack_enabled"),
                    categories=body.get("slack_categories"),
                    poll_interval_minutes=body.get("gmail_poll_interval_minutes"),
                )
                test_res = None
                if body.get("send_test"):
                    test_res = send_test_slack_notification(cfg.get("slack_webhook_url"))
                self._send_json({"ok": True, "slack_config": cfg, "test_result": test_res})
                return

            if path == "/api/simulate":
                action = body.get("action", "simulate")
                slug = str(body.get("slug") or "").strip()
                if not slug and action != "clear":
                    apps = (load_tracker() or {}).get("applications", [])
                    slug = str((apps[0] or {}).get("slug") or "").strip() if apps else ""
                if not slug and action != "clear":
                    self._send_json({"ok": False, "error": "No application available to simulate."}, status=400)
                    return
                category = body.get("category", "interview")
                if action == "clear":
                    res = clear_simulated_events(slug or None)
                else:
                    res = simulate_incoming_email(slug=slug, category=category)
                self._send_json(res)
                return

            if path == "/api/master/save":
                md = body.get("master_resume", "")
                MASTER_MD_PATH.write_text(md.strip() + "\n", encoding="utf-8")
                exports = build_single_markdown(
                    MASTER_MD_PATH,
                    ROOT_DIR / "master" / "exports",
                    base_name=f"{get_candidate_file_prefix()}_Master_Resume",
                )
                self._send_json({"ok": True, "exports": exports})
                return

            if path == "/api/report/unemployment/config":
                saved = save_work_search_config(body if isinstance(body, dict) else {})
                self._send_json({"ok": True, "work_search_config": saved})
                return

            if path == "/api/master/pull-drive":
                doc_input = body.get("doc_url_or_id", "").strip()
                pulled_path = pull_master_from_google_doc(doc_input or None)
                self._send_json(
                    {
                        "ok": True,
                        "master_resume": pulled_path.read_text(encoding="utf-8"),
                        "profile": load_profile(),
                    }
                )
                return

            if path == "/api/master/push-drive":
                pushed = push_master_and_tracks_to_drive()
                self._send_json({"ok": True, "pushed": pushed, "profile": load_profile()})
                return

            if path == "/api/profile/save":
                incoming = body.get("profile") if "profile" in body else body
                if not isinstance(incoming, dict):
                    self._send_json({"ok": False, "error": "profile must be a JSON object"}, status=400)
                    return
                if body.get("replace"):
                    merged = incoming
                else:
                    merged = _deep_merge_dicts(load_profile(), incoming)
                save_profile(merged)
                saved_prof = load_profile()
                self._send_json({"ok": True, "profile": saved_prof, "setup_summary": _compute_setup_status(saved_prof)})
                return

            if path == "/api/setup/parse-resume":
                filename = str(body.get("filename") or "resume.txt").strip()
                b64_data = str(body.get("content_base64") or "").strip()
                use_ai = bool(body.get("use_ai", False))
                if not b64_data:
                    self._send_json({"ok": False, "error": "No file data uploaded."}, status=400)
                    return
                if "," in b64_data and b64_data.startswith("data:"):
                    b64_data = b64_data.split(",", 1)[1]
                try:
                    raw_bytes = base64.b64decode(b64_data, validate=False)
                except Exception as exc:
                    self._send_json({"ok": False, "error": f"Invalid file encoding: {exc}"}, status=400)
                    return
                if len(raw_bytes) > 10 * 1024 * 1024:
                    self._send_json({"ok": False, "error": "Uploaded file exceeds 10 MB limit."}, status=400)
                    return
                res = import_resume_file(filename=filename, raw_bytes=raw_bytes, use_ai_polish=use_ai)
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/setup/track/save":
                raw_id = str(body.get("track_id") or "").strip().lower().removesuffix(".md")
                raw_id = re.sub(r"[^a-z0-9-]+", "-", raw_id).strip("-")
                if not _TRACK_ID_RE.fullmatch(raw_id):
                    self._send_json({"ok": False, "error": "Track ID must be 2–61 lowercase letters, numbers, or hyphens."}, status=400)
                    return
                content = str(body.get("content") or "")
                tracks_dir = ROOT_DIR / "master" / "tracks"
                tracks_dir.mkdir(parents=True, exist_ok=True)
                tpath = tracks_dir / f"{raw_id}.md"
                tpath.write_text(content.strip() + "\n", encoding="utf-8")
                exports = {}
                if body.get("rebuild_exports"):
                    suffix_clean = re.sub(r"[^A-Za-z0-9]+", "_", raw_id).strip("_").title()
                    exports = build_single_markdown(
                        tpath,
                        ROOT_DIR / "master" / "exports",
                        base_name=f"{get_candidate_file_prefix()}_{suffix_clean}",
                    )
                self._send_json({"ok": True, "track_id": raw_id, "tracks": get_track_labels(), "exports": exports})
                return

            if path == "/api/setup/track/delete":
                raw_id = str(body.get("track_id") or "").strip().lower().removesuffix(".md")
                if not _TRACK_ID_RE.fullmatch(raw_id):
                    self._send_json({"ok": False, "error": "Invalid track_id."}, status=400)
                    return
                tpath = ROOT_DIR / "master" / "tracks" / f"{raw_id}.md"
                if tpath.exists():
                    tpath.unlink()
                self._send_json({"ok": True, "deleted": raw_id, "tracks": get_track_labels()})
                return

            if path == "/api/setup/cover-template/save":
                content = str(body.get("content") or "")
                cpath = ROOT_DIR / "master" / "cover-letter-template.md"
                cpath.write_text(content.strip() + "\n", encoding="utf-8")
                self._send_json({"ok": True})
                return

            if path == "/api/setup/ai-config":
                enabled = True if body.get("enabled") is None else bool(body.get("enabled"))
                pref = str(body.get("preferred_cli") or "auto").strip().lower()
                if pref not in ("auto", "agy", "claude", "gemini", "none"):
                    self._send_json({"ok": False, "error": "preferred_cli must be auto, agy, claude, gemini, or none"}, status=400)
                    return
                prof = load_profile()
                prof["ai_settings"] = {"enabled": enabled, "preferred_cli": pref}
                save_profile(prof)
                self._send_json({"ok": True, "ai_settings": prof["ai_settings"]})
                return

            if path == "/api/setup/ai-test":
                res = check_local_ai_cli_health(timeout_sec=35)
                self._send_json(res, status=200)
                return

            if path == "/api/qa/run-gates":
                report = run_all_gates(include_e2e=False, save_report=True)
                self._send_json({"ok": bool(report.get("ok")), "report": report})
                return

            if path == "/api/bugs/scan":
                res = scan_server_logs(
                    force_full=bool(body.get("force_full", False)),
                    since_hours=float(body["since_hours"]) if body.get("since_hours") is not None else None,
                    run_ai_triage=True if body.get("run_ai_triage") is None else bool(body.get("run_ai_triage")),
                    send_slack=True if body.get("send_slack") is None else bool(body.get("send_slack")),
                    force_slack=bool(body.get("force_slack", False)),
                )
                self._send_json({"ok": True, "audit": res, "summary": res.get("summary") or list_bugs_summary()})
                return

            if path == "/api/bugs/status":
                res = update_bug_status(
                    bug_id=str(body.get("bug_id") or ""),
                    new_status=str(body.get("status") or ""),
                    resolution_note=str(body.get("note") or ""),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/bugs/create":
                res = create_manual_bug(
                    title=str(body.get("title") or ""),
                    description=str(body.get("description") or ""),
                    item_type=str(body.get("item_type") or "bug"),
                    severity=str(body.get("severity") or "P2"),
                    component=str(body.get("component") or "dashboard/index.html"),
                    attachments=body.get("attachments") if isinstance(body.get("attachments"), list) else None,
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/outreach/resolve-batch":
                try:
                    raw_limit = int(body.get("limit") or 20)
                except (TypeError, ValueError):
                    raw_limit = 20
                res = resolve_followup_companies_batch(
                    limit=max(1, min(30, raw_limit)),
                    force=bool(body.get("force", False)),
                )
                self._send_json(res, status=200)
                return

            if path == "/api/story-bank/save":
                raw_content = body.get("content") if "content" in body else body.get("story_bank_md", "")
                res = story_bank.save_story_bank_markdown(str(raw_content or ""))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/story-bank/add":
                raw_tags = body.get("tags")
                if isinstance(raw_tags, str):
                    tags_list = [t.strip() for t in raw_tags.split(",") if t.strip()]
                elif isinstance(raw_tags, list):
                    tags_list = [str(t).strip() for t in raw_tags if str(t).strip()]
                else:
                    tags_list = []
                res = story_bank.append_story_to_bank(
                    title=str(body.get("title") or ""),
                    story_text=str(body.get("story") or ""),
                    tags=tags_list,
                    employers=str(body.get("employers") or ""),
                    best_for=str(body.get("best_for") or ""),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path == "/api/jobs/fetch-url":
                url = (body.get("url") or "").strip()
                res = fetch_job_posting_from_url(url)
                self._send_json(res)
                return

            if path == "/api/app/create":
                company = (body.get("company") or "").strip()
                role = (body.get("role") or "").strip()
                if not company or not role:
                    self._send_json({"ok": False, "error": "Company and Job Title are required."}, status=400)
                    return
                app_kwargs = {
                    "company": company,
                    "role": role,
                    "job_url": (body.get("job_url") or body.get("url") or "").strip(),
                    "location": (body.get("location") or "Remote").strip() or "Remote",
                    "salary_range": (body.get("salary_range") or "").strip(),
                    "jd_text": body.get("jd_text", ""),
                    "status": (body.get("status") or "Tailoring").strip() or "Tailoring",
                    "applied_date": (body.get("applied_date") or "").strip(),
                    "resume_track": (body.get("resume_track") or body.get("track") or "").strip(),
                    "auto_tailor": bool(body.get("auto_tailor", True)),
                }
                if bool(body.get("async", False)):
                    task_id, progress_cb = _create_async_task(
                        kind="app_create",
                        title="Creating Application Workspace",
                        subtitle=f"{company} — {role}",
                        step_defs=_CREATE_PIPELINE_STEPS,
                    )

                    def _run_create_task() -> None:
                        try:
                            rec = create_or_update_application(**app_kwargs, progress_cb=progress_cb)
                            if not rec:
                                _finish_async_task(task_id, False, error="Failed to create application record.")
                                return
                            _finish_async_task(
                                task_id,
                                True,
                                result={
                                    "ok": True,
                                    "application": rec,
                                    "slug": rec.get("slug", ""),
                                    "fit_score": rec.get("fit_score", 0),
                                },
                            )
                        except Exception as exc:
                            print(f"[{now_iso()}] [Async Create Warning] {exc}", flush=True)
                            _finish_async_task(task_id, False, error=str(exc))

                    threading.Thread(
                        target=_run_create_task,
                        name=f"AppCreateTask-{task_id[:8]}",
                        daemon=True,
                    ).start()
                    self._send_json({"ok": True, "async": True, "task_id": task_id}, status=202)
                    return

                rec = create_or_update_application(**app_kwargs)
                self._send_json({"ok": True, "application": rec, "slug": rec.get("slug", ""), "fit_score": rec.get("fit_score", 0)})
                return

            if path.startswith("/api/app/") and path.endswith("/tailor"):
                slug = path.split("/api/app/", 1)[1].rsplit("/tailor", 1)[0].strip("/")
                fetch_url = bool(body.get("fetch_url", True))
                force_track = (body.get("track_id") or "").strip()
                if bool(body.get("async", False)):
                    if not (APPS_DIR / slug).exists():
                        self._send_json({"ok": False, "error": f"Application folder not found: {slug}"}, status=404)
                        return
                    meta = load_application_record(slug) or {}
                    subtitle = f"{meta.get('company', slug)} — {meta.get('role', '')}".strip(" —")
                    task_id, progress_cb = _create_async_task(
                        kind="app_tailor",
                        title="Tailoring Resume & Cover Letter",
                        subtitle=subtitle,
                        step_defs=_TAILOR_PIPELINE_STEPS,
                    )

                    def _run_tailor_task() -> None:
                        try:
                            res = tailor_application_materials(
                                slug,
                                fetch_url=fetch_url,
                                use_ai=True,
                                force_track=force_track,
                                progress_cb=progress_cb,
                            )
                            if res.get("ok"):
                                _finish_async_task(task_id, True, result=res)
                            else:
                                _finish_async_task(task_id, False, error=res.get("error", "Tailoring failed."))
                        except Exception as exc:
                            print(f"[{now_iso()}] [Async Tailor Warning] {exc}", flush=True)
                            _finish_async_task(task_id, False, error=str(exc))

                    threading.Thread(
                        target=_run_tailor_task,
                        name=f"AppTailorTask-{task_id[:8]}",
                        daemon=True,
                    ).start()
                    self._send_json({"ok": True, "async": True, "task_id": task_id}, status=202)
                    return

                res = tailor_application_materials(slug, fetch_url=fetch_url, use_ai=True, force_track=force_track)
                self._send_json(res, status=200 if res.get("ok") else 404)
                return

            if path.startswith("/api/app/") and path.endswith("/outreach/resolve"):
                slug = path.split("/api/app/", 1)[1].rsplit("/outreach/resolve", 1)[0].strip("/")
                res = resolve_company_outreach_profile(
                    slug,
                    persist=True,
                    use_network=True,
                    force=bool(body.get("force", False)),
                )
                self._send_json(res, status=200 if res.get("ok") else 404)
                return

            if path.startswith("/api/app/") and path.endswith("/outreach/log"):
                slug = path.split("/api/app/", 1)[1].rsplit("/outreach/log", 1)[0].strip("/")
                res = log_outreach_touchpoint(
                    slug=slug,
                    channel=body.get("channel", "linkedin_connect"),
                    recipient=body.get("recipient", ""),
                    note=body.get("note", ""),
                )
                self._send_json(res, status=200 if res.get("ok") else 404)
                return

            if path.startswith("/api/app/") and path.endswith("/email/send"):
                slug = path.split("/api/app/", 1)[1].rsplit("/email/send", 1)[0].strip("/")
                res = send_or_draft_application_email(
                    slug=slug,
                    to_email=body.get("to", ""),
                    subject=body.get("subject", ""),
                    body=body.get("body", ""),
                    mode=body.get("mode", "draft"),
                    attach_resume=bool(body.get("attach_resume", True)),
                    attach_cover_letter=bool(body.get("attach_cover_letter", True)),
                )
                self._send_json(res)
                return

            if path.startswith("/api/app/") and path.endswith("/email/skip"):
                slug = path.split("/api/app/", 1)[1].rsplit("/email/skip", 1)[0].strip("/")
                reason = body.get("reason", "No-reply email address — skipping update email").strip()
                tracker = load_tracker()
                updated_app = None
                outreach_info = {
                    "mode": "skipped",
                    "timestamp": now_iso(),
                    "label": "🚫 No-Reply (Email Skipped)",
                    "reason": reason,
                }
                for a in tracker.get("applications", []):
                    if a.get("slug") == slug:
                        a["outreach_status"] = outreach_info
                        a.pop("pending_outreach", None)
                        if (a.get("status") or "").lower() == "recruiter screen":
                            a["status"] = "Applied"
                        if "interview_action" in a:
                            a["interview_action"]["needs_action"] = False
                            a["interview_action"]["dismissed_from_queue"] = True
                        a["updated_at"] = now_iso()
                        updated_app = a
                        break
                save_tracker(tracker)

                meta_path = APPS_DIR / slug / "meta.json"
                if meta_path.exists():
                    try:
                        m = json.loads(meta_path.read_text(encoding="utf-8"))
                        m["outreach_status"] = outreach_info
                        m.pop("pending_outreach", None)
                        if (m.get("status") or "").lower() == "recruiter screen":
                            m["status"] = "Applied"
                        meta_path.write_text(json.dumps(m, indent=2), encoding="utf-8")
                    except Exception:
                        pass

                add_timeline_event(
                    slug=slug,
                    event_type="note",
                    category="portal",
                    title="Skipped Update Email (No-Reply Address)",
                    summary=reason,
                    new_status="Applied",
                )
                self._send_json({"ok": True, "application": updated_app})
                return

            if path.startswith("/api/app/") and path.endswith("/interview/resolve"):
                slug = path.split("/api/app/", 1)[1].rsplit("/interview/resolve", 1)[0].strip("/")
                tracker = load_tracker()
                updated_app = None
                for a in tracker.get("applications", []):
                    if a.get("slug") == slug:
                        ia = a.setdefault("interview_action", {})
                        if body.get("dismiss"):
                            ia["needs_action"] = False
                            ia["status"] = "Scheduled" if body.get("scheduled_datetime") else "Reviewed"
                        if body.get("dismiss_banner"):
                            ia["dismissed_banner"] = True
                            ia["needs_action"] = False
                        if body.get("remove_from_queue"):
                            ia["needs_action"] = False
                            ia["dismissed_from_queue"] = True
                            if (a.get("status") or "").lower() == "recruiter screen":
                                a["status"] = "Applied"
                        if body.get("new_status"):
                            a["status"] = body["new_status"]
                        if "scheduled_datetime" in body:
                            sched_val = str(body["scheduled_datetime"] or "").strip()
                            ia["scheduled_datetime"] = sched_val
                            if sched_val:
                                ia["status"] = f"Scheduled: {sched_val}"
                                ia["needs_action"] = False
                                ia["dismissed_from_queue"] = False
                                rounds = ensure_interviews_list(a)
                                pending_target = None
                                for r in reversed(rounds):
                                    if (r.get("status") or "").strip().lower() in ("needs scheduling", "action required", "on hold"):
                                        pending_target = r
                                        break
                                if pending_target is None:
                                    if rounds:
                                        pending_target = rounds[-1]
                                    else:
                                        pending_target = {
                                            "id": f"rnd-{uuid.uuid4().hex[:8]}",
                                            "round": 1,
                                            "title": ia.get("subject") or "Round 1 — Initial Interview",
                                            "format": "Video / Phone",
                                            "meeting_link": (ia.get("scheduling_links") or [""])[0],
                                            "interviewers": ia.get("sender") or "",
                                            "created_at": now_iso(),
                                        }
                                        rounds.append(pending_target)
                                pending_target["status"] = "Scheduled"
                                pending_target["scheduled_datetime"] = sched_val
                                pending_target["updated_at"] = now_iso()
                                sync_interview_action_summary(a)
                                add_timeline_event(
                                    slug=slug,
                                    event_type="interview",
                                    category="interview",
                                    title=f"Interview Scheduled: {sched_val}",
                                    summary=f"Booked interview slot for {a.get('company')} — {a.get('role')}.",
                                )
                        a["updated_at"] = now_iso()
                        updated_app = a
                        break
                save_tracker(tracker)
                self._send_json({"ok": True, "application": updated_app})
                return

            if path.startswith("/api/app/") and path.endswith("/interview/round"):
                slug = path.split("/api/app/", 1)[1].rsplit("/interview/round", 1)[0].strip("/")
                tracker = load_tracker()
                updated_app = None
                for a in tracker.get("applications", []):
                    if a.get("slug") == slug:
                        rounds = ensure_interviews_list(a)
                        rid = (body.get("id") or "").strip()
                        if body.get("delete") and rid:
                            rounds[:] = [r for r in rounds if r.get("id") != rid]
                            for idx, r in enumerate(rounds, start=1):
                                r["round"] = idx
                        else:
                            target = next((r for r in rounds if rid and r.get("id") == rid), None)
                            is_new = target is None
                            if is_new:
                                next_num = len(rounds) + 1
                                target = {
                                    "id": f"rnd-{uuid.uuid4().hex[:8]}",
                                    "round": int(body.get("round") or next_num),
                                    "created_at": now_iso(),
                                }
                                rounds.append(target)
                            for k in ("title", "status", "scheduled_datetime", "format", "meeting_link", "interviewers", "prep", "notes", "gmail_url"):
                                if k in body and body[k] is not None:
                                    target[k] = str(body[k]).strip()
                            if "round" in body and body["round"]:
                                target["round"] = int(body["round"])
                            target.setdefault("status", "Scheduled")
                            target.setdefault("title", f"Round {target['round']} Interview")
                            target["updated_at"] = now_iso()
                            rounds.sort(key=lambda r: int(r.get("round") or 99))
                            if is_new and target.get("scheduled_datetime"):
                                add_timeline_event(
                                    slug=slug,
                                    event_type="interview",
                                    category="interview",
                                    title=f"Round {target['round']} Interview {target['status']}: {target['scheduled_datetime']}",
                                    summary=f"{target.get('title')} — {target.get('interviewers') or a.get('company')}",
                                )
                        a["status"] = "Interviewing"
                        sync_interview_action_summary(a)
                        a["updated_at"] = now_iso()
                        updated_app = a
                        break
                save_tracker(tracker)
                self._send_json({"ok": True, "application": updated_app})
                return

            if path.startswith("/api/app/") and path.endswith("/craft-answer/clarify"):
                slug = path.split("/api/app/", 1)[1].rsplit("/craft-answer/clarify", 1)[0].strip("/")
                question = (body.get("question") or "").strip()
                candidate_context = str(body.get("candidate_context") or "").strip()
                res = clarify_application_question(
                    slug=slug,
                    question=question,
                    candidate_context=candidate_context,
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path.startswith("/api/app/") and path.endswith("/craft-answer"):
                slug = path.split("/api/app/", 1)[1].rsplit("/craft-answer", 1)[0].strip("/")
                question = (body.get("question") or "").strip()
                style = (body.get("style") or "both").strip()
                candidate_context = str(body.get("candidate_context") or "").strip()
                use_web_research = True if body.get("use_web_research") is None else bool(body.get("use_web_research"))
                clarif_ans = body.get("clarification_answers") if isinstance(body.get("clarification_answers"), list) else None
                save_sb = bool(body.get("save_to_story_bank", False))
                sb_title = str(body.get("story_title") or "").strip()
                raw_sb_tags = body.get("story_tags")
                sb_tags = (
                    [str(t).strip() for t in raw_sb_tags if str(t).strip()]
                    if isinstance(raw_sb_tags, list)
                    else None
                )
                res = craft_application_answer(
                    slug=slug,
                    question=question,
                    style=style,
                    save_to_qa_file=True,
                    candidate_context=candidate_context,
                    use_web_research=use_web_research,
                    clarification_answers=clarif_ans,
                    save_to_story_bank=save_sb,
                    story_title=sb_title,
                    story_tags=sb_tags,
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if path.startswith("/api/app/") and path.endswith("/timeline/add"):
                slug = path.split("/api/app/", 1)[1].rsplit("/timeline/add", 1)[0].strip("/")
                event = add_timeline_event(
                    slug=slug,
                    event_type=body.get("type", "note"),
                    category=body.get("category", "note"),
                    title=body.get("title", "Activity Logged").strip(),
                    summary=body.get("summary", "").strip(),
                    body=body.get("body", "").strip(),
                    sender=body.get("sender", "").strip(),
                    gmail_url=body.get("gmail_url", "").strip(),
                    new_status=body.get("new_status") or None,
                )
                self._send_json({"ok": True, "event": event, "timeline": load_timeline(slug)})
                return

            if path.startswith("/api/app/") and path.endswith("/timeline/delete"):
                slug = path.split("/api/app/", 1)[1].rsplit("/timeline/delete", 1)[0].strip("/")
                event_id = str(body.get("event_id") or body.get("id") or "").strip()
                if not event_id:
                    self._send_json({"ok": False, "error": "event_id is required"}, status=400)
                    return
                res = delete_timeline_event(slug=slug, event_id=event_id)
                self._send_json(res, status=200 if res.get("ok") else 404)
                return

            if path.startswith("/api/app/") and path.endswith("/research"):
                slug = path.split("/api/app/", 1)[1].rsplit("/research", 1)[0].strip("/")
                app_dir = APPS_DIR / slug
                if not app_dir.exists():
                    self._send_json({"ok": False, "error": "Application not found"}, status=404)
                    return
                from company_researcher import generate_company_research
                rec = load_application_record(slug)
                jd_path = app_dir / "job-description.md"
                jd_txt = jd_path.read_text(encoding="utf-8") if jd_path.exists() else ""
                known_site = str(rec.get("company_website") or "").strip()
                if not known_site and rec.get("company_domain"):
                    known_site = f"https://{str(rec['company_domain']).strip().removeprefix('https://').removeprefix('http://')}"
                found_domain = str(rec.get("company_domain") or "").strip()
                try:
                    from company_identity import resolve_company_domain, apply_company_domain

                    ident = resolve_company_domain(
                        rec.get("company") or slug,
                        job_url=rec.get("job_url") or "",
                        jd_text=jd_txt,
                        known_website=known_site,
                    )
                    if ident.get("domain"):
                        found_domain = ident["domain"]
                        known_site = ident.get("website") or f"https://www.{found_domain}"
                        apply_company_domain(rec.get("company") or slug, found_domain, known_site, force=True)
                except Exception as exc:
                    print(f"[{now_iso()}] [CompanyIdentity Warning] {str(exc)[:140]}", flush=True)
                research_md = generate_company_research(
                    company=rec.get("company") or slug,
                    role=rec.get("role") or "Role",
                    job_url=rec.get("job_url") or "",
                    jd_text=jd_txt,
                    timeline_events=load_timeline(slug),
                    use_web=True,
                    known_website=known_site,
                )
                (app_dir / "company-research.md").write_text(research_md, encoding="utf-8")
                self._send_json({"ok": True, "company_research": research_md, "company_domain": found_domain})
                return

            if path.startswith("/api/app/") and path.endswith("/status"):
                slug = path.split("/api/app/", 1)[1].rsplit("/status", 1)[0].strip("/")
                new_status = (body.get("status") or "").strip()
                note = (body.get("note") or "").strip()
                updated = update_application_status(slug, new_status, note=note)
                self._send_json({"ok": True, "application": updated})
                return

            if path.startswith("/api/app/") and path.endswith("/delete"):
                slug = path.split("/api/app/", 1)[1].rsplit("/delete", 1)[0].strip("/")
                res = permanently_delete_application(slug)
                self._send_json(res)
                return

            if path.startswith("/api/app/") and path.endswith("/switch-track"):
                slug = path.split("/api/app/", 1)[1].rsplit("/switch-track", 1)[0].strip("/")
                track_id = body.get("track_id", "master").strip()
                updated = switch_application_track(slug, track_id)
                self._send_json({"ok": True, "application": updated})
                return

            if path.startswith("/api/app/") and path.endswith("/save"):
                slug = path.split("/api/app/", 1)[1].rsplit("/save", 1)[0].strip("/")
                app_dir = APPS_DIR / slug
                if not app_dir.exists():
                    self._send_json({"ok": False, "error": "Not found"}, status=404)
                    return

                for field, filename in [
                    ("job_description", "job-description.md"),
                    ("company_research", "company-research.md"),
                    ("interview_prep", "interview-prep.md"),
                    ("interview_notes", "interview-notes.md"),
                    ("resume", "resume.md"),
                    ("cover_letter", "cover-letter.md"),
                    ("qa_responses", "qa-responses.md"),
                ]:
                    if field in body:
                        (app_dir / filename).write_text(body[field].strip() + "\n", encoding="utf-8")

                tracker = load_tracker()
                for a in tracker.get("applications", []):
                    if a.get("slug") == slug:
                        if "job_url" in body:
                            a["job_url"] = body["job_url"].strip()
                        if "applied_date" in body:
                            a["applied_date"] = body["applied_date"].strip()
                        if "salary_range" in body:
                            a["salary_range"] = body["salary_range"].strip()
                        if "location" in body:
                            a["location"] = body["location"].strip()
                save_tracker(tracker)

                if "status" in body:
                    update_application_status(slug, body["status"])

                updated = rescore_application(slug)
                self._send_json({"ok": True, "application": updated})
                return

            if path.startswith("/api/app/") and path.endswith("/push-drive"):
                slug = path.split("/api/app/", 1)[1].rsplit("/push-drive", 1)[0].strip("/")
                urls = push_application_to_drive(slug)
                tracker = load_tracker()
                for a in tracker.get("applications", []):
                    if a.get("slug") == slug:
                        if urls.get("resume"):
                            a["drive_resume_url"] = urls["resume"]
                        if urls.get("cover_letter"):
                            a["drive_cover_letter_url"] = urls["cover_letter"]
                save_tracker(tracker)
                add_timeline_event(
                    slug=slug,
                    event_type="document",
                    category="portal",
                    title="Synced Tailored Resume & Cover Letter to Google Docs",
                    summary=f"Resume: {urls.get('resume', 'N/A')}",
                )
                self._send_json({"ok": True, "urls": urls})
                return

            self._send_json({"ok": False, "error": "Unknown endpoint"}, status=404)
        except PayloadTooLargeError as e:
            self._send_json({"ok": False, "error": str(e)}, status=413)
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, status=400)


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def main() -> None:
    parser = argparse.ArgumentParser(description="Job Search Command Center Local Web Server")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "8080") or "8080"),
        help="Port to bind localhost server (default: 8080 or PORT env var)",
    )
    parser.add_argument(
        "--no-bg",
        action="store_true",
        help="Disable background Gmail poller, GitHub auto-backup, and Morning Scout threads",
    )
    args, _ = parser.parse_known_args()

    no_bg = args.no_bg or os.environ.get("JOBSEARCH_NO_BG") == "1"
    if not no_bg:
        start_gmail_auto_poller()
        start_github_auto_backup()
        start_morning_scout_scheduler()
        start_log_audit_scheduler()

    port = int(args.port or 8080)
    server = ReusableThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)
    bg_label = "no background pollers" if no_bg else "Gmail Poller + 8h GitHub Backup + 07:30 Morning Scout + Twice-Daily Log Auditor active"
    print(
        f"[{now_iso()}] Job Search Command Center running at http://localhost:{port} ({bg_label})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server.", flush=True)


if __name__ == "__main__":
    main()
