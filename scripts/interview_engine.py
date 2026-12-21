#!/usr/bin/env python3
"""
Interview Detection, Scheduling Link Extractor, Reply Draft Generator,
and Tailored Interview Prep Kit Builder (`interview-prep.md`).

When an interview invitation or scheduling request email arrives:
  1. Extracts scheduling/booking links (Calendly, GoodTime, Greenhouse, Ashby,
     ChiliPiper, Google Calendar, HubSpot Meetings, Zoom, Google Meet, Teams).
  2. Detects whether the recruiter is asking for availability / time slots and
     drafts a polite, ready-to-send reply with Mountain Time availability windows.
  3. Auto-generates a tailored `applications/<slug>/interview-prep.md` cheat sheet
     mapped to the role's Job Description, Company Research, and the candidate's top STAR stories.
  4. Stores an `interview_action` object on the application in `tracker/applications.json`
     so the Dashboard displays an Urgent Action Required banner and Upcoming Interviews queue.
"""

from __future__ import annotations

import datetime
import re
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from gdrive_sync import load_profile
from job_manager import (
    APPS_DIR,
    MASTER_MD_PATH,
    extract_keywords,
    load_tracker,
    now_iso,
    save_tracker,
)

BOOKING_DOMAINS = (
    "calendly.com",
    "goodtime.io",
    "chilipiper.com",
    "savvycal.com",
    "cal.com",
    "calendar.app.google",
    "acuityscheduling.com",
    "doodle.com",
    "meetings.hubspot.com",
    "hubspot.com/meetings",
    "greenhouse.io/schedule",
    "my.greenhouse.io",
    "you.ashbyhq.com/meeting",
    "ashbyhq.com/schedule",
    "ashbyhq.com/meeting",
    "outlook.office365.com/owa/calendar",
)

NON_SCHEDULING_URL_CUES = (
    "/consent",
    "/opt-out",
    "/optout",
    "/unsubscribe",
    "/privacy",
    "/terms",
)

MEETING_JOIN_DOMAINS = (
    "zoom.us/j/",
    "meet.google.com/",
    "teams.microsoft.com/l/meetup-join",
)

SCHEDULING_DOMAINS = BOOKING_DOMAINS + MEETING_JOIN_DOMAINS


def _extract_meeting_join_links(text: str) -> List[str]:
    if not text:
        return []
    urls = re.findall(r"https?://[^\s<>\"')\]]+", text)
    found: List[str] = []
    for u in urls:
        clean = u.rstrip(".,;:!?")
        if any(dom in clean.lower() for dom in MEETING_JOIN_DOMAINS) and clean not in found:
            found.append(clean)
    return found


def _clean_email_snippet(text: str, max_len: int = 280) -> str:
    """Strip zero-width characters/non-breaking spaces and normalize whitespace."""
    if not text:
        return ""
    cleaned = re.sub(r"[\u200b\u200c\u200d\ufeff\u00a0]", " ", str(text))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_len]


def _extract_interviewer_from_body(body: str) -> str:
    """Extract interviewer name (and optional title) from confirmation email copy."""
    cleaned = _clean_email_snippet(body, max_len=2000)
    if not cleaned:
        return ""
    m = re.search(
        r"\b(?i:virtual\s+)?(?i:interview|meeting|call|chat|speak|meet)\s+(?i:with)\s+"
        r"([A-Z][A-Za-z'.-]+(?:\s+[A-Z][A-Za-z'.-]+){1,2}"
        r"(?:,\s*(?:Sr\.?|Senior|Staff|VP|Sr\.?\s*VP|Director|Manager|Head|Lead|Partner|Engineer|Recruiter)"
        r"(?:(?!\s+(?:at\s+https?://|on\s+\d|via\s+|for\s+)|(?<!Sr)(?<!Dr)(?<!Mr)(?<!Ms)\.|\n).){0,60})?)"
        r"(?=\s+(?:at\s+https?://|on\s+\d|via\s+|for\s+)|(?<!Sr)(?<!Dr)(?<!Mr)(?<!Ms)\.|\s|$)",
        cleaned,
    )
    if not m:
        return ""
    name_clean = re.sub(
        r"\s+\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Mon|Tue|Wed|Thu|Fri|Sat|Sun|"
        r"January|February|March|April|May|June|July|August|September|October|November|December|"
        r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\b.*$",
        "",
        re.sub(r"\s+", " ", m.group(1)),
        flags=re.IGNORECASE,
    )
    return name_clean.strip(" ,.")


def _safe_zoneinfo(tz_name: str) -> datetime.tzinfo:
    try:
        return ZoneInfo(tz_name)
    except Exception:
        offsets = {
            "America/New_York": -5,
            "America/Chicago": -6,
            "America/Denver": -7,
            "America/Los_Angeles": -8,
            "UTC": 0,
        }
        return datetime.timezone(datetime.timedelta(hours=offsets.get(tz_name, 0)), name=tz_name)


def _resolve_source_tz(tz_raw: str) -> Tuple[str, str]:
    raw = (tz_raw or "").strip()
    if not raw:
        return "", ""
    low = raw.lower()
    iana_m = re.search(r"(America/[A-Za-z_]+)", raw)
    tz_map = (
        ("america/new_york", "America/New_York"),
        ("america/chicago", "America/Chicago"),
        ("america/denver", "America/Denver"),
        ("america/phoenix", "America/Phoenix"),
        ("america/los_angeles", "America/Los_Angeles"),
        ("eastern", "America/New_York"),
        ("central", "America/Chicago"),
        ("mountain", "America/Denver"),
        ("pacific", "America/Los_Angeles"),
    )
    zone = iana_m.group(1) if iana_m else ""
    if not zone:
        for cue, zname in tz_map:
            if cue in low:
                zone = zname
                break
    if not zone:
        abbr_map = {
            "est": "America/New_York",
            "edt": "America/New_York",
            "et": "America/New_York",
            "cst": "America/Chicago",
            "cdt": "America/Chicago",
            "ct": "America/Chicago",
            "mst": "America/Denver",
            "mdt": "America/Denver",
            "mt": "America/Denver",
            "pst": "America/Los_Angeles",
            "pdt": "America/Los_Angeles",
            "pt": "America/Los_Angeles",
            "utc": "UTC",
            "gmt": "UTC",
        }
        for tok in re.findall(r"[a-z]+", low):
            if tok in abbr_map:
                zone = abbr_map[tok]
                break

    abbrev = ""
    if "est" in low or "eastern standard" in low:
        abbrev = "EST"
    elif "edt" in low or "eastern daylight" in low:
        abbrev = "EDT"
    elif "eastern" in low:
        abbrev = "ET"
    elif "cst" in low or "central standard" in low:
        abbrev = "CST"
    elif "cdt" in low or "central daylight" in low:
        abbrev = "CDT"
    elif "central" in low:
        abbrev = "CT"
    elif "mst" in low or "mountain standard" in low:
        abbrev = "MST"
    elif "mdt" in low or "mountain daylight" in low:
        abbrev = "MDT"
    elif "mountain" in low:
        abbrev = "MT"
    elif "pst" in low or "pacific standard" in low:
        abbrev = "PST"
    elif "pdt" in low or "pacific daylight" in low:
        abbrev = "PDT"
    elif "pacific" in low:
        abbrev = "PT"
    elif "utc" in low:
        abbrev = "UTC"
    elif "gmt" in low:
        abbrev = "GMT"
    else:
        abbrev = raw[:12].strip()
    return zone, abbrev


def _parse_12h_time(t_str: str) -> Optional[Tuple[int, int, str]]:
    m = re.match(r"^\s*(\d{1,2})(?::(\d{2}))?\s*(AM|PM)\s*$", t_str or "", flags=re.IGNORECASE)
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2) or 0)
    ap = m.group(3).upper()
    hh_24 = hh % 12 + (12 if ap == "PM" else 0)
    pretty = f"{hh}:{mm:02d} {ap}"
    return hh_24, mm, pretty


def _format_local_tz_label(dt_val: datetime.datetime) -> str:
    raw = (dt_val.tzname() or "").strip()
    alias = {
        "MST": "MT",
        "MDT": "MT",
        "EST": "ET",
        "EDT": "ET",
        "CST": "CT",
        "CDT": "CT",
        "PST": "PT",
        "PDT": "PT",
    }
    return alias.get(raw.upper(), raw or "Local")


def _is_gmail_emoji_reaction(subject: str, body: str) -> bool:
    low = f"{subject or ''}\n{body or ''}".lower()
    return "reacted via gmail" in low or "emojireactionemail" in low


def _strip_quoted_reply_chain(text: str) -> str:
    """Remove quoted email reply threads (e.g. 'On Tue, Dec 15, 2026 at 10:23 AM ... wrote:') before date parsing."""
    if not text:
        return ""
    lines = [ln for ln in str(text).splitlines() if not ln.lstrip().startswith(">")]
    joined = "\n".join(lines)
    joined = re.split(
        r"\bOn\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,?\s+[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}\s+at\s+\d{1,2}:\d{2}\s*(?:AM|PM).*?\bwrote:",
        joined,
        maxsplit=1,
        flags=re.IGNORECASE | re.DOTALL,
    )[0]
    return joined.strip()


def _extract_confirmed_datetime(
    subject: str,
    body: str,
    target_tz_name: Optional[str] = None,
) -> str:
    body_clean = _strip_quoted_reply_chain(body or "")
    combined = _clean_email_snippet(f"{subject or ''} {body_clean}", max_len=3500)
    if not combined:
        return ""

    month_lookup = {
        "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
        "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
        "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
        "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
    }
    tz_paren_or_word = (
        r"(?:\s*\(([^)]+)\)|\s+(EST|EDT|ET|CST|CDT|CT|MST|MDT|MT|PST|PDT|PT|UTC|GMT|"
        r"Eastern Standard Time|Eastern Daylight Time|Mountain Standard Time|Central Standard Time|Pacific Standard Time)\b)?"
    )
    time_tail = (
        r"(?:\s*(?:@|at|,)?\s*(\d{1,2}(?::\d{2})?\s*(?:AM|PM))"
        r"(?:\s*[-–]\s*(\d{1,2}(?::\d{2})?\s*(?:AM|PM)))?"
        + tz_paren_or_word
        + r")?"
    )

    year = datetime.date.today().year
    month = day = 0
    t_start_raw = t_end_raw = tz_raw = raw_match = ""

    m_num = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b" + time_tail, combined, flags=re.IGNORECASE)
    m_dmy = re.search(
        r"\b(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,?\s+)?(\d{1,2})\s+"
        r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|"
        r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{4})\b" + time_tail,
        combined,
        flags=re.IGNORECASE,
    )
    m_mdy = re.search(
        r"\b(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,?\s+)?"
        r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|"
        r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2})(?:,\s*(\d{4}))?\b" + time_tail,
        combined,
        flags=re.IGNORECASE,
    )

    # Pick the earliest time-bearing date match (or earliest match overall)
    cands = []
    if m_num:
        cands.append(("num", m_num))
    if m_dmy:
        cands.append(("dmy", m_dmy))
    if m_mdy:
        cands.append(("mdy", m_mdy))
    if not cands:
        return ""
    cands.sort(key=lambda item: (0 if item[1].group(4) else 1, item[1].start()))
    kind, m_best = cands[0]
    raw_match = m_best.group(0).strip(" ,.")

    if kind == "num":
        month, day, year = int(m_best.group(1)), int(m_best.group(2)), int(m_best.group(3))
    elif kind == "dmy":
        day = int(m_best.group(1))
        month = month_lookup.get(m_best.group(2).lower(), 0)
        year = int(m_best.group(3))
    else:
        month = month_lookup.get(m_best.group(1).lower(), 0)
        day = int(m_best.group(2))
        year = int(m_best.group(3) or datetime.date.today().year)

    t_start_raw = (m_best.group(4) or "").strip()
    t_end_raw = (m_best.group(5) or "").strip()
    tz_raw = (m_best.group(6) or m_best.group(7) or "").strip()

    try:
        date_obj = datetime.date(year, month, day)
    except ValueError:
        return raw_match

    parsed_start = _parse_12h_time(t_start_raw) if t_start_raw else None
    parsed_end = _parse_12h_time(t_end_raw) if t_end_raw else None
    src_zone, src_abbrev = _resolve_source_tz(tz_raw)

    if parsed_start and src_zone:
        sh, sm, orig_start_str = parsed_start
        src_tzinfo = _safe_zoneinfo(src_zone)
        tgt_tzinfo = _safe_zoneinfo(target_tz_name) if target_tz_name else datetime.datetime.now().astimezone().tzinfo
        dt_start = datetime.datetime(year, month, day, sh, sm, tzinfo=src_tzinfo)
        loc_start = dt_start.astimezone(tgt_tzinfo)
        date_lbl = f"{loc_start.strftime('%a, %b')} {loc_start.day}, {loc_start.year}"
        loc_start_str = f"{int(loc_start.strftime('%I'))}:{loc_start.strftime('%M %p')}"
        loc_tz_lbl = _format_local_tz_label(loc_start)

        if parsed_end:
            eh, em, orig_end_str = parsed_end
            dt_end = datetime.datetime(year, month, day, eh, em, tzinfo=src_tzinfo)
            loc_end = dt_end.astimezone(tgt_tzinfo)
            loc_end_str = f"{int(loc_end.strftime('%I'))}:{loc_end.strftime('%M %p')}"
            loc_range = f"{loc_start_str} - {loc_end_str}"
            orig_range = f"{orig_start_str} - {orig_end_str} {src_abbrev}".strip()
        else:
            loc_range = loc_start_str
            orig_range = f"{orig_start_str} {src_abbrev}".strip()

        if dt_start.utcoffset() != loc_start.utcoffset():
            return f"{date_lbl} @ {loc_range} {loc_tz_lbl} ({orig_range})"
        return f"{date_lbl} @ {loc_range} {loc_tz_lbl}"

    date_lbl = f"{date_obj.strftime('%a, %b')} {date_obj.day}, {date_obj.year}"
    if parsed_start:
        _, _, s_pretty = parsed_start
        if parsed_end:
            _, _, e_pretty = parsed_end
            t_part = f"{s_pretty} - {e_pretty}"
        else:
            t_part = s_pretty
        if src_abbrev:
            return f"{date_lbl} @ {t_part} {src_abbrev}"
        return f"{date_lbl} @ {t_part}"
    return date_lbl or raw_match


def extract_scheduling_links(text: str) -> List[str]:
    """Extract scheduling, calendar booking, or video interview links from email text."""
    if not text:
        return []
    urls = re.findall(r"https?://[^\s<>\"')\]]+", text)
    found: List[str] = []
    for u in urls:
        clean_u = u.rstrip(".,;:!?")
        low = clean_u.lower()
        if any(cue in low for cue in NON_SCHEDULING_URL_CUES):
            continue
        if any(dom in low for dom in BOOKING_DOMAINS) or any(
            kw in low for kw in ("/schedule", "/booking", "/interview", "/calendar", "calendly")
        ):
            if clean_u not in found:
                found.append(clean_u)
    return found


def detect_availability_request(text: str) -> bool:
    """Return True if the email asks the candidate to send available times/dates."""
    low = (text or "").lower()
    # Ignore past-tense thank-you acknowledgements (e.g. "Thank you for sharing your availability...")
    low = re.sub(
        r"(?:thank(?:s|\s+you)\s+for\s+(?:sharing|sending|providing|submitting)\s+your\s+availability"
        r"|received\s+your\s+availability|got\s+your\s+availability)",
        "",
        low,
    )
    phrases = (
        "availability",
        "available times",
        "times that work",
        "time slots",
        "send over a few times",
        "what does your calendar look like",
        "when are you free",
        "let me know what times",
        "share a few dates",
        "dates and times",
        "schedule a call",
        "schedule a time",
    )
    return any(p in low for p in phrases)


def _extract_sender_first_name(sender: str) -> str:
    if not sender:
        return "there"
    m = re.match(r'^"?([A-Za-z]+)', sender.strip())
    if m:
        first = m.group(1)
        if first.lower() not in ("no", "noreply", "notification", "talent", "recruiting", "careers", "hr", "workable"):
            return first
    return "there"


def _extract_sender_email(sender: str) -> str:
    if not sender:
        return ""
    m = re.search(r"<([^>]+)>", sender)
    if m:
        return m.group(1).strip()
    if "@" in sender:
        return sender.strip()
    return ""


def _next_three_business_days() -> List[str]:
    today = datetime.date.today()
    days: List[str] = []
    cur = today + datetime.timedelta(days=1)
    while len(days) < 3:
        if cur.weekday() < 5:  # Mon-Fri
            days.append(cur.strftime("%A, %b %d"))
        cur += datetime.timedelta(days=1)
    return days


def generate_availability_reply_draft(
    company: str,
    role: str,
    sender: str,
    subject: str,
    scheduling_links: Optional[List[str]] = None,
) -> dict:
    """Build a ready-to-send reply email for an interview invitation."""
    first_name = _extract_sender_first_name(sender)
    to_email = _extract_sender_email(sender)
    reply_subj = subject if subject.lower().startswith("re:") else f"Re: {subject or f'{role} Interview — {company}'}"
    b_days = _next_three_business_days()
    scheduling_links = scheduling_links or []

    cand = (load_profile() or {}).get("candidate") or {}
    cand_name = str(cand.get("name") or "Candidate").strip()
    cand_phone = str(cand.get("phone") or "").strip()
    cand_email = str(cand.get("email") or "").strip()
    cand_linkedin = str(cand.get("linkedin") or "").strip()
    contact_line = " | ".join(p for p in (cand_phone, cand_email) if p)
    sig_lines = [cand_name]
    if contact_line:
        sig_lines.append(contact_line)
    if cand_linkedin:
        sig_lines.append(cand_linkedin)
    signature = "\n".join(sig_lines)

    if scheduling_links:
        body = (
            f"Hi {first_name},\n\n"
            f"Thank you so much for reaching out! I'm very excited to speak with you about the {role} role at {company}.\n\n"
            f"I have booked a slot via your scheduling link ({scheduling_links[0]}) and attached my updated resume for easy reference ahead of our conversation.\n\n"
            f"Looking forward to speaking soon!\n\n"
            f"Best regards,\n"
            f"{signature}"
        )
    else:
        body = (
            f"Hi {first_name},\n\n"
            f"Thank you so much for reaching out! I'm very excited to speak with you about the {role} opportunity at {company}.\n\n"
            f"Here are a few windows of availability in Mountain Time (MT) over the next few days:\n"
            f"  • {b_days[0]}: 9:30 AM – 12:30 PM MT or 1:30 PM – 4:30 PM MT\n"
            f"  • {b_days[1]}: 9:30 AM – 12:00 PM MT or 1:00 PM – 4:30 PM MT\n"
            f"  • {b_days[2]}: 10:00 AM – 3:30 PM MT\n\n"
            f"(If another time works better for your schedule, I am happy to adjust!)\n\n"
            f"I've also attached my latest tailored resume for your convenience. Looking forward to our conversation!\n\n"
            f"Best regards,\n"
            f"{signature}"
        )

    return {
        "to": to_email,
        "subject": reply_subj,
        "body": body,
    }


def _extract_resume_highlights(resume_path: Path) -> Dict[str, object]:
    """Parse recent roles/employers and their OWN top impact bullets strictly from Professional Experience."""
    text = resume_path.read_text(encoding="utf-8", errors="replace") if resume_path.exists() else ""
    exp_text = text.split("## Professional Experience", 1)[1] if "## Professional Experience" in text else text
    for stop in ("\n## Key Personal Projects", "\n## Education"):
        if stop in exp_text:
            exp_text = exp_text.split(stop, 1)[0]

    roles: List[Tuple[str, str, str]] = []
    role_bullets: List[str] = []
    all_bullets: List[str] = []
    lines = exp_text.splitlines()
    cur_idx = -1
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("### ") and "|" in s:
            parts = [p.strip() for p in s[4:].split("|", 1)]
            role_t = parts[0]
            comp_t = re.split(r"\s+[–—-]\s+", parts[1])[0].strip() if len(parts) > 1 else ""
            nxt = lines[idx + 1].strip() if idx + 1 < len(lines) else ""
            cur_dates = nxt if (nxt and not nxt.startswith(("#", "-", "*")) and len(nxt) <= 40) else ""
            if comp_t:
                roles.append((role_t, comp_t, cur_dates))
                role_bullets.append("")
                cur_idx = len(roles) - 1
        elif s.startswith("- ") and len(s) > 30 and cur_idx >= 0:
            clean_b = re.sub(r"\*\*(.+?)\*\*", r"\1", s[2:].strip())
            all_bullets.append(clean_b)
            if not role_bullets[cur_idx]:
                role_bullets[cur_idx] = clean_b
    return {"roles": roles[:4], "role_bullets": role_bullets[:4], "bullets": all_bullets[:6]}


def _extract_recommended_reading_from_emails(correspondence_text: str, email_body: str = "") -> Tuple[List[str], List[str]]:
    """Extract non-boilerplate prep/reading URLs and labeled pre-read hints from interview emails."""
    combined = f"{email_body or ''}\n{correspondence_text or ''}"
    skip_cues = (
        "zoom.us/", "meet.google.com/", "teams.microsoft.com/", "calendar.google.com/",
        "mail.google.com/", "google.com/url?", "google.com/gmail/", "ashbyhq.com/consent",
        "ashbyhq.com/meeting", "calendly.com", "goodtime.io", "unsubscribe", "opt-out", "optout",
    )
    urls: List[str] = []
    for raw_u in re.findall(r"https?://[^\s<>\"')\]]+", combined):
        u = raw_u.rstrip(".,;:!?")
        low = u.lower()
        if any(sk in low for sk in skip_cues):
            continue
        if u not in urls:
            urls.append(u)

    hints: List[str] = []
    for m in re.finditer(r"(?i)(?:before we connect|feel free to learn|get to know|helpful info|please review|check out)[^\n]{0,160}", combined):
        line = _clean_email_snippet(m.group(0), max_len=160)
        if line and line not in hints:
            hints.append(line)
    return urls[:8], hints[:4]


def _synthesize_interview_prep_with_ai(
    company: str,
    role: str,
    company_research_md: str,
    jd_text: str,
    master_resume_md: str,
    story_bank_md: str,
    interview_context: str,
    reading_md: str,
) -> Optional[str]:
    """Use local agy/AI CLI to synthesize a rich, deeply tailored interview-prep.md grounded strictly in verified facts."""
    try:
        import resume_tailor
        if not resume_tailor._get_ai_preferences().get("enabled", True):
            return None
        prompt = f"""You are an executive interview coach building a deeply tailored, high-signal Interview Prep & Cheat Sheet in Markdown for a real upcoming interview.

TARGET INTERVIEW:
- Company: {company}
- Role: {role}
{interview_context}

COMPANY RESEARCH (LIVE WEBSITE & SUBPAGES):
{company_research_md[:3800]}

RECOMMENDED PRE-INTERVIEW READING & LINKS:
{reading_md[:1200]}

JOB DESCRIPTION:
{jd_text[:4500]}

CANDIDATE CANONICAL MASTER RESUME (STRICT SOURCE OF TRUTH — ZERO FABRICATION):
{master_resume_md[:5500]}

CANDIDATE VERIFIED STORY BANK:
{story_bank_md[:2500]}

NON-NEGOTIABLE GUARDRAILS:
1. ZERO FABRICATION: ONLY cite employers, job titles, dates, metrics, and projects present in the CANONICAL MASTER RESUME above. NEVER inflate titles to "Staff", NEVER say "20+ years", and NEVER claim Kubernetes, Terraform, or IaC infrastructure management.
2. SPECIFICITY: Tailor every single section directly to {company}'s actual product/mission and {role}'s exact responsibilities—no generic filler.
3. CLEAN MARKDOWN STRUCTURE — output ONLY the Markdown document with these exact sections:
   - `# Interview Prep & Cheat Sheet: {company} — {role}`
   - `## Confirmed Interview Logistics` (When, Interviewer, Format, direct clickable Meeting Link, Gmail link)
   - `## Company Deep Dive & Product Summary` (Official website, what {company} actually builds, who their customers are, key website/culture takeaways)
   - `## Recommended Pre-Interview Reading & Links` (include all discovered official About/Product/Customers/Culture links and any helpful info mentioned in the recruiter's invite)
   - `## Your 60-Second Elevator Pitch for {company}` (natural, human, product-expert framing—no "Staff")
   - `## Likely Interview Questions & Tailored STAR Talk Tracks` (5 sharp, role-specific questions with concrete answers mapped to Matt's verified employers & projects)
   - `## Smart Questions to Ask` (5 thoughtful questions tailored to the interviewer and {company}'s product/delivery challenges)

Return ONLY the Markdown document and nothing else."""
        raw_out = resume_tailor._run_local_ai_cli(prompt, timeout_sec=120)
        if raw_out and len(raw_out.strip()) >= 800 and f"{company}" in raw_out:
            cleaned = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", raw_out.strip(), flags=re.IGNORECASE).strip()
            if "staff sre" not in cleaned.lower() and "staff cloudops" not in cleaned.lower():
                return cleaned + "\n"
    except Exception:
        return None
    return None


def generate_interview_prep_sheet(
    slug: str,
    company: str,
    role: str,
    sender: str = "",
    email_subject: str = "",
    email_body: str = "",
    scheduling_links: Optional[List[str]] = None,
    use_ai: bool = False,
    refresh_research: bool = False,
) -> Path:
    """
    Generate or refresh `applications/<slug>/interview-prep.md` tailored to the
    company website, job description, interview correspondence, and canonical master resume.
    """
    app_dir = APPS_DIR / slug
    app_dir.mkdir(parents=True, exist_ok=True)
    jd_path = app_dir / "job-description.md"
    jd_text = jd_path.read_text(encoding="utf-8") if jd_path.exists() else ""
    corr_path = app_dir / "correspondence.md"
    corr_text = corr_path.read_text(encoding="utf-8", errors="replace") if corr_path.exists() else ""
    research_path = app_dir / "company-research.md"
    research_text = research_path.read_text(encoding="utf-8", errors="replace") if research_path.exists() else ""

    # Load live tracker metadata for confirmed round logistics & known website
    tracker_app = {}
    try:
        tracker_data = load_tracker()
        tracker_app = next((a for a in tracker_data.get("applications", []) if a.get("slug") == slug), {}) or {}
    except Exception:
        tracker_app = {}

    if refresh_research or not research_text.strip() or "Not found automatically" in research_text:
        try:
            import company_researcher
            known_site = str(tracker_app.get("company_website") or "").strip()
            tl_events = []
            tl_path = app_dir / "timeline.json"
            if tl_path.exists():
                import json as _json
                raw_tl = _json.loads(tl_path.read_text(encoding="utf-8"))
                tl_events = raw_tl if isinstance(raw_tl, list) else (raw_tl.get("events") or [])
            if sender:
                tl_events.append({"sender": sender})
            research_text = company_researcher.generate_company_research(
                company=company,
                role=role,
                job_url=str(tracker_app.get("job_url") or ""),
                jd_text=jd_text,
                timeline_events=tl_events,
                use_web=True,
                known_website=known_site,
            )
            research_path.write_text(research_text, encoding="utf-8")
        except Exception:
            pass

    # Always prefer canonical master-resume.md so titles/dates are 100% up-to-date
    resume_path = MASTER_MD_PATH if MASTER_MD_PATH.exists() else (app_dir / "resume.md")
    master_resume_md = resume_path.read_text(encoding="utf-8", errors="replace") if resume_path.exists() else ""

    highlights = _extract_resume_highlights(resume_path)
    roles_list: List[Tuple[str, str, str]] = list(highlights.get("roles") or [])
    role_bullets: List[str] = list(highlights.get("role_bullets") or [])
    bullets_list: List[str] = list(highlights.get("bullets") or [])
    recent_role, recent_comp, _ = roles_list[0] if roles_list else ("Senior Engineer", "my recent team", "")
    prior_comp = roles_list[1][1] if len(roles_list) > 1 else recent_comp
    b1 = (role_bullets[0] if role_bullets and role_bullets[0] else (bullets_list[0] if bullets_list else "Led end-to-end systems implementation, reliability, and workflow automation."))
    b2 = (role_bullets[1] if len(role_bullets) > 1 and role_bullets[1] else (bullets_list[1] if len(bullets_list) > 1 else "Built repeatable validation checks and partner troubleshooting playbooks."))

    # Extract confirmed interview logistics & recommended reading links
    rounds = tracker_app.get("interviews") or []
    active_round = next((r for r in reversed(rounds) if (r.get("status") or "").lower() == "scheduled"), rounds[-1] if rounds else None)
    ia_meta = tracker_app.get("interview_action") or {}
    sched_dt = (active_round or {}).get("scheduled_datetime") or ia_meta.get("scheduled_datetime") or ""
    meeting_link = (active_round or {}).get("meeting_link") or ""
    interviewer_lbl = (active_round or {}).get("interviewers") or sender or ia_meta.get("sender") or "Recruiting Team"
    fmt_lbl = (active_round or {}).get("format") or ("Zoom" if "zoom.us" in meeting_link.lower() else "Video / Phone")
    gmail_link = (active_round or {}).get("gmail_url") or ia_meta.get("gmail_url") or ""

    email_urls, email_hints = _extract_recommended_reading_from_emails(corr_text, email_body)
    site_links = re.findall(r"- \*\*\[([^\]]+)\]\((https?://[^)]+)\)\*\*[^\n]*", research_text)
    reading_lines: List[str] = []
    seen_read_urls: set = set()
    for lbl, u in site_links:
        if u not in seen_read_urls:
            seen_read_urls.add(u)
            reading_lines.append(f"- **[{lbl}]({u})** *(official company page)*")
    for u in email_urls:
        if u not in seen_read_urls:
            seen_read_urls.add(u)
            reading_lines.append(f"- **[{u}]({u})** *(mentioned in correspondence)*")
    for h in email_hints:
        reading_lines.append(f"- *Invite note:* {h}")
    reading_md = "\n".join(reading_lines) if reading_lines else f"- Review [{company} Website]({tracker_app.get('company_website') or 'https://www.google.com/search?q=' + company}) before the call."

    # Optional live AI deep synthesis when requested
    if use_ai:
        sb_text = ""
        try:
            import story_bank
            if story_bank.should_load_workspace_story_bank(master_resume_md, master_resume_md):
                sb_matches = story_bank.match_relevant_stories(f"{company} {role}\n{jd_text[:2000]}", limit=4)
                sb_text = story_bank.format_stories_for_prompt(sb_matches, max_chars=2400)
        except Exception:
            sb_text = ""
        interview_ctx = (
            f"- Scheduled: {sched_dt or 'TBD'}\n"
            f"- Interviewer: {interviewer_lbl}\n"
            f"- Format: {fmt_lbl}\n"
            f"- Direct Meeting Link: {meeting_link or 'See invite'}\n"
            f"- Gmail Thread: {gmail_link or 'N/A'}\n"
        )
        ai_prep = _synthesize_interview_prep_with_ai(
            company=company,
            role=role,
            company_research_md=research_text,
            jd_text=jd_text,
            master_resume_md=master_resume_md,
            story_bank_md=sb_text,
            interview_context=interview_ctx,
            reading_md=reading_md,
        )
        if ai_prep:
            prep_path = app_dir / "interview-prep.md"
            prep_path.write_text(ai_prep, encoding="utf-8")
            return prep_path

    keywords = sorted(extract_keywords(jd_text))
    kw_str = ", ".join(f"`{k}`" for k in keywords[:18]) if keywords else "`Observability`, `QA Leadership`, `Systems Integration`, `Automation`"
    kw_plain = ", ".join(keywords[:5]) if keywords else "systems reliability, integrations, and quality engineering"
    scheduling_links = scheduling_links or []

    role_low = f"{role} {company} {jd_text[:1000]}".lower()
    if any(w in role_low for w in ("sales", "solutions engineer", "ed tech", "edtech", "implementation", "sis", "lms", "onboarding", "partner")):
        focus_track = "Systems Integration, Implementation & Partner Solutions"
        pitch = (
            f"\"Most recently as {recent_role} at {recent_comp} (and previously at {prior_comp}), I've specialized in bridging deep systems architecture, data interoperability, and hands-on customer/partner problem-solving around {kw_plain}—turning complex integrations into reliable, repeatable launches for {company}.\""
        )
        likely_questions = [
            (
                f"Walk me through a complex customer or partner implementation you led end-to-end.",
                f"Anchor on your work as **{recent_role} at {recent_comp}**: {b1} Highlight how you aligned stakeholders early, caught schema/configuration edge cases before cutover, and created a repeatable onboarding playbook.",
            ),
            (
                f"How do you investigate and resolve an ambiguous integration or data-sync escalation?",
                f"Reference **{prior_comp} / {recent_comp}**: {b2} Show how you isolate payload vs. configuration root causes via logs and structured validation rather than escalating blindly.",
            ),
            (
                f"How would your background accelerate time-to-value for {company}'s customers as {role}?",
                f"Connect your experience across `{kw_plain}` directly to faster customer go-lives, fewer repeat escalations, and crisp feedback loops between partner teams and engineering.",
            ),
        ]
    elif any(w in role_low for w in ("qa", "quality", "test", "automation", "release")):
        focus_track = "QA Leadership, Automation & Release Gatekeeping"
        pitch = (
            f"\"I bring extensive experience owning end-to-end quality governance, test strategy, and release reliability—most recently as {recent_role} at {recent_comp} and previously at {prior_comp}—focused on risk-based automation, edge-case coverage, and production observability around {kw_plain}.\""
        )
        likely_questions = [
            (
                f"How do you decide what to automate versus test exploratorily before a high-risk release?",
                f"Tie risk & blast radius to test layers (CI API/contract gates + lean E2E suites + exploratory UX edge cases), grounded in your impact at **{recent_comp}**: {b1}",
            ),
            (
                f"Tell me about a time you caught a subtle regression or improved release velocity.",
                f"Walk through the concrete validation or automation win from **{recent_comp} / {prior_comp}**: {b2}",
            ),
            (
                f"How do you partner across engineering and product to make quality everyone's habit for {role}?",
                f"Emphasize testability reviews at scoping, clear reproduction evidence over gatekeeping bottlenecks, and connecting production telemetry back into regression suites.",
            ),
        ]
    else:
        focus_track = "CloudOps, Observability & Systems Reliability"
        pitch = (
            f"\"I'm an engineering and operations leader specializing in {kw_plain}. Most recently as {recent_role} at {recent_comp} (and previously at {prior_comp}), I focused on turning noisy, fragile workflows into observable, automated systems ready to support {company} as {role}.\""
        )
        likely_questions = [
            (
                f"Walk us through a major reliability, observability, or automation initiative you led.",
                f"Lead with your impact as **{recent_role} at {recent_comp}**: {b1}",
            ),
            (
                f"How do you systematically eliminate recurring production incidents or configuration drift?",
                f"Highlight root-cause analysis, GitOps/automation standards, and your concrete work at **{recent_comp} / {prior_comp}**: {b2}",
            ),
            (
                f"Why {company} and why this {role} opportunity?",
                f"Connect {company}'s mission and stack (`{kw_plain}`) directly to your hands-on strengths in end-to-end reliability, cross-functional troubleshooting, and fast autonomous delivery.",
            ),
        ]

    sched_banner = ""
    if sched_dt or meeting_link:
        sched_lines = [
            "## Confirmed Interview Logistics",
            f"- **When:** {sched_dt or 'TBD'}",
            f"- **With:** {interviewer_lbl}",
            f"- **Format:** {fmt_lbl}",
        ]
        if meeting_link:
            sched_lines.append(f"- **Direct Meeting Link:** [{meeting_link}]({meeting_link})")
        if gmail_link:
            sched_lines.append(f"- **Email Thread:** [Open in Gmail]({gmail_link})")
        sched_banner = "\n".join(sched_lines) + "\n\n"
    elif scheduling_links:
        links_md = "\n".join(f"- **[Click to Book Interview Slot]({u})** (`{u}`)" for u in scheduling_links)
        sched_banner = f"## 🚨 Scheduling Links Extracted from Email\n{links_md}\n\n"
    elif sender or email_subject:
        sched_banner = (
            f"## 📬 Latest Interview Correspondence\n"
            f"- **From:** {sender or 'Recruiting Team'}\n"
            f"- **Subject:** {email_subject or 'Interview Invitation'}\n\n"
        )

    reading_section = f"## 📚 Recommended Pre-Interview Reading & Links\n{reading_md}\n\n---\n\n"

    q_and_a_md = "\n\n".join(
        f"### Q{idx + 1}: \"{q}\"\n- **Your Strategy:** {a}"
        for idx, (q, a) in enumerate(likely_questions)
    )

    star_rows: List[str] = []
    for idx, (r_title, r_comp, r_dates) in enumerate(roles_list[:4], 1):
        bullet_txt = (
            role_bullets[idx - 1][:160]
            if idx - 1 < len(role_bullets) and role_bullets[idx - 1]
            else f"Core systems, quality, and operational delivery in {r_title}"
        )
        period = f" ({r_dates})" if r_dates else ""
        star_rows.append(
            f"| **{idx}. {r_comp} Highlight** | **{r_title} @ {r_comp}**{period} | {bullet_txt} | Role-specific STAR & impact examples |"
        )
    if not star_rows:
        star_rows.append(
            f"| **1. Primary Career Highlight** | **Your Recent Role** | Populate `master/master-resume.md` to auto-extract tailored STAR stories | Behavioral & technical deep-dives |"
        )
    star_table_md = "\n".join(star_rows)

    matched_sb_section = ""
    try:
        import story_bank
        res_raw = resume_path.read_text(encoding="utf-8") if resume_path.exists() else ""
        ws_master = MASTER_MD_PATH.read_text(encoding="utf-8") if MASTER_MD_PATH.exists() else ""
        if story_bank.should_load_workspace_story_bank(res_raw, ws_master):
            sb_matches = story_bank.match_relevant_stories(f"{company} {role}\n{jd_text[:2000]}", limit=3)
            if sb_matches:
                sb_lines = []
                for item in sb_matches:
                    emp = f" _({item['employers']})_" if item.get("employers") else ""
                    sb_lines.append(f"- **{item['title']}**{emp}: {str(item.get('story') or '')[:320]}")
                matched_sb_section = (
                    "\n---\n\n"
                    "## 📖 Matched Stories From Your Story Bank (`master/story-bank.md`)\n"
                    + "\n".join(sb_lines)
                    + "\n"
                )
    except Exception:
        matched_sb_section = ""

    prep_md = f"""# 🎯 Interview Prep & Cheat Sheet: {company} — {role}

- **Focus Track:** {focus_track}
- **Key JD Keywords to Echo Naturally:** {kw_str}
- **Last Updated:** {now_iso()[:16].replace('T', ' ')} Local

{sched_banner}{reading_section}## 🎙️ Your 60-Second Elevator Pitch for {company}
> {pitch}

---

## 💡 Likely Interview Questions & Your Best Answers

{q_and_a_md}

---

## ⭐ Top STAR Stories From Your Resume (`master-resume.md`)

| Story | Role & Company | Key Metric / Proof Point | When to Use It |
| :--- | :--- | :--- | :--- |
{star_table_md}{matched_sb_section}

---

## 🤖 How to Frame Your Agentic AI (Claude Code / Gemini) Superpower
If asked about coding vs. AI tooling, lean into your systems and validation foundation:
- *"What makes AI coding agents genuinely effective in production is knowing **how complex systems fail**, **how to write unambiguous technical requirements**, and **how to verify every edge case**. That lets us specify, test, and ship dependable internal tools dramatically faster."*

---

## ❓ High-Impact Questions to Ask {company}
1. *"What does a successful first 60–90 days look like for the person stepping into this {role} role?"*
2. *"I noticed the job description specifically highlights modern AI tools / Claude—how is the team currently using AI today, and where do you see the biggest opportunity to automate workflows next?"*
3. *"What are the toughest technical, integration, or quality bottlenecks the team is currently navigating as you scale?"*
"""

    prep_path = app_dir / "interview-prep.md"
    prep_path.write_text(prep_md, encoding="utf-8")
    return prep_path


def ensure_interviews_list(app: dict) -> list:
    """
    Ensure `app["interviews"]` is a list of round dicts.
    If missing, backfill Round 1 from `app["interview_action"]` when present.
    """
    existing = app.get("interviews")
    if isinstance(existing, list):
        return existing
    ia = app.get("interview_action") or {}
    rounds: list = []
    if ia.get("sender") or ia.get("subject") or ia.get("scheduled_datetime"):
        sched = (ia.get("scheduled_datetime") or "").strip()
        links = ia.get("scheduling_links") or []
        rounds.append({
            "id": f"rnd-{uuid.uuid4().hex[:8]}" if "uuid" in globals() else "rnd-1",
            "round": 1,
            "title": ia.get("subject") or "Round 1 — Initial Interview",
            "status": "Scheduled" if sched else "Needs Scheduling",
            "scheduled_datetime": sched,
            "format": "MS Teams" if any("teams.microsoft.com" in u for u in links) else ("Video / Phone"),
            "meeting_link": links[0] if links else "",
            "interviewers": ia.get("sender") or "",
            "prep": "",
            "notes": ia.get("snippet") or "",
            "message_id": ia.get("message_id") or "",
            "gmail_url": ia.get("gmail_url") or "",
            "created_at": ia.get("detected_at") or now_iso(),
            "updated_at": now_iso(),
        })
    app["interviews"] = rounds
    return rounds


_ROUND_DT_DATE_RE = re.compile(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),\s*(\d{4})")
_ROUND_DT_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})\s*(AM|PM)", re.IGNORECASE)
_ROUND_AUTO_COMPLETE_GRACE = datetime.timedelta(hours=1)


def _round_end_datetime(sched: str) -> Optional[datetime.datetime]:
    """
    Best-effort parse of labels like `Fri, Dec 18, 2026 @ 11:00 AM - 11:30 AM MST` into the
    (naive, local-time) END of the interview. Returns None for placeholders such as
    `Confirmed (see invite)`. Date-only labels end at 11:59 PM that day.
    """
    m = _ROUND_DT_DATE_RE.search(sched or "")
    if not m:
        return None
    try:
        month = datetime.datetime.strptime(m.group(1)[:3].title(), "%b").month
        day_dt = datetime.datetime(int(m.group(3)), month, int(m.group(2)))
    except ValueError:
        return None
    times = _ROUND_DT_TIME_RE.findall((sched or "")[m.end():])
    if not times:
        return day_dt.replace(hour=23, minute=59)
    hh, mm, ap = times[-1]
    hour = int(hh) % 12 + (12 if ap.upper() == "PM" else 0)
    return day_dt.replace(hour=hour, minute=int(mm))


def auto_complete_past_rounds(rounds: list, now: Optional[datetime.datetime] = None) -> bool:
    """Mark `Scheduled` rounds whose parsed end time has passed as `Completed`. Returns True if changed."""
    now = now or datetime.datetime.now()
    changed = False
    for r in rounds:
        if (r.get("status") or "").lower() != "scheduled":
            continue
        end = _round_end_datetime(r.get("scheduled_datetime") or "")
        if end and now > end + _ROUND_AUTO_COMPLETE_GRACE:
            r["status"] = "Completed"
            r["auto_completed"] = True
            r["updated_at"] = now_iso()
            changed = True
    return changed


def sync_interview_action_summary(app: dict) -> dict:
    """
    Keep `app["interview_action"]` synchronized with the latest active round in `app["interviews"]`
    so the sidebar Action Queue, pipeline cards, and banner always reflect the current round.
    """
    rounds = ensure_interviews_list(app)
    ia = app.setdefault("interview_action", {})
    if not rounds:
        return ia
    auto_complete_past_rounds(rounds)

    # Prefer latest Scheduled, else latest Needs Scheduling, else latest Completed
    scheduled = [r for r in rounds if (r.get("status") or "").lower() == "scheduled"]
    pending = [r for r in rounds if (r.get("status") or "").lower() in ("needs scheduling", "action required")]
    active = scheduled[-1] if scheduled else (pending[-1] if pending else rounds[-1])

    r_num = active.get("round") or len(rounds)
    r_status = (active.get("status") or "").lower()
    sched_dt = (active.get("scheduled_datetime") or "").strip()

    ia["active_round"] = r_num
    ia["total_rounds"] = len(rounds)
    ia["round_status"] = r_status
    ia["scheduled_datetime"] = sched_dt
    if active.get("meeting_link"):
        ia["scheduling_links"] = [active["meeting_link"]]
    if active.get("interviewers"):
        ia["sender"] = active["interviewers"]
    if active.get("title"):
        ia["subject"] = active["title"]
    if active.get("gmail_url"):
        ia["gmail_url"] = active["gmail_url"]
    if active.get("message_id"):
        ia["message_id"] = active["message_id"]

    if r_status in ("needs scheduling", "action required"):
        ia["needs_action"] = True
        ia["status"] = f"Action Required: Schedule Round {r_num}" if r_num > 1 else "Action Required: Schedule Interview"
    elif r_status == "scheduled":
        ia["needs_action"] = False
        prefix = f"Round {r_num} Scheduled" if r_num > 1 else "Scheduled"
        ia["status"] = f"{prefix}: {sched_dt}" if sched_dt else prefix
    elif r_status == "on hold":
        ia["needs_action"] = False
        ia["status"] = f"Round {r_num} On Hold"
    else:
        ia["needs_action"] = False
        ia["status"] = f"Round {r_num} Completed"

    return ia


def pause_interview_rounds_on_hold(slug: str, note: str = "") -> Optional[dict]:
    """Pause pending interview rounds (`Needs Scheduling` / `Action Required`) when a role goes On Hold."""
    tracker = load_tracker()
    app = next((a for a in tracker.get("applications", []) if a.get("slug") == slug), None)
    if not app:
        return None

    clean_note = (note or "").strip()
    rounds = app.get("interviews") or []
    ts = now_iso()
    for r in rounds:
        if (r.get("status") or "").strip().lower() in ("needs scheduling", "action required"):
            r["status"] = "On Hold"
            r["updated_at"] = ts
            if clean_note:
                existing_notes = (r.get("notes") or "").strip()
                if clean_note not in existing_notes:
                    r["notes"] = f"{existing_notes}\n\nHold Note: {clean_note}".strip() if existing_notes else clean_note

    if rounds:
        ia = sync_interview_action_summary(app)
    else:
        ia = app.get("interview_action")
        if isinstance(ia, dict):
            ia["needs_action"] = False
            if (ia.get("status") or "").lower().startswith("action required"):
                ia["status"] = "Application On Hold"

    app["updated_at"] = ts
    save_tracker(tracker)
    return app.get("interview_action")


def process_interview_email_for_app(
    slug: str,
    subject: str,
    sender: str,
    body: str,
    gmail_url: str = "",
    timestamp: str = "",
    message_id: str = "",
) -> dict:
    """
    Triggered automatically when `gmail_sync.py` classifies an email as `interview`
    (or when simulated/triggered from the dashboard).
    Updates `tracker/applications.json` with `interview_action`, generates `interview-prep.md`,
    and prepares a ready-to-send reply email draft.
    """
    tracker = load_tracker()
    app = next((a for a in tracker.get("applications", []) if a.get("slug") == slug), None)
    if not app:
        raise ValueError(f"Application not found: {slug}")

    # Ignore automated Gmail emoji reaction emails (e.g. "👍 Name reacted via Gmail")
    if _is_gmail_emoji_reaction(subject, body):
        return sync_interview_action_summary(app)

    company = app.get("company", slug)
    role = app.get("role", "Role")
    scheduling_links = extract_scheduling_links(f"{subject}\n{body}")
    meeting_join_links = _extract_meeting_join_links(f"{subject}\n{body}")
    explicit_avail_req = detect_availability_request(f"{subject}\n{body}")
    combined_low = f"{subject or ''}\n{body or ''}".lower()
    has_confirmation_cue = any(
        p in combined_low
        for p in (
            "you are confirmed",
            "confirmed for a",
            "confirmed for your",
            "interview confirmation",
            "calendar invite",
            "*schedule:*",
            "has been scheduled",
            "is scheduled for",
            "we're scheduled",
            "we are scheduled",
            "scheduled to meet",
            "scheduled, ",
            "you are invited",
            "you're invited",
            "this is a zoom meeting",
            "join zoom meeting",
            "meeting id:",
            "invitation:",
        )
    )
    extracted_dt_preview = _extract_confirmed_datetime(subject, body)
    is_confirmation_email = (
        (has_confirmation_cue or (bool(meeting_join_links) and bool(extracted_dt_preview)))
        and not explicit_avail_req
    )
    asks_availability = explicit_avail_req or (
        len(scheduling_links) == 0 and len(meeting_join_links) == 0 and not has_confirmation_cue
    )

    draft_reply = generate_availability_reply_draft(
        company=company,
        role=role,
        sender=sender,
        subject=subject,
        scheduling_links=scheduling_links,
    )

    rounds = ensure_interviews_list(app)
    if message_id and any(r.get("message_id") == message_id for r in rounds):
        return sync_interview_action_summary(app)

    existing_ia = app.get("interview_action", {}) or {}
    existing_scheduled = (existing_ia.get("scheduled_datetime") or "").strip()
    already_scheduled = bool(existing_scheduled)

    # If a prior round is already scheduled/completed and this is a brand-new, NEWER interview email,
    # append a new round instead of overwriting Round 1. Never spawn a new round from an older historical email.
    incoming_ts = (timestamp or "").strip()
    latest_round_ts = max(((r.get("created_at") or "") for r in rounds), default="")
    is_older_email = bool(incoming_ts and latest_round_ts and incoming_ts <= latest_round_ts)

    is_new_round = (
        bool(rounds)
        and not is_older_email
        and not is_confirmation_email
        and all((r.get("status") or "").lower() in ("scheduled", "completed") for r in rounds)
    )

    existing_prep_path = Path(existing_ia.get("prep_sheet_path") or "")
    if (already_scheduled or is_new_round) and existing_prep_path.exists():
        prep_path = existing_prep_path
    else:
        prep_path = generate_interview_prep_sheet(
            slug=slug,
            company=company,
            role=role,
            sender=sender,
            email_subject=subject,
            email_body=body,
            scheduling_links=scheduling_links,
        )

    clean_snip = _clean_email_snippet(body, 280)
    interviewer_str = _extract_interviewer_from_body(body)
    fmt_str = (
        "MS Teams"
        if any("teams.microsoft.com" in u.lower() for u in meeting_join_links)
        else (
            "Zoom"
            if any("zoom.us" in u.lower() for u in meeting_join_links)
            else (
                "Google Meet"
                if any("meet.google.com" in u.lower() for u in meeting_join_links)
                else "Video / Phone"
            )
        )
    )

    if is_new_round:
        new_num = len(rounds) + 1
        rounds.append({
            "id": f"rnd-{new_num}-{len(rounds)+1}",
            "round": new_num,
            "title": subject or f"Round {new_num} Interview",
            "status": "Needs Scheduling",
            "scheduled_datetime": "",
            "format": fmt_str if meeting_join_links else ("MS Teams" if any("teams.microsoft.com" in u for u in scheduling_links) else "Video / Phone"),
            "meeting_link": scheduling_links[0] if scheduling_links else "",
            "interviewers": interviewer_str or sender,
            "prep": "",
            "notes": clean_snip,
            "message_id": message_id,
            "gmail_url": gmail_url,
            "created_at": timestamp or now_iso(),
            "updated_at": now_iso(),
        })
        app["interview_action"] = {
            **existing_ia,
            "detected_at": timestamp or now_iso(),
            "message_id": message_id,
            "sender": sender,
            "sender_email": _extract_sender_email(sender),
            "subject": subject,
            "snippet": clean_snip,
            "gmail_url": gmail_url,
            "scheduling_links": scheduling_links,
            "asks_for_availability": asks_availability,
            "draft_reply": draft_reply,
            "prep_sheet_path": str(prep_path),
        }
        sync_interview_action_summary(app)
    elif is_confirmation_email:
        confirmed_dt = _extract_confirmed_datetime(subject, body) or existing_scheduled or "Confirmed (see invite)"

        def _dt_start_key(dt_str: str) -> str:
            m_k = re.match(r"^([^@]+@\s*\d{1,2}:\d{2}\s*(?:AM|PM))", (dt_str or "").strip(), re.IGNORECASE)
            return re.sub(r"\s+", " ", m_k.group(1)).lower() if m_k else (dt_str or "").strip().lower()

        target_round = None
        for r in reversed(rounds):
            if (r.get("status") or "").lower() in ("needs scheduling", "action required", "on hold"):
                target_round = r
                break
        if target_round is None:
            latest_r = rounds[-1] if rounds else None
            diff_meeting = bool(
                latest_r
                and meeting_join_links
                and latest_r.get("meeting_link")
                and latest_r.get("meeting_link") != meeting_join_links[0]
            )
            prev_dt = (latest_r.get("scheduled_datetime") or "") if latest_r else ""
            same_start_slot = bool(prev_dt and confirmed_dt and _dt_start_key(prev_dt) == _dt_start_key(confirmed_dt))
            diff_dt = bool(
                latest_r
                and confirmed_dt
                and prev_dt
                and not same_start_slot
                and prev_dt != confirmed_dt
            )
            if latest_r is None or (latest_r.get("status") or "").lower() == "completed" or diff_meeting or diff_dt:
                new_num = len(rounds) + 1
                target_round = {
                    "id": f"rnd-{new_num}-{uuid.uuid4().hex[:6]}",
                    "round": new_num,
                    "title": subject or f"Round {new_num} Interview",
                    "created_at": timestamp or now_iso(),
                }
                rounds.append(target_round)
            else:
                target_round = latest_r

        if target_round is not None:
            target_round["status"] = "Scheduled"
            prev_round_dt = (target_round.get("scheduled_datetime") or "").strip()
            # Keep the richer time-range string (e.g. "11:45 AM - 12:15 PM MT") when two emails confirm the same start slot
            if not (prev_round_dt and len(prev_round_dt) > len(confirmed_dt) and _dt_start_key(prev_round_dt) == _dt_start_key(confirmed_dt)):
                target_round["scheduled_datetime"] = confirmed_dt
            if meeting_join_links:
                target_round["meeting_link"] = meeting_join_links[0]
                target_round["format"] = fmt_str
            if interviewer_str:
                short_name = interviewer_str.split(",", 1)[0].strip()
                target_round["interviewers"] = interviewer_str
                target_round["title"] = f"Round {target_round.get('round') or len(rounds)} — Virtual Interview with {short_name}"
            else:
                target_round["interviewers"] = target_round.get("interviewers") or sender
            target_round["notes"] = clean_snip or target_round.get("notes") or ""
            target_round["message_id"] = message_id
            target_round["gmail_url"] = gmail_url
            target_round["updated_at"] = now_iso()

        app["interview_action"] = {
            **existing_ia,
            "needs_action": False,
            "status": f"Scheduled: {confirmed_dt}",
            "detected_at": timestamp or now_iso(),
            "message_id": message_id,
            "sender": sender,
            "sender_email": _extract_sender_email(sender),
            "subject": subject,
            "snippet": clean_snip,
            "gmail_url": gmail_url,
            "scheduling_links": meeting_join_links or scheduling_links,
            "asks_for_availability": False,
            "prep_sheet_path": str(prep_path),
            "scheduled_datetime": confirmed_dt,
        }
        sync_interview_action_summary(app)
    else:
        interview_action = {
            "needs_action": False if already_scheduled else True,
            "status": f"Scheduled: {existing_scheduled}" if already_scheduled else "Action Required: Schedule Interview",
            "detected_at": timestamp or now_iso(),
            "message_id": message_id,
            "sender": sender,
            "sender_email": _extract_sender_email(sender),
            "subject": subject,
            "snippet": clean_snip,
            "gmail_url": gmail_url,
            "scheduling_links": scheduling_links,
            "asks_for_availability": asks_availability,
            "draft_reply": draft_reply,
            "prep_sheet_path": str(prep_path),
            "scheduled_datetime": existing_scheduled,
        }
        app["interview_action"] = interview_action
        if not rounds:
            ensure_interviews_list(app)
        elif rounds:
            if (rounds[-1].get("status") or "").lower() == "on hold":
                rounds[-1]["status"] = "Needs Scheduling"
                rounds[-1]["updated_at"] = now_iso()
            if gmail_url:
                rounds[-1]["gmail_url"] = gmail_url
            rounds[-1]["message_id"] = message_id or rounds[-1].get("message_id", "")
            if scheduling_links and not rounds[-1].get("meeting_link"):
                rounds[-1]["meeting_link"] = scheduling_links[0]
        sync_interview_action_summary(app)

    app["status"] = "Interviewing"
    app["updated_at"] = now_iso()
    save_tracker(tracker)
    return app["interview_action"]
