#!/usr/bin/env python3
"""
Job Application Manager, ATS Fit Scorer, Timeline Engine, and Tracker.
Manages per-job folders in applications/<slug>/, computes keyword fit scores
against master/master-resume.md (and role-specific tracks), maintains a full
activity & email correspondence timeline (timeline.json + correspondence.md),
and keeps tracker/applications.json & tracker/tracker.csv in sync.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import json
import re
import uuid
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

from build_docs import build_application_docs

ROOT_DIR = Path(__file__).resolve().parent.parent
MASTER_MD_PATH = ROOT_DIR / "master" / "master-resume.md"
TRACKS_DIR = ROOT_DIR / "master" / "tracks"
COVER_TEMPLATE_PATH = ROOT_DIR / "master" / "cover-letter-template.md"
PROFILE_PATH = ROOT_DIR / "master" / "profile.json"
TRACKER_JSON_PATH = ROOT_DIR / "tracker" / "applications.json"
TRACKER_CSV_PATH = ROOT_DIR / "tracker" / "tracker.csv"
APPS_DIR = ROOT_DIR / "applications"

# Curated technical, platform, implementation, and leadership keywords for accurate ATS skill matching
CURATED_KEYWORDS = {
    "aws", "gcp", "google cloud", "azure", "docker", "kubernetes", "k8s", "terraform", "aws cdk",
    "jenkins", "github actions", "bitbucket pipelines", "gitflow", "ci/cd", "devops", "sre",
    "cloudops", "observability", "telemetry", "grafana", "prometheus", "mimir", "loki", "tempo",
    "opentelemetry", "datadog", "gitops", "alerting", "incident response", "rca", "root-cause analysis",
    "linux", "bash", "sql", "ms sql", "scalability", "architecture", "requirements", "troubleshooting",
    "qa", "quality assurance", "test automation", "selenium", "gauge", "regression testing",
    "load testing", "release management", "release engineering", "soc-ii", "soc 2", "gdpr", "compliance",
    "edtech", "oneroster", "lis", "sif", "sifworks", "lti", "sis", "lms", "canvas", "powerschool",
    "schoology", "blackboard", "google classroom", "data sync", "data integration", "interoperability",
    "implementation", "onboarding", "client onboarding", "customer onboarding", "data migration",
    "migration", "data imports", "go-live", "project management", "stakeholder", "escalation",
    "people management", "coaching", "training", "playbooks", "solutions", "integrations",
    "workflow", "customer success", "professional services", "enterprise",
    "saas", "agile", "scrum", "mentorship", "cross-functional", "tech lead", "staff", "lead",
    "director of technology", "it operations", "ai", "agentic ai", "claude code", "gemini",
    "typescript", "react native", "pwa", "jira",
}

# Bidirectional keyword synonyms and acronym expansions for robust ATS matching
KEYWORD_SYNONYMS: Dict[str, Set[str]] = {
    "qa": {"qa", "quality assurance"},
    "quality assurance": {"qa", "quality assurance"},
    "k8s": {"k8s", "kubernetes"},
    "kubernetes": {"k8s", "kubernetes"},
    "gcp": {"gcp", "google cloud", "google cloud platform"},
    "google cloud": {"gcp", "google cloud", "google cloud platform"},
    "soc-ii": {"soc-ii", "soc 2", "soc ii"},
    "soc 2": {"soc-ii", "soc 2", "soc ii"},
    "rca": {"rca", "root-cause analysis", "root cause analysis"},
    "root-cause analysis": {"rca", "root-cause analysis", "root cause analysis"},
    "root cause analysis": {"rca", "root-cause analysis", "root cause analysis"},
    "ci/cd": {"ci/cd", "continuous integration", "continuous delivery"},
    "continuous integration": {"ci/cd", "continuous integration", "continuous delivery"},
    "ms sql": {"ms sql", "sql server", "microsoft sql server", "mssql"},
    "ai": {"ai", "agentic ai", "artificial intelligence"},
    "agentic ai": {"ai", "agentic ai", "artificial intelligence"},
    "data sync": {"data sync", "data synchronization", "integration", "data integration"},
    "data integration": {"data integration", "data sync", "data synchronization", "interoperability", "data imports", "data migration"},
    "onboarding": {"onboarding", "client onboarding", "customer onboarding", "implementation"},
    "client onboarding": {"client onboarding", "onboarding", "customer onboarding"},
    "customer onboarding": {"customer onboarding", "onboarding", "client onboarding"},
    "implementation": {"implementation", "onboarding", "deployment", "go-live"},
    "data migration": {"data migration", "migration", "data sync", "data imports"},
    "migration": {"migration", "data migration", "migrations"},
    "data imports": {"data imports", "data integration", "data migration"},
    "people management": {"people management", "coaching", "mentorship", "team leadership", "mentor"},
    "coaching": {"coaching", "mentorship", "mentor", "coach"},
    "playbooks": {"playbooks", "playbook", "templates", "scalable processes"},
    "integrations": {"integrations", "integration", "interoperability", "apis"},
}

TRACK_LABELS = {
    "master": "Master Resume V3 (Canonical)",
    "sre-cloudops-resume": "CloudOps, Observability & SRE Track",
    "qa-release-leadership-resume": "QA Leadership & Release Engineering Track",
    "edtech-integration-resume": "Implementation, Onboarding & Systems Integration Track",
    "director-of-tech-resume": "Director of Technology / IT Ops Track",
}


def get_track_labels() -> Dict[str, str]:
    """Return built-in plus dynamically discovered track markdown files in master/tracks/."""
    labels = dict(TRACK_LABELS)
    if TRACKS_DIR.exists():
        for p in sorted(TRACKS_DIR.glob("*.md")):
            stem = p.stem
            if stem not in labels:
                pretty = stem.replace("-resume", "").replace("-", " ").replace("_", " ").strip().title()
                labels[stem] = f"{pretty} Track" if pretty else stem
    return labels


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return re.sub(r"-+", "-", slug)


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")


def extract_keywords(text: str) -> Set[str]:
    """Extract technical and domain keywords from a job description or resume."""
    lower = text.lower()
    found: Set[str] = set()
    for kw in CURATED_KEYWORDS:
        pattern = r"\b" + re.escape(kw) + r"\b"
        if re.search(pattern, lower):
            found.add(kw)

    for token in re.findall(r"\b[A-Z][A-Za-z0-9+/.-]{2,15}\b", text):
        t_low = token.lower().rstrip(".")
        if t_low in CURATED_KEYWORDS:
            found.add(t_low)
    return found


def analyze_fit(jd_text: str, resume_text: str) -> Dict:
    """Compare job description keywords against resume text and return fit score + breakdown."""
    jd_keywords = extract_keywords(jd_text)
    resume_lower = resume_text.lower()

    matched: List[str] = []
    missing: List[str] = []

    for kw in sorted(jd_keywords):
        syns = KEYWORD_SYNONYMS.get(kw, {kw})
        is_matched = False
        for s in syns:
            pattern = r"\b" + re.escape(s) + r"\b"
            if re.search(pattern, resume_lower):
                is_matched = True
                break
        if is_matched:
            matched.append(kw)
        else:
            missing.append(kw)

    if not jd_keywords:
        score = 75
    else:
        score = int(round((len(matched) / len(jd_keywords)) * 100))

    return {
        "fit_score": score,
        "total_jd_keywords": len(jd_keywords),
        "matched_keywords": matched,
        "missing_keywords": missing,
    }


def load_tracker() -> dict:
    if TRACKER_JSON_PATH.exists():
        return json.loads(TRACKER_JSON_PATH.read_text(encoding="utf-8"))
    return {"updated_at": now_iso(), "applications": []}


def save_tracker(data: dict) -> None:
    TRACKER_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = now_iso()
    TRACKER_JSON_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    fieldnames = [
        "slug", "company", "role", "status", "fit_score", "resume_track", "location",
        "salary_range", "job_url", "applied_date", "last_activity_at",
        "email_count", "drive_resume_url", "drive_cover_letter_url", "updated_at",
    ]
    with TRACKER_CSV_PATH.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for app in data.get("applications", []):
            row = {k: app.get(k, "") for k in fieldnames}
            writer.writerow(row)


def load_timeline(slug: str) -> List[dict]:
    app_dir = APPS_DIR / slug
    tl_path = app_dir / "timeline.json"
    if tl_path.exists():
        try:
            events = json.loads(tl_path.read_text(encoding="utf-8"))
            if isinstance(events, list):
                return events
        except Exception:
            pass
    return []


def save_timeline(slug: str, events: List[dict]) -> None:
    app_dir = APPS_DIR / slug
    app_dir.mkdir(parents=True, exist_ok=True)
    # Sort newest first for display, or chronological—let's keep chronological in file and sort in UI
    events_sorted = sorted(events, key=lambda e: e.get("timestamp", ""))
    (app_dir / "timeline.json").write_text(
        json.dumps(events_sorted, indent=2) + "\n", encoding="utf-8"
    )
    _write_correspondence_markdown(slug, events_sorted)


def _write_correspondence_markdown(slug: str, events: List[dict]) -> None:
    """Keep a clean, git-diffable Markdown log of all timeline events and emails."""
    app_dir = APPS_DIR / slug
    lines = [f"# Activity & Correspondence Timeline — `{slug}`\n"]
    for ev in reversed(events):
        ts = (ev.get("timestamp") or "")[:19].replace("T", " ")
        title = ev.get("title", "Event")
        cat = ev.get("category", ev.get("type", "info"))
        lines.append(f"## [{ts}] {title} (`{cat}`)")
        if ev.get("sender"):
            lines.append(f"- **From:** {ev['sender']}")
        if ev.get("gmail_url"):
            lines.append(f"- **Gmail Link:** [Open Thread in Gmail]({ev['gmail_url']})")
        if ev.get("summary"):
            lines.append(f"- **Summary:** {ev['summary']}")
        if ev.get("body"):
            lines.append("\n```text")
            lines.append(ev["body"].strip()[:2000])
            lines.append("```")
        lines.append("")
    (app_dir / "correspondence.md").write_text("\n".join(lines).strip() + "\n", encoding="utf-8")


def add_timeline_event(
    slug: str,
    event_type: str,
    title: str,
    summary: str = "",
    body: str = "",
    category: str = "note",
    timestamp: Optional[str] = None,
    sender: str = "",
    gmail_url: str = "",
    message_id: str = "",
    new_status: Optional[str] = None,
) -> dict:
    """Add an event to an application's timeline (deduplicating by message_id if present)."""
    events = load_timeline(slug)
    if message_id and any(e.get("message_id") == message_id for e in events):
        return next(e for e in events if e.get("message_id") == message_id)

    ts = timestamp or now_iso()
    event = {
        "id": message_id or f"evt-{uuid.uuid4().hex[:10]}",
        "message_id": message_id,
        "timestamp": ts,
        "type": event_type,          # created | status_change | email | outreach | interview | note | document
        "category": category,        # confirmation | recruiter | interview | assessment | rejection | offer | portal | note
        "title": title,
        "summary": summary,
        "body": body,
        "sender": sender,
        "gmail_url": gmail_url,
    }
    if new_status:
        tracker_pre = load_tracker()
        for app in tracker_pre.get("applications", []):
            if app.get("slug") == slug:
                prev_status = str(app.get("status") or "").strip()
                if prev_status and prev_status != new_status:
                    event["previous_status"] = prev_status
                    event["new_status"] = new_status
                break
    events.append(event)
    save_timeline(slug, events)

    # Sync tracker metadata (email_count, last_activity_at, status, applied_date)
    tracker = load_tracker()
    for app in tracker.get("applications", []):
        if app.get("slug") == slug:
            email_events = [e for e in events if e.get("type") == "email"]
            app["email_count"] = len(email_events)
            app["event_count"] = len(events)
            latest_ts = max((e.get("timestamp", "") for e in events), default=ts)
            app["last_activity_at"] = latest_ts
            if new_status:
                app["status"] = new_status
                if new_status.lower() == "applied" and not app.get("applied_date"):
                    app["applied_date"] = ts[:10]
            if category == "confirmation" and not app.get("applied_date"):
                app["applied_date"] = ts[:10]
            app["updated_at"] = now_iso()
            break
    save_tracker(tracker)
    return event


def delete_timeline_event(slug: str, event_id: str) -> dict:
    """Remove a timeline event from an application and sync correspondence/tracker metadata."""
    clean_slug = (slug or "").strip()
    clean_id = (event_id or "").strip()
    if not clean_slug or not clean_id or ".." in clean_slug or "/" in clean_slug or not (APPS_DIR / clean_slug).exists():
        return {"ok": False, "error": "Application or event_id not found"}

    events = load_timeline(clean_slug)
    removed = None
    remaining: List[dict] = []
    for e in events:
        if removed is None and (e.get("id") == clean_id or (e.get("message_id") and e.get("message_id") == clean_id)):
            removed = e
        else:
            remaining.append(e)

    if removed is None:
        return {"ok": False, "error": "Timeline event not found"}

    save_timeline(clean_slug, remaining)

    tracker = load_tracker()
    updated_app = None
    reverted_status = ""
    for app in tracker.get("applications", []):
        if app.get("slug") == clean_slug:
            app["email_count"] = sum(1 for e in remaining if e.get("type") == "email")
            app["event_count"] = len(remaining)
            app["last_activity_at"] = max(
                (e.get("timestamp", "") for e in remaining),
                default=app.get("applied_date") or "",
            )
            prev_st = removed.get("previous_status")
            set_st = removed.get("new_status")
            rem_ts = removed.get("timestamp", "")
            if prev_st and set_st and app.get("status") == set_st:
                later_same_status = any(
                    e.get("new_status") == set_st and (e.get("timestamp", "") >= rem_ts)
                    for e in remaining
                )
                if not later_same_status:
                    app["status"] = prev_st
                    reverted_status = prev_st
            app["updated_at"] = now_iso()
            updated_app = app
            break

    save_tracker(tracker)
    return {
        "ok": True,
        "deleted": removed,
        "timeline": remaining,
        "application": updated_app,
        "reverted_status": reverted_status,
    }


def choose_best_track(role: str, company: str, jd_text: str) -> tuple[str, str]:
    """Return (track_id, resume_markdown) best suited for the role & job description."""
    master_resume = MASTER_MD_PATH.read_text(encoding="utf-8") if MASTER_MD_PATH.exists() else ""
    best_id = "master"
    best_content = master_resume
    best_score = analyze_fit(jd_text, master_resume)["fit_score"]

    role_low = f"{role} {company}".lower()
    jd_low = f"{role} {jd_text}".lower()

    if TRACKS_DIR.exists():
        for tpath in sorted(TRACKS_DIR.glob("*.md")):
            stem = tpath.stem
            tcontent = tpath.read_text(encoding="utf-8")
            tscore = float(analyze_fit(jd_text, tcontent)["fit_score"])

            if "edtech" in stem:
                if any(w in role_low for w in ("onboarding", "implementation", "solutions", "client", "customer", "professional services", "integration", "edtech", "sis", "lms", "oneroster", "migration", "deployment", "consultant")):
                    tscore += 25
                jd_hits = sum(1 for w in ("onboarding", "implementation", "client", "migration", "go-live", "data import", "edtech", "oneroster", "sis", "lms", "training", "escalation", "customer") if w in jd_low)
                tscore += min(16, jd_hits * 2)
            elif "qa-release" in stem:
                if any(w in role_low for w in ("qa", "quality", "test", "validation", "release", "gatekeeper")):
                    tscore += 25
                jd_hits = sum(1 for w in ("qa", "quality assurance", "test automation", "selenium", "playwright", "regression", "release") if w in jd_low)
                tscore += min(16, jd_hits * 2)
            elif "sre-cloudops" in stem:
                if any(w in role_low for w in ("cloudops", "observability", "sre", "site reliability", "reliability", "telemetry", "devops", "monitoring", "platform", "infrastructure")):
                    tscore += 25
                jd_hits = sum(1 for w in ("sre", "cloudops", "observability", "grafana", "datadog", "kubernetes", "terraform", "pagerduty", "slo", "sli") if w in jd_low)
                tscore += min(16, jd_hits * 2)
            elif "director" in stem:
                has_impl_or_qa = any(w in role_low for w in ("implementation", "onboarding", "qa", "quality"))
                if not has_impl_or_qa and any(w in role_low for w in ("director", "it operations", "campus", "head of it", "vp of it")):
                    tscore += 25

            if tscore > best_score:
                best_score = tscore
                best_id = stem
                best_content = tcontent
    return best_id, best_content


def _extract_qa_highlights(limit: int = 3) -> List[str]:
    """Read top career accomplishments from master/master-resume.md without hardcoding employers."""
    if not MASTER_MD_PATH.exists():
        return []
    md = MASTER_MD_PATH.read_text(encoding="utf-8", errors="replace")
    exp = md.split("## Professional Experience", 1)[1] if "## Professional Experience" in md else md
    for stop in ("\n## Education", "\n## Key Personal Projects"):
        if stop in exp:
            exp = exp.split(stop, 1)[0]
    bullets = [
        re.sub(r"\s+", " ", b.strip())
        for b in re.findall(r"^\s*(?:[-*]|\u2022)\s+(.+)", exp, flags=re.M)
        if len(b.strip()) > 30
    ]
    return bullets[:limit]


def _build_initial_qa_responses(
    company: str,
    role: str,
    selected_track: str,
    matched_keywords: list[str],
) -> str:
    """Generate role- and track-tailored initial Q&A talking points grounded in master/master-resume.md."""
    r_low = (role or "").lower()
    kw_str = ", ".join(matched_keywords[:6]) if matched_keywords else "systems integration, quality, and reliability"

    is_impl = any(k in r_low for k in ("implementation", "onboarding", "solutions", "support", "integration", "configuration")) or selected_track == "edtech-integration-resume"
    is_qa = any(k in r_low for k in ("qa", "quality", "test", "validation", "release")) or selected_track == "qa-release-leadership-resume"

    highlights = _extract_qa_highlights(limit=3)
    hl_bullets = "\n".join(f"- {b}" for b in highlights) if highlights else (
        f"- End-to-end technical ownership across {kw_str}, translating customer and operational requirements into reliable execution."
    )

    if is_impl and not is_qa:
        why_company = (
            f"- {company}'s focus on {role} aligns directly with what I enjoy most: going deep into a complex SaaS product, "
            f"diagnosing ambiguous integration or configuration issues from first principles, and helping customers get real value fast.\n"
            f"- Opportunity to contribute across {kw_str} while turning recurring customer friction into durable playbooks and product feedback."
        )
        why_fit = (
            f"- **Customer-Facing SaaS Implementation & Integration Ownership:** "
            f"Track record leading full-cycle customer onboarding, schema mapping, staging validation, and go-live cutovers.\n"
            f"- **Self-Sufficient Technical Discovery & Troubleshooting:** Comfortable digging into logs, SQL, APIs, and system behavior independently "
            f"to separate configuration/data issues from true product defects before escalating.\n"
            f"{hl_bullets}"
        )
        questions = (
            f"- What separates someone who merely follows a checklist from someone who truly excels as a {role} at {company}?\n"
            f"- Where do customers most commonly get stuck during onboarding or configuration today (data mapping, integrations, or workflow design)?\n"
            f"- How does {company} feed recurring implementation or support patterns back to Product and Engineering?"
        )
    elif is_qa:
        why_company = (
            f"- {company}'s {role} role brings together formal release-gate ownership, practical test strategy, and quality engineering across {kw_str}.\n"
            f"- Excited to partner closely with Product and Engineering so releases ship fast without sacrificing customer trust."
        )
        why_fit = (
            f"- **Release Gatekeeper & QA Leadership:** Proven ownership of go/no-go release sign-off, PRD testability reviews, and E2E test automation.\n"
            f"- **Production Observability & Telemetry:** Experienced connecting monitoring, alerting, and real customer telemetry back into pre-release quality gates.\n"
            f"{hl_bullets}"
        )
        questions = (
            f"- What does release readiness and go/no-go ownership look like for {role} at {company} today?\n"
            f"- What is the biggest quality or test-automation bottleneck your team wants solved in the first 90 days?\n"
            f"- How is the team currently thinking about automated validation and test governance?"
        )
    else:
        why_company = (
            f"- {company}'s {role} role sits squarely in my wheelhouse across {kw_str}, combining operational reliability with practical automation.\n"
            f"- Excited to apply systems architecture, observability, and release discipline to help {company} scale cleanly."
        )
        why_fit = (
            f"- **CloudOps, Observability & Automation Ownership:** Experience driving telemetry standardization, GitOps workflows, and alert hygiene across cloud environments.\n"
            f"- **Calm Incident Triage & Cross-Functional Ownership:** Proven track record diagnosing complex distributed failures and preventing recurring regressions.\n"
            f"{hl_bullets}"
        )
        questions = (
            f"- What are the biggest reliability, observability, or automation priorities for {role} in the first 90 days?\n"
            f"- Where does the team see the most operational toil or alert noise today?\n"
            f"- How are Engineering and Ops teams partnering on incident prevention and automation?"
        )

    return (
        f"# Application Q&A & Interview Prep — {company} ({role})\n\n"
        f"## Why {company}?\n{why_company}\n\n"
        f"## Why are you a strong fit for {role}?\n{why_fit}\n\n"
        f"## Questions for the Interviewer\n{questions}\n"
    )


def create_or_update_application(
    company: str,
    role: str,
    job_url: str = "",
    location: str = "Remote",
    salary_range: str = "",
    jd_text: str = "",
    status: str = "Tailoring",
    applied_date: str = "",
    resume_track: str = "",
    auto_tailor: bool = True,
    progress_cb: Optional[Callable[[str, str, int, str], None]] = None,
) -> dict:
    from resume_tailor import (
        _emit_progress,
        extract_salary_from_text,
        fetch_job_posting_from_url,
        merge_job_descriptions,
        tailor_resume_and_cover_letter,
    )

    slug = slugify(f"{company}-{role}")
    _emit_progress(progress_cb, "init", "Initializing application workspace", 8, f"Creating applications/{slug}/...")
    app_dir = APPS_DIR / slug
    is_new = not app_dir.exists()
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "exports").mkdir(parents=True, exist_ok=True)

    cover_template = COVER_TEMPLATE_PATH.read_text(encoding="utf-8") if COVER_TEMPLATE_PATH.exists() else ""

    clean_pasted = (jd_text or "").strip()
    if job_url and (not clean_pasted or len(clean_pasted) < 300):
        _emit_progress(progress_cb, "fetch_jd", "Fetching job posting & salary details", 16, "Retrieving posting details from job URL...")
        fetched = fetch_job_posting_from_url(job_url)
        if fetched.get("ok") and fetched.get("jd_text"):
            clean_pasted = merge_job_descriptions(clean_pasted, fetched["jd_text"])
            if not salary_range and fetched.get("salary_range"):
                salary_range = fetched["salary_range"]
            if (not location or location == "Remote") and fetched.get("location"):
                location = fetched["location"]
    else:
        _emit_progress(progress_cb, "fetch_jd", "Capturing job description & compensation", 16, "Processing job description & compensation range...")

    if not salary_range and clean_pasted:
        salary_range = extract_salary_from_text(clean_pasted)

    jd_path = app_dir / "job-description.md"
    if clean_pasted or not jd_path.exists():
        jd_header = (
            f"# {role} — {company}\n"
            f"- **URL:** {job_url or 'N/A'}\n"
            f"- **Location:** {location}\n"
            f"- **Salary Range:** {salary_range or 'Not listed'}\n"
            f"- **Captured:** {now_iso()[:10]}\n\n"
            f"## Job Description\n\n"
            f"{clean_pasted or '*(Paste the full job description here to run ATS keyword & fit analysis.)*'}\n"
        )
        jd_path.write_text(jd_header, encoding="utf-8")

    current_jd = jd_path.read_text(encoding="utf-8")

    # Select or preserve track resume
    selected_track, track_md = choose_best_track(role, company, current_jd)
    if resume_track:
        selected_track = resume_track
        tfile = TRACKS_DIR / f"{resume_track}.md"
        if tfile.exists():
            track_md = tfile.read_text(encoding="utf-8")
        elif MASTER_MD_PATH.exists():
            track_md = MASTER_MD_PATH.read_text(encoding="utf-8")

    _emit_progress(
        progress_cb,
        "select_track",
        "Selecting optimal resume track",
        26,
        f"Selected track: {TRACK_LABELS.get(selected_track, selected_track)}",
    )

    research_path = app_dir / "company-research.md"
    if not research_path.exists():
        _emit_progress(progress_cb, "company_research", "Researching company & role context", 36, f"Gathering public profile & product context for {company}...")
        from company_researcher import generate_company_research
        research_md = generate_company_research(
            company=company,
            role=role,
            job_url=job_url,
            jd_text=current_jd,
            timeline_events=load_timeline(slug),
            use_web=True,
        )
        research_path.write_text(research_md, encoding="utf-8")
    else:
        _emit_progress(progress_cb, "company_research", "Researching company & role context", 36, "Loaded existing company research.")
        research_md = research_path.read_text(encoding="utf-8")

    resume_path = app_dir / "resume.md"
    cover_path = app_dir / "cover-letter.md"
    has_real_jd = "paste the full job description here" not in current_jd.lower() and len(clean_pasted) >= 80

    if (not resume_path.exists() or not cover_path.exists()):
        if auto_tailor and has_real_jd:
            _emit_progress(progress_cb, "tailor_resume", "Creating custom resume & cover letter", 46, "Preparing AI tailoring context from master resume...")
            master_md = MASTER_MD_PATH.read_text(encoding="utf-8") if MASTER_MD_PATH.exists() else ""
            tailored = tailor_resume_and_cover_letter(
                company=company,
                role=role,
                jd_text=clean_pasted or current_jd,
                selected_track=selected_track,
                base_resume_md=track_md,
                company_research_md=research_md,
                master_resume_md=master_md,
                use_ai=True,
                progress_cb=progress_cb,
            )
            if not resume_path.exists():
                resume_path.write_text(tailored["resume_md"], encoding="utf-8")
            if not cover_path.exists():
                cover_path.write_text(tailored["cover_letter_md"], encoding="utf-8")
            _emit_progress(progress_cb, "tailor_cover", "Saved custom resume & cover letter", 78, "Custom resume and cover letter written to workspace.")
        else:
            if not resume_path.exists():
                _emit_progress(progress_cb, "tailor_resume", "Creating custom resume", 58, f"Initializing resume from {TRACK_LABELS.get(selected_track, selected_track)}...")
                resume_path.write_text(track_md, encoding="utf-8")
            if not cover_path.exists():
                _emit_progress(progress_cb, "tailor_cover", "Creating custom cover letter", 74, f"Preparing cover letter template for {company}...")
                today_str = datetime.date.today().strftime("%B %d, %Y")
                rendered_cover = (
                    cover_template.replace("{{DATE}}", today_str)
                    .replace("{{COMPANY}}", company)
                    .replace("{{ROLE}}", role)
                )
                cover_path.write_text(rendered_cover, encoding="utf-8")
    else:
        _emit_progress(progress_cb, "tailor_cover", "Using existing tailored documents", 78, "Existing resume and cover letter preserved.")

    _emit_progress(progress_cb, "ats_fit", "Computing ATS keyword fit & Q&A prep", 84, "Analyzing keyword match and drafting Q&A responses...")
    current_resume = resume_path.read_text(encoding="utf-8")
    fit = analyze_fit(current_jd, current_resume)

    analysis_path = app_dir / "analysis.md"
    matched_str = ", ".join(f"`{k}`" for k in fit["matched_keywords"]) or "None detected yet"
    missing_str = ", ".join(f"`{k}`" for k in fit["missing_keywords"]) or "None — 100% matched!"

    analysis_md = f"""# Fit & Tailoring Analysis: {company} — {role}

- **ATS Keyword Fit Score:** **{fit['fit_score']}%** ({len(fit['matched_keywords'])}/{fit['total_jd_keywords']} key terms matched)
- **Selected Base Track:** `{TRACK_LABELS.get(selected_track, selected_track)}`
- **Matched Keywords:** {matched_str}
- **Missing / Opportunity Keywords:** {missing_str}

## Tailoring Checklist
- [ ] Align Summary section with **{role}** headline and core domain requirements at **{company}**.
- [ ] Naturally incorporate missing keywords (where truthful to your experience) into top experience bullets.
- [ ] Reorder bullet points under recent roles so the most relevant achievements appear first.
- [ ] Customize cover letter opening and impact story for **{company}**.
"""
    analysis_path.write_text(analysis_md, encoding="utf-8")

    qa_path = app_dir / "qa-responses.md"
    if not qa_path.exists():
        qa_path.write_text(
            _build_initial_qa_responses(company, role, selected_track, fit["matched_keywords"]),
            encoding="utf-8",
        )

    _emit_progress(progress_cb, "build_exports", "Exporting HTML, DOCX & PDF files", 91, "Compiling formatted resume and cover letter downloads...")
    exports = build_application_docs(slug)

    _emit_progress(progress_cb, "finalize", "Saving tracker & opening workspace", 97, f"Recording {fit['fit_score']}% ATS fit score in pipeline tracker...")
    tracker = load_tracker()
    apps = tracker.setdefault("applications", [])
    existing = next((a for a in apps if a.get("slug") == slug), None)

    events = load_timeline(slug)
    email_count = len([e for e in events if e.get("type") == "email"])
    final_status = existing.get("status", status) if existing else status
    final_applied_date = (
        applied_date
        or (existing.get("applied_date", "") if existing else "")
        or (now_iso()[:10] if final_status.lower() == "applied" else "")
    )

    record = {
        "slug": slug,
        "company": company,
        "role": role,
        "status": final_status,
        "fit_score": fit["fit_score"],
        "resume_track": existing.get("resume_track", selected_track) if existing and not resume_track else selected_track,
        "matched_keywords": fit["matched_keywords"],
        "missing_keywords": fit["missing_keywords"],
        "location": location,
        "salary_range": salary_range,
        "job_url": job_url or (existing.get("job_url", "") if existing else ""),
        "applied_date": final_applied_date,
        "last_activity_at": existing.get("last_activity_at", now_iso()) if existing else now_iso(),
        "email_count": email_count,
        "event_count": len(events),
        "drive_resume_url": existing.get("drive_resume_url", "") if existing else "",
        "drive_cover_letter_url": existing.get("drive_cover_letter_url", "") if existing else "",
        "exports": exports,
        "updated_at": now_iso(),
    }

    if existing:
        existing.update(record)
    else:
        apps.insert(0, record)

    save_tracker(tracker)

    if is_new or not events:
        add_timeline_event(
            slug=slug,
            event_type="created",
            category="portal",
            title=f"Application Workspace Created ({fit['fit_score']}% ATS Fit)",
            summary=f"Initialized with '{TRACK_LABELS.get(selected_track, selected_track)}' and compiled PDF/DOCX exports.",
        )
        if final_status.lower() == "applied":
            add_timeline_event(
                slug=slug,
                event_type="status_change",
                category="confirmation",
                title=f"Applied to {company} — {role}",
                summary=f"Status set to Applied ({final_applied_date or now_iso()[:10]}).",
                timestamp=f"{final_applied_date}T12:00:00" if final_applied_date and len(final_applied_date) == 10 else now_iso(),
            )

    return load_application_record(slug)


def load_application_record(slug: str) -> dict:
    tracker = load_tracker()
    return next((a for a in tracker.get("applications", []) if a.get("slug") == slug), {})


def permanently_delete_application(slug: str) -> dict:
    """
    Permanently delete an application everywhere:
      1. Move any linked Google Drive resume/cover-letter docs to Trash.
      2. Remove applications/<slug>/ from disk.
      3. Remove from tracker/applications.json, tracker/tracker.csv, and sync_state.json.
      4. Regenerate unemployment work search reports.
      5. Commit and push the deletion to GitHub.
    """
    import os
    import shutil
    import subprocess
    from gdrive_sync import trash_drive_file
    from slack_notify import load_sync_state, save_sync_state

    tracker = load_tracker()
    existing = next((a for a in tracker.get("applications", []) if a.get("slug") == slug), None)
    company = (existing or {}).get("company") or slug
    role = (existing or {}).get("role") or ""

    drive_results = []
    if existing:
        for key in ("drive_resume_url", "drive_cover_letter_url"):
            url = (existing.get(key) or "").strip()
            if url:
                drive_results.append({"field": key, **trash_drive_file(url)})

    app_dir = APPS_DIR / slug
    removed_dir = False
    if app_dir.exists():
        shutil.rmtree(app_dir, ignore_errors=True)
        removed_dir = True

    tracker["applications"] = [a for a in tracker.get("applications", []) if a.get("slug") != slug]
    save_tracker(tracker)

    sync_state = load_sync_state()
    sync_state["slack_history"] = [
        h for h in sync_state.get("slack_history", []) if h.get("slug") != slug
    ]
    save_sync_state(sync_state)

    try:
        subprocess.run(
            ["python3", str(ROOT_DIR / "scripts" / "unemployment_report.py")],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            timeout=15,
        )
    except Exception:
        pass

    git_status = "skipped"
    try:
        origin_url = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        if os.environ.get("JOBSEARCH_NO_BG") == "1" or "job-search-starter" in origin_url:
            git_status = "skipped (local mode)"
        else:
            subprocess.run(["git", "add", "-A"], cwd=str(ROOT_DIR), check=True, capture_output=True, text=True, timeout=15)
            commit_msg = f"Permanently delete {company} ({slug})"
            subprocess.run(["git", "commit", "-m", commit_msg], cwd=str(ROOT_DIR), check=True, capture_output=True, text=True, timeout=15)
            subprocess.run(["git", "push", "origin", "main"], cwd=str(ROOT_DIR), check=True, capture_output=True, text=True, timeout=30)
            git_status = "pushed"
    except Exception as exc:
        git_status = f"warning: {exc}"

    return {
        "ok": True,
        "slug": slug,
        "company": company,
        "role": role,
        "removed_dir": removed_dir,
        "drive_results": drive_results,
        "git_status": git_status,
    }


def switch_application_track(slug: str, track_id: str) -> dict:
    """Replace an application's resume.md with the chosen track template and rescore."""
    app_dir = APPS_DIR / slug
    if not app_dir.exists():
        raise FileNotFoundError(f"Application {slug} not found")

    if track_id == "master":
        src = MASTER_MD_PATH
    else:
        src = TRACKS_DIR / f"{track_id}.md"
    if not src.exists():
        raise FileNotFoundError(f"Track file not found: {src}")

    (app_dir / "resume.md").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    tracker = load_tracker()
    for a in tracker.get("applications", []):
        if a.get("slug") == slug:
            a["resume_track"] = track_id
    save_tracker(tracker)

    updated = rescore_application(slug)
    add_timeline_event(
        slug=slug,
        event_type="document",
        category="note",
        title=f"Switched Base Resume to {TRACK_LABELS.get(track_id, track_id)}",
        summary=f"Rebuilt PDF & DOCX exports (New ATS Fit Score: {updated.get('fit_score')}%).",
    )
    return updated


def rescore_application(slug: str) -> dict:
    """Recalculate fit score after editing resume.md or job-description.md and rebuild exports."""
    app_dir = APPS_DIR / slug
    if not app_dir.exists():
        raise FileNotFoundError(f"Application {slug} not found")

    tracker = load_tracker()
    existing = next((a for a in tracker.get("applications", []) if a.get("slug") == slug), None)
    if not existing:
        raise ValueError(f"Application {slug} not found in tracker")

    jd_text = (app_dir / "job-description.md").read_text(encoding="utf-8")
    resume_text = (app_dir / "resume.md").read_text(encoding="utf-8")
    fit = analyze_fit(jd_text, resume_text)

    exports = build_application_docs(slug)
    events = load_timeline(slug)
    existing["fit_score"] = fit["fit_score"]
    existing["matched_keywords"] = fit["matched_keywords"]
    existing["missing_keywords"] = fit["missing_keywords"]
    existing["email_count"] = len([e for e in events if e.get("type") == "email"])
    existing["event_count"] = len(events)
    existing["exports"] = exports
    existing["updated_at"] = now_iso()

    track_id = existing.get("resume_track", "master")
    matched_str = ", ".join(f"`{k}`" for k in fit["matched_keywords"]) or "None detected yet"
    missing_str = ", ".join(f"`{k}`" for k in fit["missing_keywords"]) or "None — 100% matched!"
    analysis_md = f"""# Fit & Tailoring Analysis: {existing['company']} — {existing['role']}

- **ATS Keyword Fit Score:** **{fit['fit_score']}%** ({len(fit['matched_keywords'])}/{fit['total_jd_keywords']} key terms matched)
- **Selected Base Track:** `{TRACK_LABELS.get(track_id, track_id)}`
- **Matched Keywords:** {matched_str}
- **Missing / Opportunity Keywords:** {missing_str}
"""
    (app_dir / "analysis.md").write_text(analysis_md, encoding="utf-8")
    save_tracker(tracker)
    return existing


def update_application_status(slug: str, new_status: str, note: str = "") -> dict:
    tracker = load_tracker()
    target = None
    old_status = ""
    for app in tracker.get("applications", []):
        if app.get("slug") == slug:
            old_status = app.get("status", "")
            app["status"] = new_status
            if new_status.lower() == "applied" and not app.get("applied_date"):
                app["applied_date"] = datetime.date.today().isoformat()
            target = app
            break
    if not target:
        raise ValueError(f"Application not found: {slug}")
    save_tracker(tracker)

    if old_status != new_status or note:
        cat = "confirmation" if new_status.lower() == "applied" else (
            "interview" if "interview" in new_status.lower() or "screen" in new_status.lower() else (
                "offer" if "offer" in new_status.lower() else (
                    "rejection" if "reject" in new_status.lower() else "portal"
                )
            )
        )
        add_timeline_event(
            slug=slug,
            event_type="status_change",
            category=cat,
            title=f"Status Updated: {old_status or 'New'} → {new_status}",
            summary=note or f"Pipeline stage changed to {new_status}.",
        )
    return load_application_record(slug)


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage job applications, fit scores, timelines, and exports.")
    sub = parser.add_subparsers(dest="cmd")

    new_p = sub.add_parser("new", help="Create a new job application folder and initial tailored docs")
    new_p.add_argument("--company", required=True)
    new_p.add_argument("--role", required=True)
    new_p.add_argument("--url", default="")
    new_p.add_argument("--location", default="Remote")
    new_p.add_argument("--salary", default="")
    new_p.add_argument("--status", default="Tailoring")
    new_p.add_argument("--track", default="", help="Optional track stem (e.g. sre-cloudops-resume)")
    new_p.add_argument("--jd-file", help="Optional file containing the job description text")

    rescore_p = sub.add_parser("rescore", help="Recalculate fit score and rebuild PDF/DOCX exports")
    rescore_p.add_argument("slug", help="Application slug")

    status_p = sub.add_parser("status", help="Update application status and record timeline event")
    status_p.add_argument("slug", help="Application slug")
    status_p.add_argument("status", help="New status (e.g. Applied, Recruiter Screen, Interviewing, Offer, Rejected)")
    status_p.add_argument("--note", default="", help="Optional note for the timeline")

    log_p = sub.add_parser("log", help="Log a manual event or note to a job's timeline")
    log_p.add_argument("slug", help="Application slug")
    log_p.add_argument("--title", required=True, help="Short event title")
    log_p.add_argument("--summary", default="", help="Summary or note details")
    log_p.add_argument("--category", default="note", help="Category (portal, outreach, interview, note)")

    sub.add_parser("list", help="List all tracked applications")

    args = parser.parse_args()
    if args.cmd == "new":
        jd_text = Path(args.jd_file).read_text(encoding="utf-8") if args.jd_file else ""
        rec = create_or_update_application(
            company=args.company,
            role=args.role,
            job_url=args.url,
            location=args.location,
            salary_range=args.salary,
            jd_text=jd_text,
            status=args.status,
            resume_track=args.track,
        )
        print(f"Created application: applications/{rec['slug']}/ (Fit Score: {rec['fit_score']}%, Track: {rec.get('resume_track')})")
    elif args.cmd == "rescore":
        rec = rescore_application(args.slug)
        print(f"Rescored {args.slug}: Fit Score = {rec['fit_score']}% and rebuilt PDF/DOCX exports.")
    elif args.cmd == "status":
        rec = update_application_status(args.slug, args.status, note=args.note)
        print(f"Updated {args.slug} status -> {rec['status']}")
    elif args.cmd == "log":
        ev = add_timeline_event(
            slug=args.slug,
            event_type="note",
            category=args.category,
            title=args.title,
            summary=args.summary,
        )
        print(f"Added timeline event to {args.slug}: [{ev['timestamp'][:16]}] {ev['title']}")
    elif args.cmd == "list":
        tracker = load_tracker()
        apps = tracker.get("applications", [])
        if not apps:
            print("No applications tracked yet.")
        for a in apps:
            print(
                f"- [{a.get('status')}] {a.get('company')} — {a.get('role')} "
                f"({a.get('fit_score')}% fit | {a.get('email_count', 0)} emails | Applied: {a.get('applied_date') or 'N/A'}) [{a.get('slug')}]"
            )
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
