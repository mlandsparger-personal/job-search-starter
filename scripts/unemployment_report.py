#!/usr/bin/env python3
"""
Unemployment Insurance (UI) Work Search & Application Audit Report Generator.
Configurable for any state workforce agency (with built-in presets including
Utah DWS, California EDD, Texas TWC, New York DOL, Colorado CDLE, Washington ESD,
and Generic UI Work Search).

Generates structured reports for any selected number of days or custom date range
(including Sunday-to-Saturday UI benefit claim weeks), capturing all fields needed
for weekly UI filings and Benefit Accuracy Measurement (BAM) audits:
  1. Date of Contact / Application Submission (both MM/DD/YYYY and YYYY-MM-DD)
  2. Employer / Company Name
  3. Job Title / Position Applied For
  4. Employer Website / Job URL & Location (City, State / Remote)
  5. Contact Person / Recruiter Name, Email, or ATS Portal (Workable, SmartRecruiters, etc.)
  6. Method of Contact (Online Application, Direct Email with Resume, etc.)
  7. Result of Contact / Current Status (Confirmation Received, Recruiter Reply, Interviewing, etc.)
  8. Verifiable Correspondence & Audit Trail (All confirmation/recruiter/interview emails with
     timestamps, sender addresses, subject lines, Gmail Message IDs, and excerpts)
  9. Sunday–Saturday Weekly Claim Compliance Summary (configurable weekly quota)
"""

from __future__ import annotations

import copy
import csv
import datetime
import html
import io
import re
import urllib.parse
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from build_docs import get_candidate_file_prefix
from gdrive_sync import load_profile, save_profile
from gmail_sync import _extract_job_url_from_email, _extract_role_from_body
from job_manager import APPS_DIR, load_timeline, load_tracker

ROOT_DIR = Path(__file__).resolve().parent.parent
REPORTS_DIR = ROOT_DIR / "tracker" / "reports"


def _is_candidate_sender(sender: str) -> bool:
    """Return True if the sender header belongs to the candidate configured in master/profile.json."""
    s_low = (sender or "").lower()
    if not s_low:
        return False
    try:
        cand_email = str((load_profile().get("candidate") or {}).get("email") or "").strip().lower()
    except Exception:
        cand_email = ""
    if cand_email and cand_email != "your.email@example.com":
        if cand_email in s_low:
            return True
        local_part = cand_email.split("@", 1)[0]
        if len(local_part) >= 5 and f"{local_part}@" in s_low:
            return True
    return False

STATE_WORK_SEARCH_PRESETS: Dict[str, dict] = {
    "generic": {
        "state": "US",
        "agency_name": "State Unemployment Work Search",
        "agency_short": "UI Work Search",
        "portal_url": "",
        "portal_label": "State UI Portal",
        "weekly_quota": 3,
        "week_window_label": "Sun–Sat",
        "contact_methods": {
            "website": "Online Application (Company Website / ATS)",
            "email": "Direct Email to Employer / Recruiter",
            "other": "Other",
        },
        "result_labels": {
            "offer": "Job Offered",
            "interview": "Interviewing",
            "filled": "Position Filled",
            "rejected": "Closed / Not Selected",
            "waiting": "Application Submitted / Waiting",
        },
    },
    "UT": {
        "state": "UT",
        "agency_name": "Utah Department of Workforce Services (DWS)",
        "agency_short": "Utah DWS",
        "portal_url": "https://jobs.utah.gov",
        "portal_label": "jobs.utah.gov",
        "weekly_quota": 4,
        "week_window_label": "Sun–Sat",
        "contact_methods": {
            "website": "Completed application through company website",
            "email": "Emailed resume and\\or application to company representative",
            "other": "Other -- requires text",
        },
        "result_labels": {
            "offer": "Job Offered",
            "interview": "Interview",
            "filled": "Position Filled",
            "rejected": "Other -- requires text",
            "waiting": "Still Waiting",
        },
    },
    "CA": {
        "state": "CA",
        "agency_name": "California Employment Development Department (EDD)",
        "agency_short": "CA EDD",
        "portal_url": "https://edd.ca.gov",
        "portal_label": "edd.ca.gov",
        "weekly_quota": 3,
        "week_window_label": "Sun–Sat",
    },
    "TX": {
        "state": "TX",
        "agency_name": "Texas Workforce Commission (TWC)",
        "agency_short": "Texas TWC",
        "portal_url": "https://www.twc.texas.gov",
        "portal_label": "twc.texas.gov",
        "weekly_quota": 3,
        "week_window_label": "Sun–Sat",
    },
    "NY": {
        "state": "NY",
        "agency_name": "New York Department of Labor (NYSDOL)",
        "agency_short": "NY DOL",
        "portal_url": "https://dol.ny.gov",
        "portal_label": "dol.ny.gov",
        "weekly_quota": 3,
        "week_window_label": "Mon–Sun",
    },
    "CO": {
        "state": "CO",
        "agency_name": "Colorado Department of Labor and Employment (CDLE)",
        "agency_short": "CO CDLE",
        "portal_url": "https://cdle.colorado.gov",
        "portal_label": "cdle.colorado.gov",
        "weekly_quota": 5,
        "week_window_label": "Sun–Sat",
    },
    "WA": {
        "state": "WA",
        "agency_name": "Washington Employment Security Department (ESD)",
        "agency_short": "WA ESD",
        "portal_url": "https://esd.wa.gov",
        "portal_label": "esd.wa.gov",
        "weekly_quota": 3,
        "week_window_label": "Sun–Sat",
    },
}


def _sanitize_portal_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    return raw


def _merge_work_search_dict(base: dict, override: dict) -> dict:
    merged = copy.deepcopy(base)
    if not isinstance(override, dict):
        return merged
    for key in ("state", "agency_name", "agency_short", "portal_url", "portal_label", "week_window_label"):
        if key in override and override[key] is not None:
            merged[key] = str(override[key]).strip()
    if override.get("weekly_quota") is not None:
        try:
            merged["weekly_quota"] = max(1, min(20, int(override["weekly_quota"])))
        except Exception:
            pass
    for sub in ("contact_methods", "result_labels"):
        if isinstance(override.get(sub), dict):
            sub_map = dict(merged.get(sub) or {})
            for k, v in override[sub].items():
                if v is not None:
                    sub_map[str(k)] = str(v)
            merged[sub] = sub_map
    merged["portal_url"] = _sanitize_portal_url(merged.get("portal_url", ""))
    if merged["portal_url"] and not merged.get("portal_label"):
        merged["portal_label"] = urllib.parse.urlparse(merged["portal_url"]).netloc
    return merged


def get_work_search_config(profile: Optional[dict] = None) -> dict:
    """Resolve state work-search reporting config from master/profile.json with clean generic defaults."""
    prof = profile if isinstance(profile, dict) else (load_profile() or {})
    raw_ws = prof.get("work_search_reporting") if isinstance(prof.get("work_search_reporting"), dict) else {}
    state_code = str(raw_ws.get("state") or "").strip().upper()
    cfg = copy.deepcopy(STATE_WORK_SEARCH_PRESETS["generic"])
    if state_code and state_code in STATE_WORK_SEARCH_PRESETS:
        cfg = _merge_work_search_dict(cfg, STATE_WORK_SEARCH_PRESETS[state_code])
    cfg = _merge_work_search_dict(cfg, raw_ws)
    return cfg


def save_work_search_config(cfg_data: dict) -> dict:
    """Persist validated state work-search settings to master/profile.json."""
    profile = load_profile() or {}
    payload = dict(cfg_data or {}) if isinstance(cfg_data, dict) else {}
    state_code = str(payload.get("state") or "").strip().upper()
    base = copy.deepcopy(STATE_WORK_SEARCH_PRESETS["generic"])
    if payload.get("apply_preset"):
        if state_code in STATE_WORK_SEARCH_PRESETS:
            base = _merge_work_search_dict(base, STATE_WORK_SEARCH_PRESETS[state_code])
        saved_cfg = _merge_work_search_dict(base, payload)
    else:
        current = get_work_search_config(profile)
        if state_code and state_code != current.get("state", "").upper():
            if state_code in STATE_WORK_SEARCH_PRESETS:
                current = _merge_work_search_dict(base, STATE_WORK_SEARCH_PRESETS[state_code])
            else:
                current = _merge_work_search_dict(base, {"state": state_code})
        if "portal_url" in payload and "portal_label" not in payload:
            clean_u = _sanitize_portal_url(payload["portal_url"])
            payload["portal_label"] = urllib.parse.urlparse(clean_u).netloc if clean_u else "State UI Portal"
        saved_cfg = _merge_work_search_dict(current, payload)
    profile["work_search_reporting"] = saved_cfg
    save_profile(profile)
    return saved_cfg


def _parse_date(date_str: str) -> Optional[datetime.date]:
    if not date_str:
        return None
    raw = str(date_str).strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", raw):
        try:
            return datetime.date.fromisoformat(raw[:10])
        except ValueError:
            return None
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})\b", raw)
    if m:
        try:
            return datetime.date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None
    return None


def _format_mdy(d: Optional[datetime.date]) -> str:
    if not d:
        return "N/A"
    return d.strftime("%m/%d/%Y")


def _sunday_saturday_week(d: datetime.date) -> Tuple[datetime.date, datetime.date]:
    """Return the (Sunday, Saturday) unemployment benefit week containing date `d`."""
    days_since_sunday = (d.weekday() + 1) % 7
    sunday = d - datetime.timedelta(days=days_since_sunday)
    saturday = sunday + datetime.timedelta(days=6)
    return sunday, saturday


def _detect_ats_or_contact_method(job_url: str, events: List[dict]) -> dict:
    """
    Extract the Contact Person/Email, ATS Portal, Method of Contact, and Result
    from the application metadata and email timeline for DWS reporting.
    """
    url_low = (job_url or "").lower()
    portal = "Company Careers Portal"
    if "workable.com" in url_low:
        portal = "Workable ATS Portal"
    elif "smartrecruiters.com" in url_low:
        portal = "SmartRecruiters ATS Portal"
    elif "greenhouse.io" in url_low:
        portal = "Greenhouse ATS Portal"
    elif "lever.co" in url_low:
        portal = "Lever ATS Portal"
    elif "myworkdayjobs.com" in url_low or "workday" in url_low:
        portal = "Workday ATS Portal"
    elif "ashbyhq.com" in url_low:
        portal = "Ashby ATS Portal"
    elif "linkedin.com" in url_low:
        portal = "LinkedIn / Company Portal"

    contact_person = "Talent Acquisition / Recruiting Team"
    contact_email = ""
    has_direct_outreach = False
    confirmation_id = ""
    confirmation_subject = ""

    for ev in events:
        sender = (ev.get("sender") or "").strip()
        ev_type = (ev.get("type") or "").lower()
        cat = (ev.get("category") or "").lower()
        title = ev.get("title") or ""

        if ev_type == "outreach" and "sent update email" in title.lower():
            has_direct_outreach = True

        if sender and not _is_candidate_sender(sender):
            m = re.match(r"^([^<]+)<([^>]+)>$", sender)
            if m:
                s_name = m.group(1).strip().strip('"')
                s_email = m.group(2).strip()
            else:
                s_name = sender
                s_email = sender if "@" in sender else ""

            is_noreply = any(
                nr in s_email.lower()
                for nr in ("noreply", "no-reply", "jobs-noreply", "notification@smartrecruiters")
            )
            if not is_noreply and s_email:
                contact_person = s_name or "Recruiter"
                contact_email = s_email
            elif not contact_email and s_email:
                contact_email = s_email
                if s_name and s_name.lower() not in ("workable", "linkedin"):
                    contact_person = f"{s_name} (Online Portal)"

        if cat == "confirmation" and ev.get("message_id") and not confirmation_id:
            confirmation_id = ev.get("message_id", "")
            confirmation_subject = re.sub(r"^Application Confirmation Email:\s*", "", title)

    method = f"Online Application ({portal})"
    if has_direct_outreach:
        method += " + Direct Email to Recruiter"

    return {
        "portal": portal,
        "contact_person": contact_person,
        "contact_email": contact_email or "Online Portal Submission",
        "method_of_contact": method,
        "has_direct_outreach": has_direct_outreach,
        "confirmation_message_id": confirmation_id,
        "confirmation_subject": confirmation_subject,
    }


_GENERIC_ATS_OR_MAIL_DOMAINS = (
    "ashbyhq.com",
    "greenhouse-mail.io",
    "greenhouse.io",
    "workablemail.com",
    "workable.com",
    "linkedin.com",
    "lever.co",
    "rippling.com",
    "smartrecruiters.com",
    "gmail.com",
    "google.com",
    "applytojob.com",
    "paylocity.com",
    "paycor.com",
    "clinchtalent.com",
    "recruitee-inbox.com",
    "newtonsoftware.com",
    "icims.com",
    "myworkday.com",
    "bamboohr.com",
    "jazzhr.com",
)

_IGNORED_BODY_DOMAINS = _GENERIC_ATS_OR_MAIL_DOMAINS + (
    "calendly.com",
    "zoom.us",
    "goodtime.io",
    "gem.com",
    "mailchimp.com",
    "sendgrid.net",
    "mandrillapp.com",
    "facebook.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "youtube.com",
    "w3.org",
    "schema.org",
)


def _extract_role_from_events(events: List[dict]) -> str:
    """Extract a specific job title from email correspondence when the app record only says 'Application'."""
    for ev in events:
        if ev.get("type") not in ("email", "outreach"):
            continue
        text = "\n".join(filter(None, [ev.get("body", ""), ev.get("summary", "")]))
        if not text:
            continue
        found = _extract_role_from_body(text)
        if found and found.strip().lower() != "application":
            return found.strip()
    return ""


def _resolve_dws_web_address(job_url: str, company: str, events: List[dict]) -> Tuple[str, bool]:
    """Return (web_address, is_inferred) suitable for the work search portal Web Address field."""
    raw_url = (job_url or "").strip()
    if raw_url.startswith("http"):
        li = re.match(r"https?://(?:www\.)?linkedin\.com/(?:comm/)?jobs/view/(\d+)", raw_url, flags=re.I)
        if li:
            return f"https://www.linkedin.com/jobs/view/{li.group(1)}/", False
        return raw_url, False

    email_events = [ev for ev in events if ev.get("type") in ("email", "outreach")]
    for ev in email_events:
        body = ev.get("body") or ev.get("summary") or ""
        if not body:
            continue
        direct_url = _extract_job_url_from_email(ev.get("sender", ""), body, company)
        if direct_url:
            return direct_url, False

    for ev in email_events:
        body = ev.get("body") or ev.get("summary") or ""
        for cand in re.findall(r"https?://[^\s<>\"')]+", body):
            clean_cand = cand.rstrip(".,;)")
            try:
                parsed = urllib.parse.urlparse(clean_cand)
            except Exception:
                continue
            host_low = (parsed.netloc or "").lower()
            path_low = (parsed.path or "").lower()
            if not host_low:
                continue
            if any(host_low == d or host_low.endswith("." + d) for d in _IGNORED_BODY_DOMAINS):
                continue
            if any(bad in clean_cand.lower() for bad in ("unsubscribe", "optout", "tracking", "pixel")):
                continue
            if path_low.endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".css", ".js")):
                continue
            if "/careers" in path_low:
                return f"{parsed.scheme}://{parsed.netloc}{parsed.path}", True
            if "/about/" in path_low:
                return f"{parsed.scheme}://{parsed.netloc}/about/careers/", True
            return f"{parsed.scheme}://{parsed.netloc}", True

    for ev in email_events:
        sender = (ev.get("sender") or "").strip()
        if not sender or _is_candidate_sender(sender) or "@" not in sender:
            continue
        m = re.search(r"@([A-Za-z0-9.-]+)", sender)
        if not m:
            continue
        dom = m.group(1).lower()
        if any(dom == d or dom.endswith("." + d) for d in _GENERIC_ATS_OR_MAIL_DOMAINS):
            continue
        return f"https://{dom}", True

    co_slug = re.sub(r"[^a-z0-9]+", "", (company or "").lower())
    if co_slug:
        for ev in email_events:
            sender_low = (ev.get("sender") or "").lower()
            if "ashbyhq.com" in sender_low:
                return f"https://jobs.ashbyhq.com/{co_slug}", True
            if "greenhouse" in sender_low:
                return f"https://job-boards.greenhouse.io/{co_slug}", True
            if "workable" in sender_low:
                return f"https://apply.workable.com/{co_slug}", True
            if "lever.co" in sender_low:
                return f"https://jobs.lever.co/{co_slug}", True
            if "rippling.com" in sender_low:
                return f"https://ats.rippling.com/{co_slug}", True

    return "", False


def _map_utah_dws_form_fields(
    app: dict,
    role_resolved: str,
    applied_dt: Optional[datetime.date],
    contact_meta: dict,
    all_events: List[dict],
    web_addr: str,
    web_inferred: bool,
    ws_cfg: Optional[dict] = None,
) -> dict:
    """Map application metadata & timeline into structured state UI Work Search fields."""
    cfg = ws_cfg if isinstance(ws_cfg, dict) else get_work_search_config()
    methods = cfg.get("contact_methods") or STATE_WORK_SEARCH_PRESETS["generic"]["contact_methods"]
    results_map = cfg.get("result_labels") or STATE_WORK_SEARCH_PRESETS["generic"]["result_labels"]

    status_low = (app.get("status") or "Applied").strip().lower()
    contact_email = contact_meta.get("contact_email", "") or ""
    email_addr = contact_email if "@" in contact_email else ""
    is_noreply = any(
        nr in email_addr.lower()
        for nr in ("noreply", "no-reply", "jobs-noreply", "notification@smartrecruiters")
    )

    website_label = methods.get("website") or "Online Application (Company Website / ATS)"
    email_label = methods.get("email") or "Direct Email to Employer / Recruiter"
    other_method_label = methods.get("other") or "Other"

    if web_addr:
        dws_contact_method = website_label
    elif email_addr and not is_noreply:
        dws_contact_method = email_label
    else:
        dws_contact_method = website_label

    dws_contact_comment = ""
    if dws_contact_method == other_method_label and "requires text" in other_method_label.lower():
        dws_contact_comment = f"Submitted online application via {contact_meta.get('portal', 'Careers Portal')}"[:255]

    if status_low == "offer":
        dws_result = results_map.get("offer") or "Job Offered"
        dws_result_comment = "Job offer received from employer."
    elif status_low in ("interviewing", "recruiter screen"):
        dws_result = results_map.get("interview") or "Interviewing"
        dws_result_comment = "Application reviewed; invited to recruiter screen / interview stage."
    elif status_low == "on hold":
        had_interview = any(
            (r.get("status") or "").strip().lower() == "completed"
            for r in (app.get("interviews") or [])
        ) or any((ev.get("category") or "").strip().lower() == "interview" for ev in all_events)
        if had_interview:
            dws_result = results_map.get("interview") or "Interviewing"
            dws_result_comment = "Completed initial interview; employer placed next round on hold pending another candidate."
        else:
            dws_result = results_map.get("waiting") or "Still Waiting"
            dws_result_comment = "Application reviewed; employer notified hiring/scheduling is temporarily on hold."
    elif status_low == "rejected":
        rej_text = " ".join(
            f"{ev.get('title', '')} {ev.get('summary', '')} {ev.get('body', '')}"
            for ev in all_events
            if (ev.get("category") or "").lower() == "rejection" or "not moving forward" in (ev.get("title") or "").lower()
        ).lower()
        if any(
            phrase in rej_text
            for phrase in ("position has been filled", "role has been filled", "position is filled", "filled the role")
        ):
            dws_result = results_map.get("filled") or "Position Filled"
            dws_result_comment = "Employer notified that the position has been filled."
        else:
            dws_result = results_map.get("rejected") or "Closed / Not Selected"
            dws_result_comment = "Application reviewed by employer; notified not selected to move forward."
    else:
        dws_result = results_map.get("waiting") or "Still Waiting"
        dws_result_comment = (
            f"Online application submitted via {contact_meta.get('portal', 'Company Careers Portal')}; "
            "confirmation logged, awaiting employer response."
        )[:255]

    return {
        "dws_company_name": (app.get("company") or "").strip(),
        "dws_position": role_resolved,
        "dws_position_missing": role_resolved.strip().lower() in ("", "application"),
        "dws_contact_date": _format_mdy(applied_dt),
        "dws_contact_method": dws_contact_method,
        "dws_contact_method_is_website": dws_contact_method == website_label,
        "dws_contact_comment": dws_contact_comment,
        "dws_web_address": web_addr,
        "dws_web_address_inferred": web_inferred,
        "dws_email_address": email_addr,
        "dws_address": "",
        "dws_phone": "",
        "dws_fax": "",
        "dws_result": dws_result,
        "dws_result_comment": dws_result_comment[:255],
        "dws_result_comment_required": "requires text" in str(dws_result).lower(),
    }


def generate_unemployment_report(
    days: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    include_correspondence: bool = True,
) -> dict:
    """
    Generate a complete Unemployment Work Search & Correspondence Report for the given
    date window (either `days` back from today, or `start_date`..`end_date` inclusive).
    Includes applications whose `applied_date` OR activity/correspondence falls within
    the window.
    """
    today = datetime.date.today()

    if start_date or end_date:
        start_dt = _parse_date(start_date) or (today - datetime.timedelta(days=30))
        end_dt = _parse_date(end_date) or today
    elif days is not None and int(days) > 0:
        end_dt = today
        start_dt = today - datetime.timedelta(days=int(days) - 1)
    else:
        end_dt = today
        start_dt = datetime.date(2026, 1, 1)

    if start_dt > end_dt:
        start_dt, end_dt = end_dt, start_dt

    profile = load_profile() or {}
    candidate = profile.get("candidate", {})
    ws_cfg = get_work_search_config(profile)
    weekly_quota = int(ws_cfg.get("weekly_quota") or 3)
    agency_short = ws_cfg.get("agency_short") or "UI Work Search"
    prefix = get_candidate_file_prefix()
    tracker = load_tracker()
    apps = tracker.get("applications", [])

    report_entries: List[dict] = []
    weekly_buckets: Dict[str, dict] = {}
    draft_statuses = ("saved", "tailoring", "ready to apply", "archived")

    def _ensure_week_bucket(sun: datetime.date, sat: datetime.date) -> dict:
        wk_key = f"{sun.isoformat()} to {sat.isoformat()}"
        return weekly_buckets.setdefault(
            wk_key,
            {
                "week_key": wk_key,
                "sunday": sun.isoformat(),
                "saturday": sat.isoformat(),
                "sunday_mdy": _format_mdy(sun),
                "saturday_mdy": _format_mdy(sat),
                "label": f"UI Claim Week: Sun {sun.strftime('%b %d, %Y')} – Sat {sat.strftime('%b %d, %Y')}",
                "applications_submitted": 0,
                "followups_logged": 0,
                "required_minimum": weekly_quota,
                "companies": [],
                "followup_companies": [],
            },
        )

    if (end_dt - start_dt).days <= 13:
        cur_sun, cur_sat = _sunday_saturday_week(start_dt)
        while cur_sun <= end_dt:
            _ensure_week_bucket(cur_sun, cur_sat)
            cur_sun = cur_sun + datetime.timedelta(days=7)
            cur_sat = cur_sun + datetime.timedelta(days=6)

    for app in apps:
        slug = app.get("slug", "")
        status = (app.get("status") or "Applied").strip()
        status_low = status.lower()
        applied_str = (app.get("applied_date") or "").strip()
        applied_dt = _parse_date(applied_str)

        if not applied_dt and status_low in draft_statuses:
            continue

        all_events = load_timeline(slug)

        if not applied_dt and status_low not in draft_statuses:
            conf_dates = [
                _parse_date(ev.get("timestamp", ""))
                for ev in all_events
                if (ev.get("category") or "").lower() == "confirmation"
            ]
            valid_conf_dates = [d for d in conf_dates if d is not None]
            if valid_conf_dates:
                applied_dt = min(valid_conf_dates)
                applied_str = applied_dt.isoformat()

        events_in_range: List[dict] = []
        latest_ev_dt: Optional[datetime.date] = None
        for ev in all_events:
            ev_dt = _parse_date(ev.get("timestamp", ""))
            if ev_dt:
                if not latest_ev_dt or ev_dt > latest_ev_dt:
                    latest_ev_dt = ev_dt
                if start_dt <= ev_dt <= end_dt:
                    events_in_range.append(ev)

        applied_in_range = bool(applied_dt and start_dt <= applied_dt <= end_dt)

        if not applied_in_range and not events_in_range:
            continue

        raw_role = (app.get("role") or "").strip()
        role_resolved = raw_role
        if not role_resolved or role_resolved.lower() == "application":
            role_resolved = _extract_role_from_events(all_events) or raw_role or "Application"

        web_addr, web_inferred = _resolve_dws_web_address(
            app.get("job_url", ""), app.get("company", ""), all_events
        )
        contact_meta = _detect_ats_or_contact_method(web_addr or app.get("job_url", ""), all_events)
        dws_fields = _map_utah_dws_form_fields(
            app=app,
            role_resolved=role_resolved,
            applied_dt=applied_dt,
            contact_meta=contact_meta,
            all_events=all_events,
            web_addr=web_addr,
            web_inferred=web_inferred,
            ws_cfg=ws_cfg,
        )
        outreach = app.get("outreach_status") or {}

        if status.lower() == "interviewing":
            result_str = "Interview Stage / Scheduling in Progress"
        elif status.lower() == "recruiter screen":
            result_str = "Application Submitted — Recruiter Review"
        elif status.lower() == "offer":
            result_str = "Offer Received"
        elif status.lower() == "rejected":
            result_str = "Application Reviewed — Not Selected"
        else:
            result_str = "Application Submitted — Confirmation Received (Pending Employer Review)"
            if outreach.get("mode") == "sent":
                result_str = "Application + Tailored Resume Sent to Recruiter (Confirmation & Reply Logged)"

        email_events = [
            e
            for e in (all_events if include_correspondence else events_in_range)
            if e.get("type") in ("email", "outreach", "status_change")
        ]
        correspondence_log = []
        for ev in email_events:
            correspondence_log.append(
                {
                    "timestamp": (ev.get("timestamp") or "")[:16].replace("T", " "),
                    "type": ev.get("type", "email"),
                    "category": (ev.get("category") or "note").upper(),
                    "title": ev.get("title", ""),
                    "sender": ev.get("sender") or "System / Portal",
                    "summary": ev.get("summary", ""),
                    "body": ev.get("body", ""),
                    "gmail_url": ev.get("gmail_url", ""),
                    "message_id": ev.get("message_id", ""),
                }
            )

        activity_type_label = (
            "🆕 New Application Submitted"
            if applied_in_range
            else "🔄 Ongoing Activity / Correspondence in Range"
        )
        dws_website_or_email = web_addr or app.get("job_url") or contact_meta["contact_email"]

        entry = {
            "slug": slug,
            "date_applied": applied_str or "N/A",
            "date_applied_mdy": _format_mdy(applied_dt),
            "latest_activity_date": latest_ev_dt.isoformat() if latest_ev_dt else (applied_str or "N/A"),
            "latest_activity_mdy": _format_mdy(latest_ev_dt or applied_dt),
            "applied_in_range": applied_in_range,
            "activity_type_label": activity_type_label,
            "company": app.get("company", ""),
            "role": role_resolved,
            "location": app.get("location", "Remote (US)"),
            "salary_range": app.get("salary_range", ""),
            "job_url": app.get("job_url") or web_addr,
            "dws_website_or_email": dws_website_or_email,
            "dws_contact_type": "Online / Website" if (web_addr or app.get("job_url")) else "Email",
            "job_type": "Full-Time",
            "status": status,
            "fit_score": app.get("fit_score", 0),
            "contact_person": contact_meta["contact_person"],
            "contact_email": contact_meta["contact_email"],
            "portal": contact_meta["portal"],
            "method_of_contact": contact_meta["method_of_contact"],
            "result_of_contact": result_str,
            "confirmation_message_id": contact_meta["confirmation_message_id"],
            "confirmation_subject": contact_meta["confirmation_subject"],
            "outreach_label": outreach.get("label", ""),
            "drive_resume_url": app.get("drive_resume_url", ""),
            "drive_cover_letter_url": app.get("drive_cover_letter_url", ""),
            "resume_pdf_path": f"/files/applications/{slug}/exports/{prefix}_Resume.pdf",
            "cover_pdf_path": f"/files/applications/{slug}/exports/{prefix}_Cover_Letter.pdf",
            "email_count": len([e for e in all_events if e.get("type") in ("email", "outreach")]),
            "events_in_range_count": len(events_in_range),
            "correspondence": correspondence_log,
            **dws_fields,
        }
        report_entries.append(entry)

        # Group by Sunday-Saturday UI Benefit Claim Week within the report window
        if applied_in_range and applied_dt:
            sun, sat = _sunday_saturday_week(applied_dt)
            bucket = _ensure_week_bucket(sun, sat)
            bucket["applications_submitted"] += 1
            bucket["companies"].append(f"{entry['company']} ({entry['role']})")
        else:
            in_range_dates = [
                _parse_date(ev.get("timestamp", ""))
                for ev in events_in_range
            ]
            valid_in_range_dates = [d for d in in_range_dates if d is not None]
            latest_in_range_dt = max(valid_in_range_dates) if valid_in_range_dates else None
            sun, sat = _sunday_saturday_week(latest_in_range_dt or end_dt)
            bucket = _ensure_week_bucket(sun, sat)
            bucket["followups_logged"] += 1
            bucket["followup_companies"].append(f"{entry['company']} ({entry['role']})")

    report_entries.sort(
        key=lambda x: (
            x.get("applied_in_range", False),
            x.get("date_applied", ""),
            x.get("latest_activity_date", ""),
        ),
        reverse=True,
    )

    weekly_summary = sorted(weekly_buckets.values(), key=lambda x: x["sunday"], reverse=True)
    for w in weekly_summary:
        cnt = w["applications_submitted"]
        w["meets_weekly_target"] = cnt >= weekly_quota
        w["meets_utah_dws_target"] = cnt >= weekly_quota
        w["remaining_needed"] = max(0, weekly_quota - cnt)
        w["status_badge"] = (
            f"✅ Meets {agency_short} {weekly_quota}-Contact Minimum ({cnt}/{weekly_quota} New Applications)"
            if cnt >= weekly_quota
            else f"⚠️ {cnt}/{weekly_quota} New Contacts Logged ({weekly_quota - cnt} more needed by Saturday {w['saturday_mdy']})"
        )

    csv_text = _build_csv(report_entries, ws_cfg=ws_cfg)
    markdown_text = _build_markdown(
        candidate=candidate,
        start_dt=start_dt,
        end_dt=end_dt,
        entries=report_entries,
        weekly_summary=weekly_summary,
        include_correspondence=include_correspondence,
        ws_cfg=ws_cfg,
    )
    printable_html = _build_printable_html(
        candidate=candidate,
        start_dt=start_dt,
        end_dt=end_dt,
        entries=report_entries,
        weekly_summary=weekly_summary,
        include_correspondence=include_correspondence,
        ws_cfg=ws_cfg,
    )

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (REPORTS_DIR / "unemployment_work_search_report.csv").write_text(csv_text, encoding="utf-8")
    (REPORTS_DIR / "unemployment_work_search_report.md").write_text(markdown_text, encoding="utf-8")
    (REPORTS_DIR / "unemployment_work_search_report.html").write_text(printable_html, encoding="utf-8")

    return {
        "ok": True,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "candidate": candidate,
        "work_search_config": ws_cfg,
        "state_presets": STATE_WORK_SEARCH_PRESETS,
        "date_range": {
            "start_date": start_dt.isoformat(),
            "end_date": end_dt.isoformat(),
            "start_mdy": _format_mdy(start_dt),
            "end_mdy": _format_mdy(end_dt),
            "total_days": (end_dt - start_dt).days + 1,
        },
        "totals": {
            "total_jobs_in_report": len(report_entries),
            "new_applications_submitted": sum(1 for e in report_entries if e["applied_in_range"]),
            "followup_applications_in_range": sum(1 for e in report_entries if not e["applied_in_range"]),
            "total_correspondence_logged": sum(e["email_count"] for e in report_entries),
            "weekly_requirement": weekly_quota,
            "utah_dws_weekly_requirement": weekly_quota,
        },
        "weekly_summary": weekly_summary,
        "entries": report_entries,
        "csv": csv_text,
        "markdown": markdown_text,
        "printable_html": printable_html,
    }


def _build_csv(entries: List[dict], ws_cfg: Optional[dict] = None) -> str:
    cfg = ws_cfg if isinstance(ws_cfg, dict) else get_work_search_config()
    agency_short = cfg.get("agency_short") or "UI Work Search"
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Date of Contact (MM/DD/YYYY)",
            "Date of Contact (YYYY-MM-DD)",
            "Activity Type in Period",
            "Employer / Business Name",
            "Job Title / Position Applied For",
            "Job Type",
            "Location (City, State / Remote)",
            f"How Applied ({agency_short} Method)",
            "Website URL or Email Used",
            "Person Contacted / ATS Portal",
            "Contact Email Address",
            "Result of Contact / Current Status",
            f"{agency_short} Contact Method",
            f"{agency_short} Web Address",
            f"{agency_short} Result",
            f"{agency_short} Result Comment",
            "Confirmation Email Subject",
            "Gmail Message ID (Audit Proof)",
            "Total Emails Logged",
        ]
    )
    for e in entries:
        writer.writerow(
            [
                e["date_applied_mdy"],
                e["date_applied"],
                e["activity_type_label"],
                e["company"],
                e["role"],
                e["job_type"],
                e["location"],
                e["method_of_contact"],
                e["dws_website_or_email"],
                e["contact_person"],
                e["contact_email"],
                e["result_of_contact"],
                e.get("dws_contact_method", ""),
                e.get("dws_web_address", ""),
                e.get("dws_result", ""),
                e.get("dws_result_comment", ""),
                e["confirmation_subject"],
                e["confirmation_message_id"],
                e["email_count"],
            ]
        )
    return buf.getvalue()


def _build_markdown(
    candidate: dict,
    start_dt: datetime.date,
    end_dt: datetime.date,
    entries: List[dict],
    weekly_summary: List[dict],
    include_correspondence: bool,
    ws_cfg: Optional[dict] = None,
) -> str:
    cfg = ws_cfg if isinstance(ws_cfg, dict) else get_work_search_config()
    agency_short = cfg.get("agency_short") or "UI Work Search"
    portal_label = cfg.get("portal_label") or "State UI Portal"
    weekly_quota = int(cfg.get("weekly_quota") or 3)
    week_window = cfg.get("week_window_label") or "Sun–Sat"
    contact_line = " | ".join(
        p for p in (candidate.get("email", ""), candidate.get("phone", ""), candidate.get("location", "")) if p
    ) or "See profile settings"
    portal_note = f" (`{portal_label}`)" if portal_label else ""

    lines = [
        f"# Unemployment Insurance (UI) Work Search & Correspondence Audit Report — {agency_short}",
        "",
        f"- **Claimant:** {candidate.get('name', 'Candidate')}",
        f"- **Contact:** {contact_line}",
        f"- **Reporting Period:** `{_format_mdy(start_dt)}` (`{start_dt.isoformat()}`) through `{_format_mdy(end_dt)}` (`{end_dt.isoformat()}`) — {(end_dt - start_dt).days + 1} days",
        f"- **Generated On:** `{datetime.datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')}`",
        f"- **Total Job Contacts in Report:** **{len(entries)}** ({sum(1 for e in entries if e['applied_in_range'])} new applications submitted in range, {sum(1 for e in entries if not e['applied_in_range'])} prior applications with activity)",
        "",
        "---",
        "",
        f"## 1. Weekly Claim Compliance Summary ({week_window} UI Weeks)",
        f"> **{agency_short} Requirement{portal_note}:** Claimants must complete and document at least **{weekly_quota} new job contacts per benefit week** ({week_window}).",
        "",
    ]
    if weekly_summary:
        for w in weekly_summary:
            comp_text = ", ".join(w["companies"]) if w.get("companies") else "No new applications submitted yet"
            if w.get("followups_logged", 0) > 0 and w.get("followup_companies"):
                comp_text += f" | Follow-ups ({w['followups_logged']}): {', '.join(w['followup_companies'])}"
            lines.append(f"- **{w['label']}**: {w['status_badge']} — {comp_text}")
    else:
        lines.append("- No job contacts recorded in the selected date window.")

    lines.extend(
        [
            "",
            "---",
            "",
            f"## 2. Summary Work Search Log ({agency_short} Required Fields)",
            "",
            "| Date Applied | Employer / Business | Job Title Applied For | Location | How Applied / Method | Website / Contact Email | Person Contacted | Result of Contact |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )

    for e in entries:
        lines.append(
            f"| {e['date_applied_mdy']} (`{e['date_applied']}`) | **{e['company']}** | {e['role']} | {e['location']} | {e['method_of_contact']} | {e['dws_website_or_email']} | {e['contact_person']} ({e['contact_email']}) | {e['result_of_contact']} |"
        )

    lines.extend(["", "---", "", "## 3. Detailed Application & Correspondence Audit Trail", ""])

    for idx, e in enumerate(entries, 1):
        lines.extend(
            [
                f"### {idx}. {e['company']} — {e['role']} ({e['activity_type_label']})",
                f"- **Date of Contact / Application:** `{e['date_applied_mdy']}` (`{e['date_applied']}`)",
                f"- **Employer Website / Job URL:** {e['job_url']}",
                f"- **Location & Compensation:** {e['location']} | {e['salary_range'] or 'Full-Time Salaried'}",
                f"- **Method of Contact:** {e['method_of_contact']}",
                f"- **Person Contacted / Portal:** {e['contact_person']} (`{e['contact_email']}`)",
                f"- **Result of Contact:** {e['result_of_contact']}",
                f"- **Confirmation Email Proof:** `{e['confirmation_subject'] or 'Logged in Gmail'}` (Gmail Message ID: `{e['confirmation_message_id'] or 'N/A'}`)",
                f"- **Submitted / Tailored Documents:** [Google Doc Resume]({e['drive_resume_url']}) | [Google Doc Cover Letter]({e['drive_cover_letter_url']})",
                "",
            ]
        )
        if include_correspondence and e["correspondence"]:
            lines.append("#### Verifiable Correspondence & Activity Log:")
            for c in e["correspondence"]:
                lines.append(
                    f"- **`[{c['timestamp']}]` ({c['category']}) {c['title']}** — *From: {c['sender']}*"
                )
                if c.get("summary"):
                    lines.append(f"  > {c['summary']}")
            lines.append("")

    return "\n".join(lines)


def _build_printable_html(
    candidate: dict,
    start_dt: datetime.date,
    end_dt: datetime.date,
    entries: List[dict],
    weekly_summary: List[dict],
    include_correspondence: bool,
    ws_cfg: Optional[dict] = None,
) -> str:
    esc = html.escape
    cfg = ws_cfg if isinstance(ws_cfg, dict) else get_work_search_config()
    agency_short = cfg.get("agency_short") or "UI Work Search"
    week_window = cfg.get("week_window_label") or "Sun–Sat"
    cand_name = candidate.get("name", "Candidate")
    cand_loc = candidate.get("location", "")
    cand_contact = " | ".join(p for p in (candidate.get("email", ""), candidate.get("phone", "")) if p)
    gen_ts = datetime.datetime.now().astimezone().strftime("%B %d, %Y at %I:%M %p %Z")
    new_cnt = sum(1 for e in entries if e["applied_in_range"])
    fol_cnt = sum(1 for e in entries if not e["applied_in_range"])

    def _format_week_companies_html(w: dict) -> str:
        parts = [", ".join(w["companies"]) if w.get("companies") else "No new applications submitted yet"]
        if w.get("followups_logged", 0) > 0 and w.get("followup_companies"):
            parts.append(f"Follow-ups ({w['followups_logged']}): {', '.join(w['followup_companies'])}")
        return " · ".join(parts)

    weeks_html = "".join(
        f"""
        <div class="week-row">
          <div><strong>{esc(w['label'])}</strong><br/><span style="color:#475569;font-size:12px;">{esc(_format_week_companies_html(w))}</span></div>
          <div class="badge {'ok' if w.get('meets_weekly_target', w.get('meets_utah_dws_target')) else 'warn'}">{esc(w['status_badge'])}</div>
        </div>
        """
        for w in weekly_summary
    ) or "<p>No weekly records in selected range.</p>"

    rows_html = "".join(
        f"""
        <tr>
          <td><strong>{esc(e['date_applied_mdy'])}</strong><br/><span class="sub">{esc(e['date_applied'])}</span><br/><span class="tag">{esc('New App' if e['applied_in_range'] else 'Follow-Up')}</span></td>
          <td><strong>{esc(e['company'])}</strong><br/><span class="sub">{esc(e['location'])}</span></td>
          <td><strong>{esc(e['role'])}</strong><br/><span class="sub">{esc(e['job_type'])} • {esc(e['salary_range'] or 'Salaried')}</span></td>
          <td>{esc(e['method_of_contact'])}<br/><span class="sub">{esc(e['dws_website_or_email'])}</span></td>
          <td>{esc(e['contact_person'])}<br/><span class="sub">{esc(e['contact_email'])}</span></td>
          <td>{esc(e['result_of_contact'])}<br/><span class="sub">Msg ID: {esc(e['confirmation_message_id'] or 'Logged')} ({e['email_count']} emails)</span></td>
        </tr>
        """
        for e in entries
    )

    details_html = ""
    if include_correspondence:
        cards = []
        for idx, e in enumerate(entries, 1):
            corr_items = "".join(
                f"""
                <div class="corr-item">
                  <div class="corr-head">
                    <strong>[{esc(c['timestamp'])}] ({esc(c['category'])}) {esc(c['title'])}</strong>
                    <span>From: {esc(c['sender'])} {f"• Msg ID: {esc(c['message_id'])}" if c['message_id'] else ""}</span>
                  </div>
                  {f'<div class="corr-snippet">{esc(c["summary"])}</div>' if c.get("summary") else ""}
                </div>
                """
                for c in e["correspondence"]
            )
            cards.append(
                f"""
                <div class="audit-card">
                  <h3>{idx}. {esc(e['company'])} — {esc(e['role'])} <span class="sub">({esc(e['activity_type_label'])})</span></h3>
                  <div class="audit-meta">
                    <div><strong>Date Applied:</strong> {esc(e['date_applied_mdy'])} ({esc(e['date_applied'])})</div>
                    <div><strong>Location:</strong> {esc(e['location'])}</div>
                    <div><strong>Method:</strong> {esc(e['method_of_contact'])}</div>
                    <div><strong>Contact Person / Portal:</strong> {esc(e['contact_person'])} ({esc(e['contact_email'])})</div>
                    <div><strong>Job Posting URL:</strong> <a href="{esc(e['job_url'])}">{esc(e['job_url'])}</a></div>
                    <div><strong>Result / Status:</strong> {esc(e['result_of_contact'])}</div>
                    <div><strong>Confirmation Subject:</strong> {esc(e['confirmation_subject'] or 'N/A')} (Gmail ID: <code>{esc(e['confirmation_message_id'] or 'N/A')}</code>)</div>
                  </div>
                  <div class="corr-list">
                    <h4>Verifiable Email & Activity Audit Log ({len(e['correspondence'])} events):</h4>
                    {corr_items}
                  </div>
                </div>
                """
            )
        details_html = f"""
        <h2>3. Detailed Application & Email Correspondence Audit Trail</h2>
        {''.join(cards)}
        """

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Unemployment Work Search & Audit Report — {esc(cand_name)}</title>
  <style>
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      color: #0f172a;
      background: #ffffff;
      margin: 0;
      padding: 28px 36px;
      font-size: 13px;
      line-height: 1.45;
    }}
    .no-print {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      background: #0f172a;
      color: #f8fafc;
      padding: 12px 18px;
      border-radius: 8px;
      margin-bottom: 22px;
    }}
    .no-print button {{
      background: #2563eb;
      color: #fff;
      border: none;
      padding: 8px 16px;
      border-radius: 6px;
      font-weight: 700;
      cursor: pointer;
      font-size: 13px;
    }}
    h1 {{ font-size: 20px; margin: 0 0 6px 0; color: #0f172a; }}
    h2 {{ font-size: 15px; margin: 22px 0 10px 0; padding-bottom: 5px; border-bottom: 2px solid #cbd5e1; color: #1e293b; }}
    h3 {{ font-size: 14px; margin: 0 0 8px 0; color: #0f172a; }}
    h4 {{ font-size: 12.5px; margin: 10px 0 6px 0; color: #334155; }}
    .header-box {{
      border: 1px solid #cbd5e1;
      border-radius: 8px;
      padding: 14px 18px;
      background: #f8fafc;
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 12px;
    }}
    .week-row {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 10px 14px;
      border: 1px solid #e2e8f0;
      border-radius: 6px;
      margin-bottom: 8px;
      background: #f8fafc;
    }}
    .badge {{
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 11.5px;
      font-weight: 700;
    }}
    .badge.ok {{ background: #dcfce7; color: #166534; }}
    .badge.warn {{ background: #fef3c7; color: #92400e; }}
    table {{
      width: 100%;
      border-collapse: collapse;
      margin-top: 8px;
      font-size: 12px;
    }}
    th, td {{
      border: 1px solid #cbd5e1;
      padding: 8px 10px;
      text-align: left;
      vertical-align: top;
    }}
    th {{ background: #f1f5f9; font-weight: 700; color: #1e293b; }}
    .sub {{ color: #64748b; font-size: 11px; }}
    .tag {{
      display: inline-block;
      margin-top: 3px;
      padding: 1px 6px;
      border-radius: 4px;
      font-size: 10px;
      font-weight: 700;
      background: #e0f2fe;
      color: #0369a1;
    }}
    .audit-card {{
      border: 1px solid #cbd5e1;
      border-radius: 8px;
      padding: 14px 16px;
      margin-bottom: 14px;
      page-break-inside: avoid;
    }}
    .audit-meta {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 6px 16px;
      font-size: 12px;
      background: #f8fafc;
      padding: 10px 12px;
      border-radius: 6px;
      border: 1px solid #e2e8f0;
    }}
    .corr-item {{
      border-left: 3px solid #2563eb;
      padding: 6px 10px;
      margin-top: 6px;
      background: #f8fafc;
      font-size: 11.5px;
    }}
    .corr-head {{
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 6px;
    }}
    .corr-snippet {{
      color: #475569;
      margin-top: 3px;
      font-style: italic;
    }}
    @media print {{
      .no-print {{ display: none !important; }}
      body {{ padding: 0; }}
    }}
  </style>
</head>
<body>
  <div class="no-print">
    <div>
      <strong>Official Unemployment Insurance (UI) Work Search & Audit Report</strong>
      <span style="margin-left:10px;color:#94a3b8;font-size:12px;">Use your browser's Print dialog ("Save as PDF") to save an official PDF copy.</span>
    </div>
    <button onclick="window.print()">🖨️ Print / Save as PDF</button>
  </div>

  <div class="header-box">
    <div>
      <h1>Unemployment Insurance Work Search & Correspondence Log</h1>
      <div><strong>Claimant:</strong> {esc(cand_name)}</div>
      {f'<div><strong>Address / Location:</strong> {esc(cand_loc)}</div>' if cand_loc else ''}
      {f'<div><strong>Email & Phone:</strong> {esc(cand_contact)}</div>' if cand_contact else ''}
    </div>
    <div style="text-align:right;">
      <div><strong>Reporting Period:</strong> {esc(_format_mdy(start_dt))} – {esc(_format_mdy(end_dt))}</div>
      <div><strong>Total Employers in Report:</strong> {len(entries)} ({new_cnt} New Applications, {fol_cnt} Follow-Ups)</div>
      <div><strong>Total Verifiable Emails Logged:</strong> {sum(e['email_count'] for e in entries)}</div>
      <div class="sub" style="margin-top:4px;">Generated: {esc(gen_ts)}</div>
    </div>
  </div>

  <h2>1. Weekly Claim Compliance Summary ({esc(week_window)} {esc(agency_short)} Benefit Weeks)</h2>
  {weeks_html}

  <h2>2. Summary Work Search Log ({esc(agency_short)} Required Fields)</h2>
  <table>
    <thead>
      <tr>
        <th style="width:11%;">Date Applied</th>
        <th style="width:15%;">Employer / Location</th>
        <th style="width:18%;">Job Title / Type</th>
        <th style="width:20%;">Method & Website / URL</th>
        <th style="width:16%;">Person Contacted</th>
        <th style="width:20%;">Result & Verification Proof</th>
      </tr>
    </thead>
    <tbody>
      {rows_html}
    </tbody>
  </table>

  {details_html}
</body>
</html>"""
