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
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
import email.utils
import html
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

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

_GENERIC_SECOND_WORDS = {
    "innovations", "systems", "technologies", "technology", "solutions", "software",
    "digital", "labs", "health", "services", "financial", "mortgage", "education",
    "networks", "media", "analytics", "consulting", "partners", "ventures",
    "interactive", "studios", "global", "platform",
}

_ATS_JOB_HOST_SUFFIXES = (
    "linkedin.com", "greenhouse.io", "ashbyhq.com", "lever.co", "workable.com",
    "workablemail.com", "rippling.com", "smartrecruiters.com", "bamboohr.com",
    "myworkdayjobs.com", "jobicy.com", "edtechjobs.io", "applytojob.com",
    "careerpuck.com", "recruitingbypaycor.com", "remotive.com", "theladders.com",
    "ziprecruiter.com", "indeed.com", "playlist.com", "recruitee-inbox.com",
    "newtonsoftware.com", "jazzhr.com", "icims.com", "jobvite.com", "taleo.net",
    "successfactors.com",
)

_FREEMAIL_DOMAINS = {
    "gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "proton.me", "protonmail.com",
}

_EXCLUDED_LI_SLUGS = {
    "linkedin", "greenhouse", "greenhouse-inc", "ashby", "ashbyhq", "lever",
    "workable", "rippling", "smartrecruiters", "bamboohr", "workday", "jobicy",
    "edtechjobs", "indeed", "glassdoor", "hubspot", "salesforce", "aws",
    "amazon-web-services", "google", "microsoft", "twitter", "x", "meta",
    "facebook", "youtube", "instagram", "apple", "stripe", "webflow",
    "wordpress", "wix", "squarespace", "shopify", "sentry", "datadog",
    "cloudflare", "recruitee", "paycor", "jazzhr",
}

_JD_STOPWORDS = {
    "about", "across", "after", "along", "already", "also", "always", "another",
    "apply", "around", "because", "before", "being", "believe", "below", "between",
    "build", "building", "business", "candidate", "candidates", "career", "careers",
    "change", "close", "colleagues", "company", "compare", "complex", "contact",
    "context", "coordinating", "could", "create", "cross", "customer", "customers",
    "data", "deliver", "delivery", "demonstrate", "design", "develop", "developer",
    "different", "directly", "driven", "driving", "during", "email", "employ",
    "employment", "engineer", "engineering", "enough", "ensure", "environment",
    "every", "experience", "experienced", "fast", "features", "first", "follow",
    "foundational", "full", "future", "gaps", "getting", "going", "great",
    "growth", "help", "helping", "high", "home", "hours", "however", "ideal",
    "impact", "improve", "include", "including", "industry", "infrastructure",
    "inside", "integrate", "integration", "integrations", "internal", "join",
    "joining", "just", "keep", "keeping", "knowledge", "lead", "leading", "learn",
    "level", "like", "linked", "location", "looking", "love", "make", "making",
    "manage", "manager", "manual", "many", "market", "more", "most", "much", "need",
    "needed", "needs", "next", "office", "often", "open", "opportunity", "other",
    "others", "over", "overview", "owned", "owner", "own", "owning", "part",
    "partner", "partners", "partnerships", "people", "person", "platform", "please",
    "plus", "position", "post", "posting", "powering", "prior", "problem", "process",
    "product", "products", "provide", "quality", "quick", "quickly", "rather",
    "real", "really", "related", "reliable", "reliability", "remote", "required",
    "requirements", "resource", "responsibilities", "results", "review", "role",
    "roles", "salary", "same", "scale", "search", "section", "security", "share",
    "should", "side", "since", "skills", "small", "software", "some", "someone",
    "something", "specialist", "stack", "stage", "startup", "steps", "strong",
    "support", "supporting", "system", "systems", "take", "taking", "talk",
    "talking", "team", "teams", "technical", "technology", "testing", "their",
    "them", "then", "there", "these", "they", "thing", "things", "think", "this",
    "those", "through", "time", "together", "tools", "trusted", "under",
    "understand", "united", "until", "upon", "used", "user", "users", "using",
    "value", "values", "very", "want", "wanted", "well", "what", "when", "where",
    "which", "while", "will", "with", "within", "without", "work", "worked",
    "working", "workflows", "world", "would", "years", "your", "yourself",
}


def _http_get_text(url: str, timeout: int = 6) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(350000).decode("utf-8", errors="ignore")


def _extract_human_contacts_from_timeline(
    events: Optional[List[dict]],
    candidate_email: str = "",
) -> List[dict]:
    """Extract deduplicated real human sender names & emails from timeline events."""
    contacts: List[dict] = []
    seen_emails = set()
    cand_low = str(candidate_email or "").strip().lower()
    ignored_local_tokens = (
        "no-reply", "noreply", "do-not-reply", "donotreply",
        "notification", "jobs-noreply", "mailer-daemon", "bounce", "reply_ok",
    )
    ignored_domains = _ATS_JOB_HOST_SUFFIXES

    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        raw_sender = str(ev.get("sender") or "").strip()
        if not raw_sender or "@" not in raw_sender:
            continue
        parsed_name, parsed_addr = email.utils.parseaddr(raw_sender)
        addr = str(parsed_addr or "").strip().lower()
        if not addr or "@" not in addr:
            m_addr = re.search(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})", raw_sender)
            addr = m_addr.group(1).lower() if m_addr else ""
        if not addr or "@" not in addr:
            continue
        if cand_low and addr == cand_low:
            continue
        local_part, domain = addr.rsplit("@", 1)
        if any(tok in local_part for tok in ignored_local_tokens):
            continue
        if any(domain == d or domain.endswith("." + d) for d in ignored_domains):
            continue
        if addr in seen_emails:
            continue
        seen_emails.add(addr)

        clean_name = re.sub(r'["<>]+', "", parsed_name or "").strip()
        clean_name = re.sub(r"\s+", " ", clean_name)
        first_name = ""
        if clean_name:
            first_tok = clean_name.split()[0]
            if first_tok.isalpha() and first_tok.lower() not in (
                "human", "hr", "talent", "recruiting", "recruitment", "careers", "team", "hiring", "people", "admin",
            ):
                first_name = first_tok.capitalize() if first_tok.isupper() else first_tok

        contacts.append(
            {
                "name": clean_name or addr,
                "first_name": first_name,
                "email": addr,
                "source": "gmail",
            }
        )
    return contacts


def _is_stealth_company(company: str) -> bool:
    norm = re.sub(r"[^a-z0-9\s]", " ", str(company or "").lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    return not norm or norm in _STEALTH_COMPANY_NAMES


def _clean_company_for_search(company: str) -> str:
    clean = re.sub(r'["“”]+', "", str(company or "")).strip()
    clean = re.sub(r"\s+", " ", clean)
    stripped = _LEGAL_SUFFIX_RE.sub("", clean).strip(" ,.-")
    return stripped or clean


def _host_is_ats_or_board(host: str) -> bool:
    h = str(host or "").lower().removeprefix("www.")
    if not h:
        return True
    return any(h == d or h.endswith("." + d) for d in _ATS_JOB_HOST_SUFFIXES)


def _extract_ats_org_hint(job_url: str) -> str:
    raw = str(job_url or "").strip()
    if not raw.startswith("http"):
        return ""
    try:
        p = urllib.parse.urlparse(raw)
    except Exception:
        return ""
    host = p.netloc.lower()
    parts = [seg for seg in p.path.split("/") if seg]
    if not parts:
        return ""
    if "careerpuck.com" in host and len(parts) >= 2 and parts[0].lower() == "job-board":
        tok = parts[1]
    elif "smartrecruiters.com" in host and len(parts) >= 2 and parts[0].lower() == "my-applications":
        tok = parts[1]
    elif any(
        d in host
        for d in (
            "ashbyhq.com", "greenhouse.io", "lever.co", "workable.com", "rippling.com", "smartrecruiters.com",
        )
    ):
        tok = parts[0]
    else:
        return ""
    if tok.lower() in ("j", "jobs", "search", "my-applications", "job-board"):
        return ""
    return tok.strip()


def _extract_distinctive_jd_keywords(jd_text: str, company: str, limit: int = 10) -> List[str]:
    if not jd_text:
        return []
    comp_tokens = set(re.findall(r"[a-z0-9]+", (company or "").lower()))
    counts: Dict[str, int] = {}
    for w in re.findall(r"\b[a-zA-Z][a-zA-Z0-9]{3,}\b", jd_text):
        low = w.lower()
        if low in _JD_STOPWORDS or low in comp_tokens:
            continue
        counts[low] = counts.get(low, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))
    return [k for k, _ in ranked[:limit]]


def _extract_linkedin_company_from_html(html_text: str, company: str = "") -> str:
    if not html_text:
        return ""
    norm_co = re.sub(r"[^a-z0-9]", "", _clean_company_for_search(company).lower())
    pattern = re.compile(
        r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/company/([A-Za-z0-9._%-]+)",
        re.IGNORECASE,
    )
    candidates: List[str] = []
    seen = set()
    for m in pattern.finditer(html.unescape(html_text)):
        raw_slug = urllib.parse.unquote(m.group(1)).split("?")[0].split("#")[0].split("/")[0].strip().rstrip(".,;")
        low = raw_slug.lower()
        if not raw_slug or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,100}", raw_slug):
            continue
        if low in _EXCLUDED_LI_SLUGS and low != norm_co:
            continue
        if low not in seen:
            seen.add(low)
            candidates.append(f"https://www.linkedin.com/company/{raw_slug}")
    if not candidates:
        return ""
    if norm_co:
        for url in candidates:
            slug_part = re.sub(r"[^a-z0-9]", "", url.rsplit("/", 1)[-1].lower())
            if norm_co in slug_part or slug_part in norm_co:
                return url
        first_tok = next((w.lower() for w in re.findall(r"[a-zA-Z0-9]+", _clean_company_for_search(company)) if len(w) >= 4), "")
        if first_tok:
            for url in candidates:
                slug_part = re.sub(r"[^a-z0-9]", "", url.rsplit("/", 1)[-1].lower())
                if first_tok in slug_part:
                    return url
    return candidates[0]


def _extract_public_emails_from_html(html_text: str, domain: str = "") -> List[str]:
    if not html_text:
        return []
    prefixes = ("careers", "jobs", "talent", "recruiting", "recruitment", "people", "hr", "hello", "team")
    found: List[str] = []
    seen = set()
    dom_low = str(domain or "").lower().removeprefix("www.")
    for m in re.finditer(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b", html.unescape(html_text)):
        addr = m.group(1).lower()
        local, host = addr.rsplit("@", 1)
        if not any(local == p or local.startswith(p + "+") for p in prefixes):
            continue
        if dom_low and host != dom_low and not host.endswith("." + dom_low):
            continue
        if addr not in seen:
            seen.add(addr)
            found.append(addr)
    return found[:5]


def _homepage_matches_company(
    html_text: str,
    company: str,
    jd_keywords: List[str],
    require_jd_overlap: bool = False,
) -> bool:
    if not html_text:
        return False
    m_title = re.search(r"(?is)<title[^>]*>(.*?)</title>", html_text)
    title = html.unescape(re.sub(r"<[^>]+>", " ", m_title.group(1))) if m_title else ""
    body_txt = html.unescape(re.sub(r"<[^>]+>", " ", html_text))[:12000]
    combined_low = f"{title} {body_txt}".lower()
    clean_co = _clean_company_for_search(company).lower()
    words = [w for w in re.findall(r"[a-z0-9]+", clean_co) if len(w) >= 3]
    if not words:
        return False
    brand_match = clean_co in combined_low or all(w in combined_low for w in words[:2])
    if not brand_match and len(words[0]) >= 4:
        brand_match = words[0] in title.lower()
    if not brand_match:
        return False
    if not require_jd_overlap or not jd_keywords:
        return True
    overlap = sum(1 for kw in jd_keywords if kw in combined_low)
    return overlap >= 1


def _extract_ddg_links(page_html: str) -> List[str]:
    if not page_html:
        return []
    out: List[str] = []
    for raw_href in re.findall(r'<a[^>]+href=["\']([^"\']+)["\']', page_html, re.IGNORECASE):
        href = html.unescape(raw_href)
        if "uddg=" in href:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            href = qs.get("uddg", [href])[0]
        if href.startswith("http"):
            out.append(href)
    return out


def _pick_hm_keyword(role: str, resume_track: str) -> str:
    role_low = str(role or "").lower()
    tr_low = str(resume_track or "").lower()
    if "partner" in role_low:
        return "partnerships"
    if "customer success" in role_low:
        return "customer"
    if "implementation" in role_low or "onboarding" in role_low:
        return "implementation"
    if "solutions" in role_low:
        return "solutions"
    if any(k in role_low for k in ("qa", "quality", "test", "validation", "release")) or "qa-release" in tr_low:
        return "quality"
    if "director-of-tech" in tr_low or ("director" in role_low and "it" in role_low):
        return "technology"
    return "engineering"


def resolve_company_outreach_profile(
    slug: str,
    persist: bool = True,
    use_network: bool = True,
    app_rec: Optional[dict] = None,
    force: bool = False,
) -> dict:
    """Resolve official domain, website, LinkedIn company page, and public outreach contacts."""
    rec = app_rec if isinstance(app_rec, dict) else load_application_record(slug)
    if not rec:
        return {"ok": False, "error": f"Application not found: {slug}"}

    company = str(rec.get("company") or slug).strip()
    role = str(rec.get("role") or "Role").strip()
    job_url = str(rec.get("job_url") or "").strip()
    if _is_stealth_company(company):
        kit = build_hiring_manager_outreach_kit(slug, app_rec=rec)
        return {
            "ok": True,
            "is_stealth_company": True,
            "company_domain": "",
            "company_website": "",
            "linkedin_company_url": "",
            "public_outreach_emails": [],
            "outreach_kit": kit,
        }

    events = load_timeline(slug)
    cand_prof = (load_profile() or {}).get("candidate") or {}
    cand_email = str(cand_prof.get("email") or "").strip()
    human_contacts = _extract_human_contacts_from_timeline(events, candidate_email=cand_email)

    app_dir = APPS_DIR / slug
    jd_path = app_dir / "job-description.md"
    cr_path = app_dir / "company-research.md"
    jd_text = jd_path.read_text(encoding="utf-8", errors="replace") if jd_path.exists() else ""
    cr_text = cr_path.read_text(encoding="utf-8", errors="replace") if cr_path.exists() else ""

    company_website = "" if force else str(rec.get("company_website") or "").strip()
    company_domain = "" if force else str(rec.get("company_domain") or "").strip().lower()
    linkedin_company_url = "" if force else str(rec.get("linkedin_company_url") or "").strip()
    public_emails: List[str] = (
        []
        if force
        else [str(e).strip().lower() for e in (rec.get("public_outreach_emails") or []) if str(e).strip()]
    )

    # 1. Local signals: non-freemail sender domains, direct non-ATS job_url host, company-research website
    for hc in human_contacts:
        addr = hc.get("email") or ""
        if "@" in addr:
            dom = addr.rsplit("@", 1)[1].lower().removeprefix("www.")
            if dom and dom not in _FREEMAIL_DOMAINS and not _host_is_ats_or_board(dom):
                company_domain = company_domain or dom
                if not company_website:
                    company_website = f"https://{dom}"
                break

    if not company_website and job_url.startswith("http"):
        host = urllib.parse.urlparse(job_url).netloc.lower()
        if host and not _host_is_ats_or_board(host):
            company_website = f"https://{host}"
            company_domain = company_domain or host.removeprefix("www.")

    if not company_website and cr_text:
        m_web = re.search(r"\*\*Official Website:\*\*\s*(https?://\S+)", cr_text)
        if m_web:
            cand_w = m_web.group(1).strip().rstrip(".,)")
            host = urllib.parse.urlparse(cand_w).netloc.lower()
            if host and not _host_is_ats_or_board(host):
                company_website = f"https://{host}"
                company_domain = company_domain or host.removeprefix("www.")

    if not linkedin_company_url and cr_text:
        linkedin_company_url = _extract_linkedin_company_from_html(cr_text, company=company)

    # 2. Network resolution if website/LinkedIn company page not yet complete
    clean_co = _clean_company_for_search(company)
    jd_keywords = _extract_distinctive_jd_keywords(jd_text, company, limit=10)
    ats_tok = _extract_ats_org_hint(job_url)

    if use_network and (not company_website or not linkedin_company_url):
        brand_candidates: List[Tuple[str, bool]] = []
        seen_cands = set()

        def _add_cand(tok: str, req_jd: bool) -> None:
            t = re.sub(r"[^a-z0-9]", "", tok.lower())
            if t and len(t) >= 3 and t not in seen_cands:
                seen_cands.add(t)
                brand_candidates.append((t, req_jd))

        words = [w for w in re.findall(r"[a-zA-Z0-9]+", clean_co) if w]
        compact = "".join(words).lower()
        is_single_word = len(words) == 1
        _add_cand(compact, is_single_word and len(compact) <= 7)
        if ats_tok and ats_tok.lower() != compact:
            _add_cand(ats_tok, False)
        if len(words) >= 2 and words[1].lower() in _GENERIC_SECOND_WORDS:
            first_low = words[0].lower()
            if re.search(rf"\b{re.escape(words[0])}\b", jd_text, flags=re.IGNORECASE) or not jd_text:
                _add_cand(first_low, bool(jd_keywords))

        fetched_pages: List[str] = []
        if company_website:
            try:
                page = _http_get_text(company_website, timeout=6)
                if page:
                    fetched_pages.append(page)
                    found_li = _extract_linkedin_company_from_html(page, company=company)
                    if found_li and not linkedin_company_url:
                        linkedin_company_url = found_li
                    for em in _extract_public_emails_from_html(page, domain=company_domain):
                        if em not in public_emails:
                            public_emails.append(em)
            except Exception:
                pass

        if not company_website:
            probe_urls: List[Tuple[str, bool]] = []
            for cand, req_jd in brand_candidates:
                probe_urls.append((f"https://{cand}.com", req_jd))
                probe_urls.append((f"https://www.{cand}.com", req_jd))
            for cand, req_jd in brand_candidates:
                probe_urls.append((f"https://{cand}.io", req_jd))
                probe_urls.append((f"https://{cand}.ai", req_jd))

            for purl, req_jd in probe_urls[:10]:
                try:
                    page = _http_get_text(purl, timeout=5)
                except Exception:
                    continue
                if _homepage_matches_company(page, company, jd_keywords, require_jd_overlap=req_jd):
                    parsed = urllib.parse.urlparse(purl)
                    company_website = f"{parsed.scheme}://{parsed.netloc}"
                    company_domain = company_domain or parsed.netloc.lower().removeprefix("www.")
                    fetched_pages.append(page)
                    found_li = _extract_linkedin_company_from_html(page, company=company)
                    if found_li and not linkedin_company_url:
                        linkedin_company_url = found_li
                    for em in _extract_public_emails_from_html(page, domain=company_domain):
                        if em not in public_emails:
                            public_emails.append(em)
                    break

        jd_hint = " ".join(jd_keywords[:2])
        if not company_website and clean_co:
            try:
                q_web = urllib.parse.quote(f'"{clean_co}" {jd_hint} official website')
                ddg_html = _http_get_text(f"https://html.duckduckgo.com/html/?q={q_web}", timeout=7)
                for link in _extract_ddg_links(ddg_html):
                    p = urllib.parse.urlparse(link)
                    host = p.netloc.lower()
                    if not host or _host_is_ats_or_board(host):
                        continue
                    if any(b in host for b in ("wikipedia.org", "crunchbase.com", "g2.com", "pitchbook.com", "tracxn.com")):
                        continue
                    try:
                        site_url = f"{p.scheme}://{host}"
                        page = _http_get_text(site_url, timeout=5)
                        if _homepage_matches_company(page, company, jd_keywords, require_jd_overlap=bool(jd_keywords)):
                            company_website = site_url
                            company_domain = company_domain or host.removeprefix("www.")
                            fetched_pages.append(page)
                            if not linkedin_company_url:
                                linkedin_company_url = _extract_linkedin_company_from_html(page, company=company)
                            for em in _extract_public_emails_from_html(page, domain=company_domain):
                                if em not in public_emails:
                                    public_emails.append(em)
                            break
                    except Exception:
                        continue
            except Exception:
                pass

        # Check /about or /contact on confirmed site if LinkedIn still missing
        if company_website and not linkedin_company_url:
            for sub in ("/about", "/contact", "/company", "/careers"):
                try:
                    sub_html = _http_get_text(company_website.rstrip("/") + sub, timeout=4)
                    found_li = _extract_linkedin_company_from_html(sub_html, company=company)
                    if found_li:
                        linkedin_company_url = found_li
                        for em in _extract_public_emails_from_html(sub_html, domain=company_domain):
                            if em not in public_emails:
                                public_emails.append(em)
                        break
                    for em in _extract_public_emails_from_html(sub_html, domain=company_domain):
                        if em not in public_emails:
                            public_emails.append(em)
                except Exception:
                    continue

        # Fallback DDG query specifically targeting linkedin.com/company
        if not linkedin_company_url and clean_co:
            try:
                q_li = urllib.parse.quote(f'"{clean_co}" {jd_hint} site:linkedin.com/company')
                ddg_li = _http_get_text(f"https://html.duckduckgo.com/html/?q={q_li}", timeout=7)
                linkedin_company_url = _extract_linkedin_company_from_html(ddg_li, company=company)
                if not linkedin_company_url and words and words[0].lower() != clean_co.lower():
                    q_li2 = urllib.parse.quote(f'"{words[0]}" {jd_hint} site:linkedin.com/company')
                    ddg_li2 = _http_get_text(f"https://html.duckduckgo.com/html/?q={q_li2}", timeout=7)
                    linkedin_company_url = _extract_linkedin_company_from_html(ddg_li2, company=words[0])
            except Exception:
                pass

    resolved_fields = {
        "company_domain": company_domain,
        "company_website": company_website,
        "linkedin_company_url": linkedin_company_url,
        "public_outreach_emails": public_emails,
        "outreach_resolved_at": now_iso(),
    }

    updated_rec = dict(rec)
    updated_rec.update(resolved_fields)

    if persist and any((company_domain, company_website, linkedin_company_url, public_emails)):
        tracker = load_tracker()
        changed = False
        for a in tracker.get("applications", []):
            if a.get("slug") == slug:
                a.update(resolved_fields)
                changed = True
                break
        if changed:
            save_tracker(tracker)

    kit = build_hiring_manager_outreach_kit(slug, app_rec=updated_rec, timeline_events=events)
    return {
        "ok": True,
        "slug": slug,
        "is_stealth_company": False,
        "company_domain": company_domain,
        "company_website": company_website,
        "linkedin_company_url": linkedin_company_url,
        "public_outreach_emails": public_emails,
        "outreach_kit": kit,
    }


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

    cand_name, cand_email, signature = _format_candidate_signature()
    known_contacts = _extract_human_contacts_from_timeline(events, candidate_email=cand_email)
    public_outreach_emails = [
        str(e).strip().lower() for e in (rec.get("public_outreach_emails") or []) if str(e).strip()
    ]
    company_website = str(rec.get("company_website") or "").strip()
    company_domain = str(rec.get("company_domain") or "").strip().lower()
    if not company_domain:
        for hc in known_contacts:
            addr = hc.get("email") or ""
            if "@" in addr:
                dom = addr.rsplit("@", 1)[1].lower().removeprefix("www.")
                if dom and dom not in _FREEMAIL_DOMAINS and not _host_is_ats_or_board(dom):
                    company_domain = dom
                    break
        if not company_domain and company_website.startswith("http"):
            company_domain = urllib.parse.urlparse(company_website).netloc.lower().removeprefix("www.")
        elif not company_domain and str(rec.get("job_url") or "").startswith("http"):
            j_host = urllib.parse.urlparse(str(rec.get("job_url"))).netloc.lower()
            if j_host and not _host_is_ats_or_board(j_host):
                company_domain = j_host.removeprefix("www.")
                company_website = company_website or f"https://{j_host}"

    linkedin_company_url = str(rec.get("linkedin_company_url") or "").strip()
    is_li_company_verified = bool(
        re.match(r"^https?://(?:www\.)?linkedin\.com/company/[A-Za-z0-9._%-]+/?$", linkedin_company_url, re.IGNORECASE)
    )
    hm_kw = _pick_hm_keyword(role, resume_track)

    is_stealth = _is_stealth_company(company)
    clean_co = _clean_company_for_search(company)
    job_url = str(rec.get("job_url") or "").strip()
    if is_stealth:
        linkedin_company_verified = False
        linkedin_company_search_url = ""
        linkedin_hm_url = ""
        linkedin_recruiter_url = ""
        linkedin_people_url = ""
        linkedin_network_url = ""
        stealth_note = (
            f'"{company}" appears to be a stealth or confidential listing with no public company page on LinkedIn. '
            f"Open the original job posting to check for a listed hiring team or recruiter."
        )
    elif is_li_company_verified:
        li_base = linkedin_company_url.rstrip("/")
        linkedin_company_verified = True
        linkedin_company_search_url = li_base
        linkedin_hm_url = f"{li_base}/people/?keywords={urllib.parse.quote(hm_kw)}"
        linkedin_recruiter_url = f"{li_base}/people/?keywords=recruiter"
        linkedin_people_url = f"{li_base}/people/"
        linkedin_network_url = "https://www.linkedin.com/search/results/people/?" + urllib.parse.urlencode(
            {"keywords": clean_co or role, "network": '["F","S"]', "origin": "FACETED_SEARCH"},
            quote_via=urllib.parse.quote,
        )
        stealth_note = ""
    else:
        linkedin_company_verified = False
        linkedin_company_search_url = "https://www.linkedin.com/search/results/companies/?" + urllib.parse.urlencode(
            {"keywords": clean_co or role, "origin": "GLOBAL_SEARCH_HEADER"},
            quote_via=urllib.parse.quote,
        )
        linkedin_hm_url = linkedin_company_search_url
        linkedin_recruiter_url = linkedin_company_search_url
        linkedin_people_url = linkedin_company_search_url
        linkedin_network_url = "https://www.linkedin.com/search/results/people/?" + urllib.parse.urlencode(
            {"keywords": clean_co or role, "network": '["F","S"]', "origin": "FACETED_SEARCH"},
            quote_via=urllib.parse.quote,
        )
        stealth_note = ""

    primary_contact = known_contacts[0] if known_contacts else {}
    primary_to = str(primary_contact.get("email") or (public_outreach_emails[0] if public_outreach_emails else "")).strip()
    primary_first = str(primary_contact.get("first_name") or "").strip()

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
    inmail_greet = f"Hi {primary_first}," if primary_first else "Hi [Name],"
    linkedin_inmail = (
        f"{inmail_greet}\n\n"
        f"I recently applied for the {role} opening at {company} and wanted to reach out directly. "
        f"My background focuses on {track_focus}, with hands-on work spanning {kw_phrase} and cross-team delivery.\n\n"
        f"If you are hiring or advising on the search, I would welcome 10 minutes to share how my background fits what {company} needs.\n\n"
        f"Best,\n{cand_name}"
    )

    email_greet = f"Hi {primary_first}," if primary_first else "Hi [Hiring Manager / Recruiting Team],"
    fu_subject = f"Following up: {role} — {cand_name} ({company})"
    fu_body = (
        f"{email_greet}\n\n"
        f"I applied for the {role} role at {company}"
        + (f" on {applied_date}" if applied_date else "")
        + f" and wanted to follow up briefly given how closely the role aligns with my experience in {kw_phrase}.\n\n"
        f"With a strong focus on {track_focus}, I have consistently bridged technical execution, "
        f"reliable automation, and stakeholder delivery in fast-moving environments.\n\n"
        f"I would love to connect for a brief introductory conversation if the team is actively reviewing candidates.\n\n"
        f"Best regards,\n{signature}"
    )
    fu_gmail_url = build_gmail_web_compose_url(primary_to, fu_subject, fu_body)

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
        "company_domain": company_domain,
        "company_website": company_website,
        "linkedin_company_url": linkedin_company_url,
        "linkedin_company_verified": linkedin_company_verified,
        "linkedin_company_search_url": linkedin_company_search_url,
        "hm_keyword": hm_kw,
        "known_contacts": known_contacts,
        "public_outreach_emails": public_outreach_emails,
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
            "to": primary_to,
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


def resolve_followup_companies_batch(limit: int = 20, force: bool = False) -> dict:
    """Resolve websites, domains, and LinkedIn company pages for Applied applications safely."""
    max_items = max(1, min(30, int(limit or 20)))
    tracker = load_tracker()
    apps = tracker.get("applications") or []
    by_slug = {str(a.get("slug") or ""): a for a in apps if str(a.get("slug") or "")}

    queue_items = get_followup_queue(apps, min_days=5)
    ordered_slugs: List[str] = []
    seen = set()
    for item in queue_items:
        s = str(item.get("slug") or "")
        if s and s not in seen and not item.get("is_stealth_company"):
            seen.add(s)
            ordered_slugs.append(s)
    for a in apps:
        s = str(a.get("slug") or "")
        if not s or s in seen:
            continue
        if str(a.get("status") or "").strip().lower() != "applied":
            continue
        if _is_stealth_company(str(a.get("company") or "")):
            continue
        seen.add(s)
        ordered_slugs.append(s)

    targets: List[Tuple[str, dict]] = []
    for s in ordered_slugs:
        rec = by_slug.get(s)
        if not rec:
            continue
        has_li = bool(str(rec.get("linkedin_company_url") or "").strip())
        has_dom = bool(str(rec.get("company_domain") or "").strip())
        if not force and has_li and has_dom:
            continue
        targets.append((s, dict(rec)))
        if len(targets) >= max_items:
            break

    results_by_slug: Dict[str, dict] = {}
    if targets:
        workers = min(5, len(targets))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {
                pool.submit(resolve_company_outreach_profile, slug, False, True, rec, force): slug
                for slug, rec in targets
            }
            for fut in as_completed(futs):
                slug = futs[fut]
                try:
                    res = fut.result()
                    if isinstance(res, dict) and res.get("ok"):
                        results_by_slug[slug] = res
                except Exception:
                    continue

    # Propagate verified company info across sibling records for the same normalized company name
    shared_by_company: Dict[str, dict] = {}
    for a in apps:
        cname = _clean_company_for_search(str(a.get("company") or "")).lower()
        if not cname or _is_stealth_company(cname):
            continue
        li = str(a.get("linkedin_company_url") or "").strip()
        dom = str(a.get("company_domain") or "").strip()
        web = str(a.get("company_website") or "").strip()
        if li or dom:
            slot = shared_by_company.setdefault(cname, {})
            if li:
                slot["linkedin_company_url"] = li
            if dom:
                slot["company_domain"] = dom
            if web:
                slot["company_website"] = web
    for slug, res in results_by_slug.items():
        rec = by_slug.get(slug) or {}
        cname = _clean_company_for_search(str(rec.get("company") or "")).lower()
        if not cname:
            continue
        slot = shared_by_company.setdefault(cname, {})
        for key in ("linkedin_company_url", "company_domain", "company_website"):
            val = str(res.get(key) or "").strip()
            if val:
                slot[key] = val

    found_linkedin = 0
    found_domain = 0
    if results_by_slug or shared_by_company:
        fresh_tracker = load_tracker()
        ts = now_iso()
        changed_any = False
        for a in fresh_tracker.get("applications", []):
            slug = str(a.get("slug") or "")
            cname = _clean_company_for_search(str(a.get("company") or "")).lower()
            res = results_by_slug.get(slug) or {}
            shared = shared_by_company.get(cname) or {}
            li_url = str(res.get("linkedin_company_url") or shared.get("linkedin_company_url") or "").strip()
            dom = str(res.get("company_domain") or shared.get("company_domain") or "").strip()
            web = str(res.get("company_website") or shared.get("company_website") or "").strip()
            emails = res.get("public_outreach_emails") or []
            updated = False
            if li_url and (force or not a.get("linkedin_company_url")):
                a["linkedin_company_url"] = li_url
                found_linkedin += 1
                updated = True
            if dom and (force or not a.get("company_domain")):
                a["company_domain"] = dom
                found_domain += 1
                updated = True
            if web and (force or not a.get("company_website")):
                a["company_website"] = web
                updated = True
            if emails and (force or not a.get("public_outreach_emails")):
                a["public_outreach_emails"] = emails
                updated = True
            if res or updated:
                a["outreach_resolved_at"] = ts
                changed_any = True
        if changed_any:
            save_tracker(fresh_tracker)
        apps_after = fresh_tracker.get("applications") or []
    else:
        apps_after = apps

    return {
        "ok": True,
        "resolved": len(results_by_slug),
        "found_linkedin": found_linkedin,
        "found_domain": found_domain,
        "followup_queue": get_followup_queue(apps_after, min_days=5),
    }
