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
import json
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
