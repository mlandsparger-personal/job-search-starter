#!/usr/bin/env python3
"""
Slack Webhook Notification Engine for Job Search Command Center.

Sends rich Slack Block Kit notifications whenever the 10-minute Gmail monitor
discovers a new job-related email across any classification:
  - interview: Schedule Interview / Phone Screen / Availability Request
  - recruiter: Recruiter Outreach / Reply
  - assessment: Technical Assessment / Take-Home Exercise
  - offer: Offer Correspondence
  - confirmation: Application Confirmation ("Thank you for applying")
  - rejection: Application Closed / Rejected
"""

from __future__ import annotations

import datetime
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

from gdrive_sync import load_profile, save_profile

ROOT_DIR = Path(__file__).resolve().parent.parent
SYNC_STATE_PATH = ROOT_DIR / "tracker" / "sync_state.json"
_SYNC_STATE_LOCK = threading.RLock()
_PRESERVE_NONEMPTY_STATE_KEYS = (
    "last_morning_scout_date",
    "last_morning_scout_at",
    "last_github_backup_at",
    "next_github_backup_at",
    "last_github_backup_status",
    "last_gmail_sync_at",
    "next_gmail_sync_at",
    "last_sync_summary",
    "poll_interval_seconds",
)
_UNION_STATE_LIST_KEYS = (
    "notified_message_ids",
    "notified_scout_job_ids",
)

CATEGORY_META = {
    "interview": {
        "emoji": "🎯",
        "label": "INTERVIEW INVITE — Action Required!",
        "color": "#10b981",
    },
    "recruiter": {
        "emoji": "👋",
        "label": "Recruiter Outreach / Reply",
        "color": "#38bdf8",
    },
    "on_hold": {
        "emoji": "⏸️",
        "label": "Application Paused / On Hold",
        "color": "#f59e0b",
    },
    "assessment": {
        "emoji": "⚡",
        "label": "Technical Assessment / Exercise",
        "color": "#a855f7",
    },
    "offer": {
        "emoji": "🏆",
        "label": "OFFER CORRESPONDENCE!",
        "color": "#22c55e",
    },
    "confirmation": {
        "emoji": "📥",
        "label": "Application Confirmation Received",
        "color": "#64748b",
    },
    "rejection": {
        "emoji": "📋",
        "label": "Application Status Update: Closed / Not Moving Forward",
        "color": "#ef4444",
    },
    "correspondence": {
        "emoji": "✉️",
        "label": "Job Correspondence Update",
        "color": "#94a3b8",
    },
}


def _default_sync_state() -> dict:
    return {
        "last_gmail_sync_at": "",
        "next_gmail_sync_at": "",
        "poll_interval_seconds": 600,
        "last_sync_summary": {},
        "notified_message_ids": [],
        "slack_history": [],
    }


def _sync_state_backup_path() -> Path:
    return SYNC_STATE_PATH.with_suffix(".json.bak")


def _read_valid_sync_state_file(path: Path) -> Optional[dict]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        return None
    return None


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2) + "\n"
    tmp_path = path.with_name(f"{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass


def load_sync_state() -> dict:
    """Thread-safe sync state loader with retry and `.json.bak` crash/truncation recovery."""
    with _SYNC_STATE_LOCK:
        data: Optional[dict] = None
        for attempt in range(3):
            data = _read_valid_sync_state_file(SYNC_STATE_PATH)
            if data is not None:
                break
            if not SYNC_STATE_PATH.exists():
                break
            if attempt < 2:
                time.sleep(0.02)

        if data is None:
            data = _read_valid_sync_state_file(_sync_state_backup_path())

        out = _default_sync_state()
        if isinstance(data, dict):
            out.update(data)
        if not isinstance(out.get("notified_message_ids"), list):
            out["notified_message_ids"] = []
        if not isinstance(out.get("slack_history"), list):
            out["slack_history"] = []
        return out


def save_sync_state(state: dict) -> None:
    """Thread-safe, atomic sync state saver that merges preserved fields & notified IDs across writers."""
    with _SYNC_STATE_LOCK:
        incoming = dict(state or {})
        disk_state = _read_valid_sync_state_file(SYNC_STATE_PATH)
        if disk_state is None:
            disk_state = _read_valid_sync_state_file(_sync_state_backup_path())

        merged: dict = dict(disk_state or {})
        for k, v in incoming.items():
            if k in _UNION_STATE_LIST_KEYS or k in _PRESERVE_NONEMPTY_STATE_KEYS:
                continue
            merged[k] = v

        for k in _PRESERVE_NONEMPTY_STATE_KEYS:
            if k in incoming:
                inc_val = incoming[k]
                if inc_val:
                    merged[k] = inc_val
                elif k not in merged:
                    merged[k] = inc_val

        for lk in _UNION_STATE_LIST_KEYS:
            disk_vals = merged.get(lk) if isinstance(merged.get(lk), list) else []
            inc_vals = incoming.get(lk) if isinstance(incoming.get(lk), list) else []
            if disk_vals or inc_vals or lk in incoming:
                merged[lk] = sorted({str(x) for x in (list(disk_vals) + list(inc_vals)) if str(x).strip()})

        defaults = _default_sync_state()
        for dk, dv in defaults.items():
            merged.setdefault(dk, dv)

        _atomic_write_json(SYNC_STATE_PATH, merged)
        _atomic_write_json(_sync_state_backup_path(), merged)


def get_slack_config() -> dict:
    profile = load_profile()
    notifications = profile.setdefault("notifications", {})
    notifications.setdefault("slack_webhook_url", "")
    notifications.setdefault("slack_enabled", True)
    notifications.setdefault(
        "slack_categories",
        ["confirmation", "interview", "recruiter", "on_hold", "assessment", "offer", "rejection", "correspondence"],
    )
    notifications.setdefault("gmail_poll_interval_minutes", 10)
    notifications.setdefault("dashboard_url", "")
    return notifications


def get_dashboard_base_url() -> str:
    """Return configured base dashboard URL from profile, defaulting to localhost:8080."""
    cfg = get_slack_config()
    url = (cfg.get("dashboard_url") or "").strip().rstrip("/")
    return url or "http://localhost:8080"


def save_slack_config(
    webhook_url: Optional[str] = None,
    enabled: Optional[bool] = None,
    categories: Optional[List[str]] = None,
    poll_interval_minutes: Optional[int] = None,
    dashboard_url: Optional[str] = None,
) -> dict:
    profile = load_profile()
    notifications = profile.setdefault("notifications", {})
    if webhook_url is not None:
        cleaned_hook = webhook_url.strip()
        if cleaned_hook:
            import urllib.parse
            hp = urllib.parse.urlparse(cleaned_hook)
            host_low = (hp.hostname or "").lower()
            if hp.scheme != "https" or host_low not in ("hooks.slack.com", "hooks.slack-gov.com"):
                raise ValueError("Slack Webhook URL must start with https://hooks.slack.com/...")
        notifications["slack_webhook_url"] = cleaned_hook
    if enabled is not None:
        notifications["slack_enabled"] = bool(enabled)
    if categories is not None:
        notifications["slack_categories"] = categories
    if poll_interval_minutes is not None:
        notifications["gmail_poll_interval_minutes"] = max(1, int(poll_interval_minutes))
    if dashboard_url is not None:
        notifications["dashboard_url"] = dashboard_url.strip().rstrip("/")
    save_profile(profile)
    return notifications


def post_to_slack_webhook(payload: dict, webhook_url: Optional[str] = None) -> dict:
    cfg = get_slack_config()
    url = (webhook_url or cfg.get("slack_webhook_url") or "").strip()
    if not url:
        return {"ok": False, "skipped": True, "reason": "No Slack Webhook URL configured yet."}

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "JobSearchCommandCenter/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp_text = resp.read().decode("utf-8", errors="replace")
            return {"ok": True, "response": resp_text}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def send_slack_email_notification(
    company: str,
    role: str,
    slug: str,
    category: str,
    subject: str,
    sender: str,
    snippet: str,
    gmail_url: str,
    new_status: str,
    fit_score: int = 0,
    scheduling_links: Optional[List[str]] = None,
    message_id: str = "",
    force: bool = False,
) -> dict:
    """
    Format and send a rich Slack message for a classified job email.
    Deduplicates by message_id unless force=True.
    """
    state = load_sync_state()
    notified_ids = set(state.get("notified_message_ids", []))
    if message_id and message_id in notified_ids and not force:
        return {"ok": True, "skipped": True, "reason": "Already notified for this message_id"}

    cfg = get_slack_config()
    allowed = cfg.get(
        "slack_categories",
        ["confirmation", "interview", "recruiter", "on_hold", "assessment", "offer", "rejection", "correspondence"],
    )
    is_allowed_category = category in allowed or (
        category == "on_hold"
        and any(fallback in allowed for fallback in ("recruiter", "correspondence", "rejection"))
    )
    if not force and not is_allowed_category:
        return {"ok": True, "skipped": True, "reason": f"Category '{category}' not in allowed Slack categories"}

    meta = CATEGORY_META.get(category, CATEGORY_META["correspondence"])
    emoji = meta["emoji"]
    label = meta["label"]

    header_text = f"{emoji} {label}: {company}"
    clean_snippet = (snippet or "").strip()[:350]
    scheduling_links = scheduling_links or []

    fields = [
        {"type": "mrkdwn", "text": f"*Company & Role:*\n*{company}* — {role}"},
        {"type": "mrkdwn", "text": f"*Pipeline Status:*\n`{new_status}` ({fit_score}% ATS Fit)"},
        {"type": "mrkdwn", "text": f"*Classification:*\n`{category.upper()}`"},
        {"type": "mrkdwn", "text": f"*From:*\n{sender or 'N/A'}"},
    ]

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": header_text[:150], "emoji": True},
        },
        {"type": "section", "fields": fields},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Subject:* {subject}\n>{clean_snippet}",
            },
        },
    ]

    if category == "interview":
        sched_lines = ["*🎯 Dashboard Auto-Actions Triggered:*", "• Status advanced to `Interviewing`", "• Tailored `interview-prep.md` generated & ready in your Interview Hub"]
        if scheduling_links:
            sched_lines.append(f"• *Scheduling Link Detected:* <{scheduling_links[0]}|Click to Book Interview Slot>")
        else:
            sched_lines.append("• *Availability Reply Drafted:* Ready to review & send in 1 click on the Dashboard")
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "\n".join(sched_lines)},
            }
        )

    action_links = []
    if gmail_url:
        action_links.append(f"<{gmail_url}|📬 Open Email in Gmail>")
    if scheduling_links:
        action_links.append(f"<{scheduling_links[0]}|📅 Book Interview Time>")
    base_url = get_dashboard_base_url()
    dash_url = base_url
    if slug:
        dash_url = f"{base_url}/?app={urllib.parse.quote(slug)}"
        if category == "interview":
            dash_url += "&subtab=interview"
    action_links.append(f"<{dash_url}|🖥️ Open in Job Search Dashboard>")

    blocks.append(
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": "  |  ".join(action_links)}],
        }
    )
    blocks.append({"type": "divider"})

    payload = {
        "text": f"{emoji} [{category.upper()}] {company} ({role}) — {subject}",
        "blocks": blocks,
    }

    res = post_to_slack_webhook(payload)

    # Record in sync_state atomically under lock so concurrent writers cannot drop IDs
    now_str = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")
    with _SYNC_STATE_LOCK:
        fresh_state = load_sync_state()
        fresh_ids = set(fresh_state.get("notified_message_ids", []))
        history = list(fresh_state.get("slack_history") or [])
        history.insert(
            0,
            {
                "timestamp": now_str,
                "company": company,
                "role": role,
                "slug": slug,
                "category": category,
                "subject": subject,
                "delivered": bool(res.get("ok") and not res.get("skipped")),
                "status_note": "Delivered to Slack" if (res.get("ok") and not res.get("skipped")) else res.get("reason") or res.get("error", "Not configured"),
            },
        )
        fresh_state["slack_history"] = history[:50]
        if message_id and res.get("ok") and not res.get("skipped"):
            fresh_ids.add(message_id)
            fresh_state["notified_message_ids"] = sorted(fresh_ids)
        save_sync_state(fresh_state)
    return res


def send_test_slack_notification(webhook_url: Optional[str] = None) -> dict:
    """Send a test notification to verify the user's Slack Incoming Webhook."""
    base_url = get_dashboard_base_url()
    host_label = urllib.parse.urlparse(base_url).netloc or base_url
    payload = {
        "text": "🎯 Job Search Command Center — Slack Webhook Connected!",
        "blocks": [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": "🎯 Job Search Command Center — Slack Alerts Active!",
                    "emoji": True,
                },
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        "Your 10-minute Gmail monitor is connected to Slack! You will receive instant notifications here for:\n"
                        "• 🎯 *Interview Invitations* (with extracted Calendly/GoodTime booking links & auto-generated Interview Prep sheets)\n"
                        "• 👋 *Recruiter Replies & Outreach*\n"
                        "• ⚡ *Technical Assessments*\n"
                        "• 🏆 *Offer Correspondence*\n"
                        "• 📥 *Application Confirmations*\n"
                        "• 📋 *Application Rejections / Status Updates*"
                    ),
                },
            },
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"<{base_url}|🖥️ Open Job Search Dashboard ({host_label})>",
                    }
                ],
            },
        ],
    }
    return post_to_slack_webhook(payload, webhook_url=webhook_url)


def _slack_escape(text: str) -> str:
    """Escape Slack mrkdwn control characters in text fields."""
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _slack_safe_url(url: str) -> str:
    """Validate an http(s) URL for safe Slack <url|label> link formatting."""
    raw = str(url or "").strip()
    for ch in ("<", ">", "|", "\r", "\n", "\t", " "):
        raw = raw.replace(ch, "")
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    return raw


def send_morning_scout_slack_digest(
    matches: List[dict],
    scan_stats: Optional[dict] = None,
    is_test: bool = False,
) -> dict:
    """
    Format and send the Morning Passion Job Scout digest via Slack Block Kit.
    Uses get_dashboard_base_url() so links resolve to the configured dashboard URL.
    """
    cfg = get_slack_config()
    if not is_test and not cfg.get("slack_enabled", True):
        return {"ok": True, "skipped": True, "reason": "Slack notifications are disabled."}

    matches_list = list(matches or [])
    stats = scan_stats or {}
    base_url = get_dashboard_base_url()
    discover_url = f"{base_url}/?view=discover"

    domains_scanned = stats.get("domains_scanned")
    if domains_scanned is None:
        domains_scanned = stats.get(
            "domain_count",
            len(stats["domains"]) if isinstance(stats.get("domains"), list) else 0,
        )
    boards_scanned = stats.get("watchlist_boards_scanned")
    if boards_scanned is None:
        boards_scanned = stats.get("boards_scanned", stats.get("watchlist_count", 0))
    roles_evaluated = stats.get("total_evaluated")
    if roles_evaluated is None:
        roles_evaluated = stats.get(
            "total_roles_evaluated",
            stats.get("total_live_roles", stats.get("total_jobs", 0)),
        )
    digest_time = str(stats.get("digest_time") or "07:30").strip()

    count = len(matches_list)
    test_prefix = "[TEST] " if is_test else ""
    if count == 0:
        header_text = f"{test_prefix}🧭 Morning Passion Job Scout — Quiet Morning (0 New Matches)"
    else:
        match_word = "Match" if count == 1 else "Matches"
        header_text = f"{test_prefix}🧭 Morning Passion Job Scout — {count} High-Fit {match_word}"

    blocks: List[dict] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": header_text[:150], "emoji": True},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*Scan Summary:* *{domains_scanned}* domains scanned  |  "
                    f"*{boards_scanned}* watchlist boards scanned  |  "
                    f"*{roles_evaluated}* live roles evaluated"
                ),
            },
        },
        {"type": "divider"},
    ]

    if count == 0:
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        "No new above-threshold passion roles matched since the last digest.\n"
                        f"<{discover_url}|🖥️ Open Passion Scout in Command Center>"
                    ),
                },
            }
        )
    else:
        for idx, match in enumerate(matches_list[:5], 1):
            company = _slack_escape((match.get("company") or "Unknown Company").strip())
            role = _slack_escape((match.get("role") or match.get("title") or "Role").strip())
            priority_score = match.get("priority_score", match.get("match_score", 0))
            skill_fit = match.get("skill_fit", match.get("skill_score", 0))
            passion_fit = match.get("passion_fit", match.get("passion_score", 0))
            domain_name = _slack_escape(
                (match.get("domain_name") or match.get("domain") or match.get("domain_id") or "Passion Track").strip()
            )
            salary_raw = (match.get("salary_range") or "").strip()
            salary_text = _slack_escape(salary_raw) if salary_raw else "Salary unlisted"
            below_floor = bool(match.get("below_floor_mission_fit"))
            floor_note = " _(below salary floor — mission fit)_" if below_floor else ""

            scout_note_raw = (match.get("scout_note") or match.get("fit_reason") or "").strip()[:400]
            posting_url = _slack_safe_url(match.get("url") or match.get("job_url") or "")

            lines = [
                f"*{idx}. {company} — {role}*",
                (
                    f"`Priority {priority_score}%` | `Skill {skill_fit}%` | `Passion {passion_fit}%` | "
                    f"Domain: *{domain_name}* | {salary_text}{floor_note}"
                ),
            ]
            if scout_note_raw:
                escaped_note = _slack_escape(scout_note_raw)
                quoted_lines = "\n".join(f">{line}" for line in escaped_note.splitlines() if line.strip())
                if quoted_lines:
                    lines.append(quoted_lines)

            links = []
            if posting_url:
                links.append(f"<{posting_url}|🔗 Open Posting>")
            links.append(f"<{discover_url}|🖥️ Review in Command Center>")
            lines.append("  |  ".join(links))

            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": "\n".join(lines)[:2950]},
                }
            )

        if count > 5:
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"_+{count - 5} more matches ready to review in <{discover_url}|Command Center>._",
                    },
                }
            )

    now_str = datetime.datetime.now(datetime.timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M %Z")
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Sent {now_str}  |  Digest schedule: {digest_time} daily  |  <{discover_url}|🧭 Open Passion Scout>",
                }
            ],
        }
    )

    payload = {
        "text": header_text,
        "blocks": blocks,
    }
    return post_to_slack_webhook(payload)


def send_bug_audit_slack_notification(audit_result: dict, force: bool = False) -> dict:
    """
    Send a Slack Block Kit alert when the Twice-Daily Log Auditor finds new/reopened
    errors or open P1/P2 issues in `bugs/`. Stays silent when healthy unless `force=True`.
    """
    cfg = get_slack_config()
    if not force and not cfg.get("slack_enabled", True):
        return {"ok": True, "skipped": True, "reason": "Slack notifications are disabled."}

    res = audit_result or {}
    summary = res.get("summary") or {}
    new_bugs = list(res.get("new_bugs") or [])
    reopened_bugs = list(res.get("reopened_bugs") or [])
    all_bugs = list(summary.get("bugs") or [])
    open_p12 = [b for b in all_bugs if b.get("status") in ("Open", "Triaged") and b.get("severity") in ("P1", "P2")]
    open_manual = [b for b in all_bugs if b.get("status") in ("Open", "Triaged") and b.get("source") == "manual"]

    has_findings = bool(new_bugs or reopened_bugs or open_p12 or open_manual)
    if not force and not has_findings:
        return {"ok": True, "skipped": True, "reason": "No new, reopened, manual, or open P1/P2 items detected."}

    base_url = get_dashboard_base_url()
    bugs_url = _slack_safe_url(f"{base_url}/?view=help") or "http://localhost:8080/?view=help"

    p1_cnt = int(summary.get("p1_count") or 0)
    p2_cnt = int(summary.get("p2_count") or 0)
    p3_cnt = int(summary.get("p3_count") or 0)
    open_cnt = int(summary.get("open_count") or 0)

    if new_bugs or reopened_bugs:
        header_text = f"🐞 Log Audit Alert — {len(new_bugs)} New, {len(reopened_bugs)} Reopened ({open_cnt} Open)"
    elif open_cnt > 0:
        header_text = f"🐞 Log Audit Reminder — {open_cnt} Open Issue(s) ({p1_cnt} P1, {p2_cnt} P2)"
    else:
        header_text = "✅ Log Audit Clean — 0 Open Errors"

    blocks: List[dict] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": header_text[:150], "emoji": True},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*Audit Window:* `{res.get('lines_scanned', 0)}` lines scanned | "
                    f"*Open Total:* `{open_cnt}` (`P1`: {p1_cnt}, `P2`: {p2_cnt}, `P3`: {p3_cnt})"
                ),
            },
        },
        {"type": "divider"},
    ]

    display_list: List[dict] = []
    seen_ids = set()
    for item in new_bugs + reopened_bugs + open_manual + open_p12:
        bid = str(item.get("id") or "")
        if bid and bid not in seen_ids:
            seen_ids.add(bid)
            display_list.append(item)

    if not display_list:
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"All tracked errors are resolved cleanly.\n<{bugs_url}|🐞 Open Quality & Bugs View>",
                },
            }
        )
    else:
        sev_icon = {"P1": "🔴", "P2": "🟠", "P3": "🟡"}
        for b in display_list[:5]:
            sev = str(b.get("severity") or "P3")
            icon = sev_icon.get(sev, "🟡")
            bid = _slack_escape(str(b.get("id") or ""))
            title = _slack_escape(str(b.get("title") or ""))
            comp = _slack_escape(str(b.get("component") or ""))
            occ = int(b.get("occurrences") or 1)
            fname = _slack_escape(str(b.get("filename") or f"{bid}.md"))
            triage_raw = (b.get("ai_triage") or "").strip().replace("**", "*").splitlines()
            triage_preview = _slack_escape(" | ".join(ln.strip("- ") for ln in triage_raw[:2] if ln.strip()))[:280]
            line_parts = [
                f"{icon} *[{sev}] `{bid}` — {title}*",
                f"Component: `{comp}` | Hits: `{occ}` | File: `bugs/{fname}`",
            ]
            if triage_preview:
                line_parts.append(f">{triage_preview}")
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": "\n".join(line_parts)[:2900]},
                }
            )

    now_str = datetime.datetime.now(datetime.timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M %Z")
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Audited {now_str} | Schedule: 08:00 & 18:00 daily | <{bugs_url}|🖥️ Review & Triage Bugs>",
                }
            ],
        }
    )

    return post_to_slack_webhook({"text": header_text, "blocks": blocks})
