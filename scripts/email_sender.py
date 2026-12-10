#!/usr/bin/env python3
"""
Outbound Email & Gmail Draft Manager for the Job Search Command Center.

Supports:
  1. Sending emails or creating Gmail Drafts with PDF Resume & Cover Letter
     attachments directly via the Google Apps Script Bridge (v3: `gmail_send` / `gmail_draft`).
  2. Generating 1-click Gmail Web Compose URLs (`https://mail.google.com/mail/?view=cm...`)
     with pre-filled To, Subject, Body, and live Google Docs links to the tailored
     Resume & Cover Letter.
  3. Logging all sent emails and created drafts into the application's timeline.
"""

from __future__ import annotations

import base64
import datetime
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

from build_docs import get_candidate_file_prefix
from gdrive_sync import get_webhook_url, load_profile
from job_manager import (
    APPS_DIR,
    add_timeline_event,
    load_application_record,
    load_timeline,
    load_tracker,
    now_iso,
    save_tracker,
)


def _format_candidate_signature(profile: Optional[dict] = None) -> tuple[str, str, str]:
    prof = profile if isinstance(profile, dict) else (load_profile() or {})
    cand = prof.get("candidate") if isinstance(prof.get("candidate"), dict) else {}
    name = str(cand.get("name") or "Candidate").strip()
    email = str(cand.get("email") or "").strip()
    phone = str(cand.get("phone") or "").strip()
    location = str(cand.get("location") or "").strip()
    linkedin = str(cand.get("linkedin") or "").strip()

    contact_parts = [p for p in (location, phone, email) if p]
    sig_lines = [name]
    if contact_parts:
        sig_lines.append(" | ".join(contact_parts))
    if linkedin:
        sig_lines.append(linkedin)
    return name, email, "\n".join(sig_lines)


def get_default_update_email(slug: str) -> dict:
    """
    Return the pre-populated To, Subject, Body, and recommended mode ('send' or 'draft')
    for following up on an application with the tailored Resume & Cover Letter.
    """
    rec = load_application_record(slug)
    company = rec.get("company", slug)
    role = rec.get("role", "Role")
    drive_resume = rec.get("drive_resume_url", "")
    drive_cover = rec.get("drive_cover_letter_url", "")
    matched_kws = [str(k).strip() for k in (rec.get("matched_keywords") or [])[:6] if str(k).strip()]
    kw_note = f" (including {', '.join(matched_kws)})" if matched_kws else ""

    cand_name, _, signature = _format_candidate_signature()

    links_block = ""
    if drive_resume or drive_cover:
        links_lines = ["\nGoogle Docs Links (in addition to the attached PDFs):"]
        if drive_resume:
            links_lines.append(f"  • Tailored Resume: {drive_resume}")
        if drive_cover:
            links_lines.append(f"  • Cover Letter: {drive_cover}")
        links_block = "\n".join(links_lines) + "\n"

    return {
        "to": "",
        "recipient_name": f"{company} Recruiting Team",
        "recommended_mode": "draft",
        "subject": f"Following up on {role} Application — {cand_name} ({company})",
        "body": (
            f"Hi {company} Recruiting Team,\n\n"
            f"I recently applied for the {role} position at {company} and wanted to share my tailored resume and cover letter (attached).\n"
            f"{links_block}\n"
            f"Because my background maps closely to your core requirements{kw_note}, I would welcome the opportunity to discuss how I can contribute to your team.\n\n"
            f"Best regards,\n"
            f"{signature}"
        ),
    }


def build_gmail_web_compose_url(to_email: str, subject: str, body: str) -> str:
    """Create a 1-click Gmail Web Compose URL pre-filled with To, Subject, and Body."""
    params = {
        "view": "cm",
        "fs": "1",
        "to": to_email or "",
        "su": subject or "",
        "body": body or "",
    }
    return "https://mail.google.com/mail/?" + urllib.parse.urlencode(params)


def _load_pdf_attachments(slug: str, attach_resume: bool = True, attach_cover_letter: bool = True) -> List[dict]:
    app_dir = APPS_DIR / slug / "exports"
    prefix = get_candidate_file_prefix()
    attachments: List[dict] = []
    if attach_resume:
        r_pdf = app_dir / f"{prefix}_Resume.pdf"
        if not r_pdf.exists() and app_dir.exists():
            matches = sorted(app_dir.glob("*_Resume.pdf"))
            if matches:
                r_pdf = matches[0]
        if r_pdf.exists():
            attachments.append(
                {
                    "filename": r_pdf.name,
                    "mimeType": "application/pdf",
                    "base64": base64.b64encode(r_pdf.read_bytes()).decode("ascii"),
                }
            )
    if attach_cover_letter:
        c_pdf = app_dir / f"{prefix}_Cover_Letter.pdf"
        if not c_pdf.exists() and app_dir.exists():
            matches = sorted(app_dir.glob("*_Cover_Letter.pdf"))
            if matches:
                c_pdf = matches[0]
        if c_pdf.exists():
            attachments.append(
                {
                    "filename": c_pdf.name,
                    "mimeType": "application/pdf",
                    "base64": base64.b64encode(c_pdf.read_bytes()).decode("ascii"),
                }
            )
    return attachments


def send_or_draft_application_email(
    slug: str,
    to_email: str,
    subject: str,
    body: str,
    mode: str = "draft",  # "send" or "draft"
    attach_resume: bool = True,
    attach_cover_letter: bool = True,
) -> dict:
    """
    Send an email or create a Gmail Draft with the application's tailored PDFs attached
    via the Google Apps Script Bridge (`gmail_send` or `gmail_draft`).
    Also returns a 1-click `gmail_compose_url` fallback if the Apps Script hasn't been
    updated to v3 yet.
    """
    webhook_url = get_webhook_url()
    action = "gmail_send" if mode == "send" else "gmail_draft"
    attachments = _load_pdf_attachments(slug, attach_resume=attach_resume, attach_cover_letter=attach_cover_letter)
    compose_url = build_gmail_web_compose_url(to_email, subject, body)
    cand_name, cand_email, _ = _format_candidate_signature()
    sender_str = f"{cand_name} <{cand_email}>" if cand_email else cand_name

    payload = {
        "action": action,
        "to": to_email.strip(),
        "subject": subject.strip(),
        "body": body,
        "senderName": cand_name,
        "attachments": attachments,
    }

    req = urllib.request.Request(
        webhook_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            res = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as e:
        return {
            "ok": False,
            "error": str(e),
            "gmail_compose_url": compose_url,
        }

    # Check if the deployed Apps Script is v3 (returns res.mode == "sent" or "draft")
    # vs v2 (where doPost always created a Google Doc and returned res.url without res.mode)
    if res.get("ok") and res.get("mode") in ("sent", "draft"):
        actual_mode = res["mode"]
        title_str = (
            f"Sent Update Email to {to_email}: {subject}"
            if actual_mode == "sent"
            else f"Created Gmail Draft ({to_email or 'Ready to address'}): {subject}"
        )
        gmail_link = res.get(
            "gmailUrl",
            "https://mail.google.com/mail/u/0/#sent" if actual_mode == "sent" else "https://mail.google.com/mail/u/0/#drafts",
        )
        add_timeline_event(
            slug=slug,
            event_type="outreach",
            category="recruiter",
            title=title_str,
            summary=f"Attached {res.get('attachmentCount', len(attachments))} PDF(s) (Tailored Resume & Cover Letter).",
            body=body,
            sender=sender_str,
            gmail_url=gmail_link,
        )
        outreach_info = {
            "mode": actual_mode,
            "to": to_email,
            "subject": subject,
            "timestamp": now_iso(),
            "gmail_url": gmail_link,
            "label": f"✅ V3 Update Sent ({to_email})" if actual_mode == "sent" else "📝 V3 Draft in Gmail",
        }
        tracker = load_tracker()
        for a in tracker.get("applications", []):
            if a.get("slug") == slug:
                a["outreach_status"] = outreach_info
                a.pop("pending_outreach", None)
        save_tracker(tracker)

        meta_path = APPS_DIR / slug / "meta.json"
        if meta_path.exists():
            try:
                m = json.loads(meta_path.read_text(encoding="utf-8"))
                m["outreach_status"] = outreach_info
                m.pop("pending_outreach", None)
                meta_path.write_text(json.dumps(m, indent=2), encoding="utf-8")
            except Exception:
                pass

        return {
            "ok": True,
            "mode": actual_mode,
            "bridge_version": "v3",
            "attachment_count": res.get("attachmentCount", len(attachments)),
            "gmail_url": gmail_link,
            "gmail_compose_url": compose_url,
            "outreach_status": outreach_info,
        }

    if not res.get("ok") and res.get("error"):
        return {
            "ok": False,
            "error": f"Apps Script error: {res.get('error')}",
            "gmail_compose_url": compose_url,
        }

    # If v2 is still active in script.google.com, save the prepared outreach draft locally
    # and return `needs_v3_bridge: True` + `gmail_compose_url` so the user can either
    # click the 1-click Gmail Compose link immediately OR paste GoogleDriveBridge.gs v3!
    tracker = load_tracker()
    for a in tracker.get("applications", []):
        if a.get("slug") == slug:
            a["pending_outreach"] = {
                "mode": mode,
                "to": to_email,
                "subject": subject,
                "body": body,
                "gmail_compose_url": compose_url,
            }
    save_tracker(tracker)

    return {
        "ok": False,
        "needs_v3_bridge": True,
        "error": (
            "Your Google Apps Script is currently on v2 (which only has Drive push in doPost). "
            "You can click 'Open in Gmail Compose' right now to send immediately, OR update "
            "scripts/GoogleDriveBridge.gs (v3) in script.google.com to enable automatic PDF attachment sending!"
        ),
        "gmail_compose_url": compose_url,
    }


def _detect_outreach_events(events: List[dict]) -> List[dict]:
    """Return timeline events representing outbound human outreach / follow-ups."""
    out: List[dict] = []
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        ev_type = str(ev.get("type") or "").lower()
        cat = str(ev.get("category") or "").lower()
        title = str(ev.get("title") or "").lower()
        if (
            ev_type in ("outreach", "email_sent", "followup")
            or cat == "outreach"
            or title.startswith("sent ")
            or "follow-up" in title
            or "linkedin outreach" in title
            or "update email" in title
        ):
            out.append(ev)
    return out


_STEALTH_COMPANY_NAMES = {
    "shared later",
    "confidential",
    "confidential company",
    "stealth",
    "stealth startup",
    "stealth mode",
    "undisclosed",
    "anonymous",
    "tbd",
    "not disclosed",
    "hidden",
    "private company",
}

_LEGAL_SUFFIX_RE = re.compile(
    r"(?:[\s,]+(?:inc\.?|llc|l\.l\.c\.?|ltd\.?|corp\.?|corporation|company|co\.?|holdings|group|lp|llp|plc))+$",
    re.IGNORECASE,
)


def _is_stealth_company(company: str) -> bool:
    norm = re.sub(r"[^a-z0-9\s]", " ", str(company or "").lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    return not norm or norm in _STEALTH_COMPANY_NAMES


def _clean_company_for_search(company: str) -> str:
    clean = re.sub(r'["“”]+', "", str(company or "")).strip()
    clean = re.sub(r"\s+", " ", clean)
    stripped = _LEGAL_SUFFIX_RE.sub("", clean).strip(" ,.-")
    return stripped or clean


def _track_hiring_manager_query(company: str, role: str, resume_track: str) -> str:
    """Return a targeted LinkedIn People Search URL for the likely Hiring Manager."""
    if _is_stealth_company(company):
        return ""
    clean_co = _clean_company_for_search(company)
    co_expr = f'"{clean_co}"' if " " in clean_co else clean_co
    role_low = str(role or "").lower()
    tr_low = str(resume_track or "").lower()

    if any(k in role_low for k in ("implementation", "solutions", "onboarding", "integrations", "customer success", "partner")) or "edtech" in tr_low:
        titles_q = '(Implementation OR Solutions OR Onboarding OR "Customer Success")'
    elif any(k in role_low for k in ("qa", "quality", "test", "release engineering")) or "qa-release" in tr_low:
        titles_q = '(QA OR Quality OR "VP of Engineering" OR "Engineering Manager")'
    elif "director-of-tech" in tr_low or ("director" in role_low and "it" in role_low):
        titles_q = '(CTO OR CIO OR "VP of Engineering" OR "VP of Technology" OR "Head of IT")'
    else:
        titles_q = '(SRE OR Infrastructure OR Platform OR DevOps OR "VP of Engineering")'

    kw = f"{co_expr} AND {titles_q}" if clean_co else titles_q
    return "https://www.linkedin.com/search/results/people/?" + urllib.parse.urlencode(
        {"keywords": kw, "origin": "GLOBAL_SEARCH_HEADER"},
        quote_via=urllib.parse.quote,
    )


def _truncate_linkedin_note(text: str, limit: int = 295) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= limit:
        return clean
    clipped = clean[: limit - 3].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{clipped}..."


def build_hiring_manager_outreach_kit(
    slug: str,
    app_rec: Optional[dict] = None,
    timeline_events: Optional[List[dict]] = None,
    today: Optional[datetime.date] = None,
) -> dict:
    """
    Build targeted LinkedIn Hiring Manager / Recruiter / Network search links,
    follow-up timing state, a <=295-char LinkedIn connect note, a concise InMail DM,
    and a punchy follow-up email grounded strictly in profile & application metadata.
    """
    rec = app_rec if isinstance(app_rec, dict) else load_application_record(slug)
    events = timeline_events if isinstance(timeline_events, list) else load_timeline(slug)
    cur_day = today or datetime.date.today()

    company = str(rec.get("company") or slug).strip()
    role = str(rec.get("role") or "Role").strip()
    status_low = str(rec.get("status") or "").strip().lower()
    resume_track = str(rec.get("resume_track") or "").strip()
    applied_date = str(rec.get("applied_date") or "").strip()
    fit_score = int(rec.get("fit_score") or 0)
    matched_kws = [str(k).strip() for k in (rec.get("matched_keywords") or [])[:4] if str(k).strip()]

    days_silent: Optional[int] = None
    if len(applied_date) == 10:
        try:
            days_silent = max(0, (cur_day - datetime.date.fromisoformat(applied_date)).days)
        except Exception:
            days_silent = None

    outreach_evs = _detect_outreach_events(events)
    followup_count = len(outreach_evs)
    last_outreach_date = ""
    days_since_outreach: Optional[int] = None
    for ev in outreach_evs:
        ts = str(ev.get("timestamp") or "")[:10]
        if len(ts) == 10 and ts > last_outreach_date:
            last_outreach_date = ts
    if last_outreach_date:
        try:
            days_since_outreach = max(0, (cur_day - datetime.date.fromisoformat(last_outreach_date)).days)
        except Exception:
            days_since_outreach = None

    needs_followup = False
    urgency = "none"
    if status_low != "applied":
        followup_stage = "inactive"
        stage_label = f"Status: {rec.get('status') or 'Active'}"
    elif followup_count >= 2 or (days_since_outreach is not None and days_since_outreach < 5):
        followup_stage = "recent"
        stage_label = f"Outreach logged ({last_outreach_date or 'recently'})"
    elif days_silent is None or days_silent < 5:
        followup_stage = "day0"
        stage_label = "Day 0–4: Best window to message Hiring Manager"
    elif days_silent < 14:
        followup_stage = "day7"
        needs_followup = True
        urgency = "high"
        stage_label = f"{days_silent}d silent — Send 1st Follow-Up"
    else:
        followup_stage = "day14"
        needs_followup = True
        urgency = "medium" if days_silent <= 21 else "low"
        stage_label = f"{days_silent}d silent — Final Bump"

    is_stealth = _is_stealth_company(company)
    clean_co = _clean_company_for_search(company)
    job_url = str(rec.get("job_url") or "").strip()
    if is_stealth:
        linkedin_hm_url = ""
        linkedin_recruiter_url = ""
        linkedin_people_url = ""
        linkedin_network_url = ""
        stealth_note = (
            f'"{company}" appears to be a stealth or confidential listing with no public company page on LinkedIn. '
            f"Open the original job posting to check for a listed hiring team or recruiter."
        )
    else:
        co_expr = f'"{clean_co}"' if " " in clean_co else clean_co
        linkedin_hm_url = _track_hiring_manager_query(company, role, resume_track)
        recruiter_kw = f'{co_expr} AND (Recruiter OR Recruiting OR "Talent Acquisition" OR People)' if clean_co else '(Recruiter OR "Talent Acquisition")'
        linkedin_recruiter_url = "https://www.linkedin.com/search/results/people/?" + urllib.parse.urlencode(
            {"keywords": recruiter_kw, "origin": "GLOBAL_SEARCH_HEADER"},
            quote_via=urllib.parse.quote,
        )
        linkedin_people_url = "https://www.linkedin.com/search/results/people/?" + urllib.parse.urlencode(
            {"keywords": clean_co or role, "origin": "GLOBAL_SEARCH_HEADER"},
            quote_via=urllib.parse.quote,
        )
        linkedin_network_url = "https://www.linkedin.com/search/results/people/?" + urllib.parse.urlencode(
            {"keywords": clean_co or role, "network": '["F","S"]', "origin": "FACETED_SEARCH"},
            quote_via=urllib.parse.quote,
        )
        stealth_note = ""

    cand_name, _, signature = _format_candidate_signature()
    kw_short = ", ".join(matched_kws[:2]) if matched_kws else "systems architecture & delivery"
    track_low = f"{resume_track} {role}".lower()
    if any(k in track_low for k in ("qa", "quality", "test", "release")):
        track_focus = "quality engineering, test automation, and release reliability"
    elif any(k in track_low for k in ("impl", "integrat", "solution", "edtech", "customer", "forward")):
        track_focus = "customer implementations, API integrations, and production reliability"
    elif any(k in track_low for k in ("director", "head", "vp")):
        track_focus = "technical leadership, platform operations, and cross-functional delivery"
    else:
        track_focus = "cloud operations, production reliability, and scalable automation"

    if followup_stage in ("day7", "day14"):
        raw_note = (
            f"Hi — I applied for the {role} role at {company} and wanted to connect. "
            f"My experience in {kw_short} aligns closely with the team's goals—would value a quick chat."
        )
        if len(raw_note) > 295:
            raw_note = f"Hi — I applied for {role} at {company}. Experience in {kw_short}—would love to connect."
    else:
        raw_note = (
            f"Hi — I just applied for the {role} role at {company}. "
            f"My background in {kw_short} maps closely to the role—would love to connect."
        )
        if len(raw_note) > 295:
            raw_note = f"Hi — just applied for {role} at {company}. Background in {kw_short}—would love to connect."
    linkedin_connect_note = _truncate_linkedin_note(raw_note, 295)

    kw_phrase = ", ".join(matched_kws[:4]) if matched_kws else track_focus
    linkedin_inmail = (
        f"Hi [Name],\n\n"
        f"I recently applied for the {role} opening at {company} and wanted to reach out directly. "
        f"My background focuses on {track_focus}, with hands-on work spanning {kw_phrase} and cross-team delivery.\n\n"
        f"If you are hiring or advising on the search, I would welcome 10 minutes to share how my background fits what {company} needs.\n\n"
        f"Best,\n{cand_name}"
    )

    fu_subject = f"Following up: {role} — {cand_name} ({company})"
    fu_body = (
        f"Hi [Hiring Manager / Recruiting Team],\n\n"
        f"I applied for the {role} role at {company}"
        + (f" on {applied_date}" if applied_date else "")
        + f" and wanted to follow up briefly given how closely the role aligns with my experience in {kw_phrase}.\n\n"
        f"With a strong focus on {track_focus}, I have consistently bridged technical execution, "
        f"reliable automation, and stakeholder delivery in fast-moving environments.\n\n"
        f"I would love to connect for a brief introductory conversation if the team is actively reviewing candidates.\n\n"
        f"Best regards,\n{signature}"
    )
    fu_gmail_url = build_gmail_web_compose_url("", fu_subject, fu_body)

    return {
        "slug": slug,
        "company": company,
        "role": role,
        "status": rec.get("status") or "",
        "applied_date": applied_date,
        "fit_score": fit_score,
        "resume_track": resume_track,
        "days_silent": days_silent,
        "followup_count": followup_count,
        "last_outreach_date": last_outreach_date,
        "days_since_outreach": days_since_outreach,
        "followup_stage": followup_stage,
        "needs_followup": needs_followup,
        "urgency": urgency,
        "stage_label": stage_label,
        "is_sweet_spot": days_silent is not None and 5 <= days_silent <= 21,
        "job_url": job_url,
        "search_company": clean_co,
        "is_stealth_company": is_stealth,
        "stealth_note": stealth_note,
        "linkedin_hm_url": linkedin_hm_url,
        "linkedin_recruiter_url": linkedin_recruiter_url,
        "linkedin_people_url": linkedin_people_url,
        "linkedin_network_url": linkedin_network_url,
        "linkedin_connect_note": linkedin_connect_note,
        "linkedin_connect_chars": len(linkedin_connect_note),
        "linkedin_inmail": linkedin_inmail,
        "followup_email": {
            "to": "",
            "subject": fu_subject,
            "body": fu_body,
            "gmail_compose_url": fu_gmail_url,
        },
    }


def get_followup_queue(
    apps: Optional[List[dict]] = None,
    min_days: int = 5,
    today: Optional[datetime.date] = None,
) -> List[dict]:
    """Return prioritized Applied applications needing human outreach / follow-up."""
    app_list = apps if isinstance(apps, list) else (load_tracker().get("applications") or [])
    cur_day = today or datetime.date.today()
    queue: List[dict] = []
    for a in app_list:
        if str(a.get("status") or "").strip().lower() != "applied":
            continue
        slug = str(a.get("slug") or "").strip()
        if not slug:
            continue
        kit = build_hiring_manager_outreach_kit(slug, app_rec=a, today=cur_day)
        ds = kit.get("days_silent")
        if ds is None or ds < min_days or not kit.get("needs_followup"):
            continue
        queue.append(kit)

    queue.sort(
        key=lambda item: (
            0 if 5 <= int(item.get("days_silent") or 0) <= 21 else 1,
            1 if item.get("is_stealth_company") else 0,
            -int(item.get("fit_score") or 0),
            int(item.get("days_silent") or 0),
        )
    )
    return queue


def log_outreach_touchpoint(
    slug: str,
    channel: str = "linkedin_connect",
    recipient: str = "",
    note: str = "",
) -> dict:
    """Log an outbound outreach touchpoint (LinkedIn DM, connect note, referral, or follow-up email)."""
    app_dir = APPS_DIR / slug
    if not app_dir.exists():
        return {"ok": False, "error": f"Application folder not found: {slug}"}

    channel_labels = {
        "linkedin_connect": "LinkedIn Connect Note",
        "linkedin_dm": "LinkedIn Hiring Manager / Recruiter DM",
        "email_followup": "Follow-Up Email",
        "referral": "Warm Referral Message",
    }
    ch_key = str(channel or "linkedin_connect").strip().lower()
    ch_label = channel_labels.get(ch_key, "Outreach Follow-Up")
    rec_clean = str(recipient or "").strip()
    title = f"Sent {ch_label}" + (f" to {rec_clean}" if rec_clean else "")
    summary = str(note or "").strip() or f"Logged {ch_label} from Command Center outreach kit."

    ev = add_timeline_event(
        slug=slug,
        event_type="outreach",
        category="outreach",
        title=title,
        summary=summary,
        sender="candidate",
    )

    outreach_info = {
        "mode": "sent",
        "channel": ch_key,
        "recipient": rec_clean,
        "timestamp": now_iso(),
        "label": f"Sent {ch_label}" + (f" ({rec_clean})" if rec_clean else ""),
    }
    tracker = load_tracker()
    for a in tracker.get("applications", []):
        if a.get("slug") == slug:
            a["outreach_status"] = outreach_info
            a["last_activity_at"] = now_iso()
            a.pop("pending_outreach", None)
    save_tracker(tracker)

    return {
        "ok": True,
        "event": ev,
        "outreach_status": outreach_info,
        "outreach_kit": build_hiring_manager_outreach_kit(slug),
    }
