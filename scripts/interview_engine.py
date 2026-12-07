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
    "ashbyhq.com",
    "outlook.office365.com/owa/calendar",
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


def _extract_confirmed_datetime(subject: str, body: str) -> str:
    combined = f"{subject or ''}\n{body or ''}"
    m = re.search(
        r"\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)?[a-z]*,?\s*(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}(?:,\s*\d{4})?(?:\s*(?:@|at|,)?\s*\d{1,2}(?::\d{2})?\s*(?:AM|PM|am|pm)(?:\s*(?:MT|MST|MDT|ET|EST|EDT|PT|PST|PDT|CT|CST|CDT))?)?",
        combined,
    )
    return m.group(0).strip(" ,") if m else ""


def extract_scheduling_links(text: str) -> List[str]:
    """Extract scheduling, calendar booking, or video interview links from email text."""
    if not text:
        return []
    urls = re.findall(r"https?://[^\s<>\"')\]]+", text)
    found: List[str] = []
    for u in urls:
        clean_u = u.rstrip(".,;:!?")
        low = clean_u.lower()
        if any(dom in low for dom in BOOKING_DOMAINS) or any(
            kw in low for kw in ("/schedule", "/booking", "/interview", "/calendar", "calendly")
        ):
            if clean_u not in found:
                found.append(clean_u)
    return found


def detect_availability_request(text: str) -> bool:
    """Return True if the email asks the candidate to send available times/dates."""
    low = (text or "").lower()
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
    """Parse recent roles/employers and top impact bullets dynamically from master-resume.md."""
    text = resume_path.read_text(encoding="utf-8", errors="replace") if resume_path.exists() else ""
    roles: List[Tuple[str, str, str]] = []
    bullets: List[str] = []
    lines = text.splitlines()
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
        elif s.startswith("- ") and len(s) > 30:
            bullets.append(re.sub(r"\*\*(.+?)\*\*", r"\1", s[2:].strip()))
    return {"roles": roles[:4], "bullets": bullets[:6]}


def generate_interview_prep_sheet(
    slug: str,
    company: str,
    role: str,
    sender: str = "",
    email_subject: str = "",
    email_body: str = "",
    scheduling_links: Optional[List[str]] = None,
) -> Path:
    """
    Generate or refresh `applications/<slug>/interview-prep.md` tailored to the
    job description, role track, and candidate resume highlights.
    """
    app_dir = APPS_DIR / slug
    app_dir.mkdir(parents=True, exist_ok=True)
    jd_path = app_dir / "job-description.md"
    jd_text = jd_path.read_text(encoding="utf-8") if jd_path.exists() else ""
    resume_path = app_dir / "resume.md"
    if not resume_path.exists():
        resume_path = MASTER_MD_PATH

    highlights = _extract_resume_highlights(resume_path)
    roles_list: List[Tuple[str, str, str]] = list(highlights.get("roles") or [])
    bullets_list: List[str] = list(highlights.get("bullets") or [])
    recent_role, recent_comp, _ = roles_list[0] if roles_list else ("Senior Engineer", "my recent team", "")
    prior_comp = roles_list[1][1] if len(roles_list) > 1 else recent_comp
    b1 = bullets_list[0] if len(bullets_list) > 0 else "Led end-to-end systems implementation, reliability, and workflow automation."
    b2 = bullets_list[1] if len(bullets_list) > 1 else "Built repeatable validation checks and partner troubleshooting playbooks."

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
    if scheduling_links:
        links_md = "\n".join(f"- **[Click to Book Interview Slot]({u})** (`{u}`)" for u in scheduling_links)
        sched_banner = f"## 🚨 Scheduling Links Extracted from Email\n{links_md}\n\n"
    elif sender or email_subject:
        sched_banner = (
            f"## 📬 Latest Interview Correspondence\n"
            f"- **From:** {sender or 'Recruiting Team'}\n"
            f"- **Subject:** {email_subject or 'Interview Invitation'}\n\n"
        )

    q_and_a_md = "\n\n".join(
        f"### Q{idx + 1}: \"{q}\"\n- **Your Strategy:** {a}"
        for idx, (q, a) in enumerate(likely_questions)
    )

    star_rows: List[str] = []
    for idx, (r_title, r_comp, r_dates) in enumerate(roles_list[:4], 1):
        bullet_txt = bullets_list[idx - 1][:130] if idx - 1 < len(bullets_list) else f"Core systems, quality, and operational delivery in {r_title}"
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

{sched_banner}---

## 🎙️ Your 60-Second Elevator Pitch for {company}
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


def sync_interview_action_summary(app: dict) -> dict:
    """
    Keep `app["interview_action"]` synchronized with the latest active round in `app["interviews"]`
    so the sidebar Action Queue, pipeline cards, and banner always reflect the current round.
    """
    rounds = ensure_interviews_list(app)
    ia = app.setdefault("interview_action", {})
    if not rounds:
        return ia

    # Prefer latest Scheduled, else latest Needs Scheduling, else latest Completed
    scheduled = [r for r in rounds if (r.get("status") or "").lower() == "scheduled"]
    pending = [r for r in rounds if (r.get("status") or "").lower() in ("needs scheduling", "action required")]
    active = scheduled[-1] if scheduled else (pending[-1] if pending else rounds[-1])

    r_num = active.get("round") or len(rounds)
    r_status = (active.get("status") or "").lower()
    sched_dt = (active.get("scheduled_datetime") or "").strip()

    ia["active_round"] = r_num
    ia["total_rounds"] = len(rounds)
    ia["scheduled_datetime"] = sched_dt
    if active.get("meeting_link"):
        ia["scheduling_links"] = [active["meeting_link"]]
    if active.get("interviewers"):
        ia["sender"] = active["interviewers"]
    if active.get("title"):
        ia["subject"] = active["title"]
    if active.get("gmail_url"):
        ia["gmail_url"] = active["gmail_url"]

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

    company = app.get("company", slug)
    role = app.get("role", "Role")
    scheduling_links = extract_scheduling_links(f"{subject}\n{body}")
    asks_availability = detect_availability_request(f"{subject}\n{body}") or (len(scheduling_links) == 0)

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

    body_low = (body or "").lower()
    meeting_join_links = _extract_meeting_join_links(f"{subject}\n{body}")
    is_confirmation_email = any(
        p in body_low for p in (
            "you are confirmed",
            "confirmed for a",
            "interview confirmation",
            "calendar invite",
            "*schedule:*",
            "has been scheduled",
            "invitation:",
        )
    ) and not asks_availability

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

    if is_new_round:
        new_num = len(rounds) + 1
        rounds.append({
            "id": f"rnd-{new_num}-{len(rounds)+1}",
            "round": new_num,
            "title": subject or f"Round {new_num} Interview",
            "status": "Needs Scheduling",
            "scheduled_datetime": "",
            "format": "MS Teams" if any("teams.microsoft.com" in u for u in scheduling_links) else ("Video / Phone"),
            "meeting_link": scheduling_links[0] if scheduling_links else "",
            "interviewers": sender,
            "prep": "",
            "notes": (body or "").strip()[:280].replace("\r", " ").replace("\n", " "),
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
            "snippet": (body or "").strip()[:280].replace("\r", " ").replace("\n", " "),
            "gmail_url": gmail_url,
            "scheduling_links": scheduling_links,
            "asks_for_availability": asks_availability,
            "draft_reply": draft_reply,
            "prep_sheet_path": str(prep_path),
        }
        sync_interview_action_summary(app)
    elif is_confirmation_email:
        confirmed_dt = existing_scheduled or _extract_confirmed_datetime(subject, body) or "Confirmed (see invite)"
        target_round = None
        for r in reversed(rounds):
            if (r.get("status") or "").lower() in ("needs scheduling", "on hold"):
                target_round = r
                break
        if target_round is None and not rounds:
            target_round = {
                "id": "rnd-1-1",
                "round": 1,
                "title": subject or "Round 1 Interview",
                "created_at": timestamp or now_iso(),
            }
            rounds.append(target_round)
        if target_round is not None:
            target_round["status"] = "Scheduled"
            target_round["scheduled_datetime"] = confirmed_dt
            if meeting_join_links:
                target_round["meeting_link"] = meeting_join_links[0]
                if "teams.microsoft.com" in meeting_join_links[0]:
                    target_round["format"] = "MS Teams"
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
            "snippet": (body or "").strip()[:280].replace("\r", " ").replace("\n", " "),
            "gmail_url": gmail_url,
            "scheduling_links": scheduling_links,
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
            "snippet": (body or "").strip()[:280].replace("\r", " ").replace("\n", " "),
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
