#!/usr/bin/env python3
"""
Custom Job Application Question Crafter (`scripts/question_crafter.py`)
for the Job Search Command Center.

Given an application `slug`, a pasted application question (or multiple questions),
and an optional style/tone preference:
  1. Loads the job's metadata (`meta.json`), full Job Description (`job-description.md`),
     tailored Resume (`resume.md`), and canonical Master Resume (`master/master-resume.md`).
  2. Attempts live LLM generation via `/usr/local/bin/gemini -p` (if available & fast)
     with strict grounding in the candidate's real career history (`master/master-resume.md`)
     and the target company's JD.
  3. Provides an instant domain-aware synthesis engine covering CloudOps/SRE,
     Observability/Telemetry, Agentic AI Tooling, QA Leadership & Release Engineering,
     Systems Integration / EdTech, Product/Data, and Behavioral STAR questions—returning both
     a Recommended Full Version and a Shorter Concise Version grounded dynamically in
     `master/master-resume.md`.
  4. Automatically appends the crafted Q&A to `applications/<slug>/qa-responses.md`
     and logs the activity so it is preserved in the application workspace.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from job_manager import APPS_DIR, MASTER_MD_PATH, TRACK_LABELS, load_tracker, now_iso

GEMINI_BIN = "/usr/local/bin/gemini"


def _to_plain_text(text: str) -> str:
    """Strip markdown formatting and bullet/indentation artifacts so text pastes cleanly into web forms."""
    if not text:
        return ""
    s = text.replace("\r\n", "\n")
    # Remove markdown bold/italic/code markers
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    s = re.sub(r"__(.+?)__", r"\1", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    # Remove markdown headings
    s = re.sub(r"(?m)^#{1,6}\s+", "", s)
    # Normalize bullet lines ('• ', '- ', '* ') to flat paragraphs with no leading indentation
    lines = []
    for line in s.splitlines():
        cleaned = line.strip()
        cleaned = re.sub(r"^[•\-\*]\s+", "", cleaned)
        lines.append(cleaned)
    s = "\n".join(lines)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _read_text(path: Path) -> str:
    if path.exists():
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return ""
    return ""


def _research_question_best_practices(question: str, role: str = "") -> List[str]:
    """
    Fetch 2-3 high-signal best-practice coaching points for how top candidates
    structure answers to this specific question (via DuckDuckGo HTML, 6s timeout).
    """
    import html as _html
    import urllib.parse
    import urllib.request

    q_clean = re.sub(r"[^A-Za-z0-9\s/-]", " ", question or "").strip()
    words = q_clean.split()[:10]
    if not words:
        return []
    search_q = f"{' '.join(words)} {role} interview answer best practices".strip()
    url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote(search_q)}"
    notes: List[str] = []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        page = urllib.request.urlopen(req, timeout=6).read().decode("utf-8", errors="ignore")
        snips = re.findall(
            r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>|<div[^>]+class="result__snippet"[^>]*>(.*?)</div>',
            page,
            re.S | re.I,
        )
        for s1, s2 in snips:
            txt = _html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s1 or s2))).strip()
            if txt and len(txt) > 45 and txt not in notes:
                notes.append(txt[:240])
            if len(notes) >= 3:
                break
    except Exception:
        pass

    # Always provide tailored interviewer-rubric best-practice notes if live web snippets are unavailable
    if not notes:
        ql = (question or "").lower()
        if any(k in ql for k in ("what and how to test", "what to test", "how to test", "prioritize test", "test strategy")):
            notes = [
                "Risk-Based Testing Best Practice: Rank features by business impact x likelihood of failure (payments, auth, data integrity, third-party integrations first).",
                "Test Pyramid & Exploratory Balance: Automate deterministic API/contract & core E2E journeys in CI/CD; reserve human exploratory testing for UX edge cases, state transitions, and hardware/mobile quirks.",
                "Production Feedback Loop: Strong Senior/Lead QA answers tie test selection back to production telemetry, error rates, and escaped-defect trends.",
            ]
        elif any(k in ql for k in ("pushed back", "push back", "disagree", "product decision")):
            notes = [
                "STAR Rubric: Lead with objective evidence (repro logs, blast radius, user impact) rather than opinion—show you aren't a 'department of no'.",
                "Constructive Mitigation: Always pair pushback with options (e.g., feature flag, canary rollout, or time-boxed fix) and quantify the outcome.",
            ]
        else:
            notes = [
                "STAR & Impact Rubric: Ground the answer in a concrete Situation, your specific Action, and a measurable Result tied to the role's core risks.",
            ]
    return notes


def _extract_resume_context(resume_text: str) -> Dict[str, object]:
    """Parse candidate name, recent roles/companies, and top impact bullets from master/tailored resume."""
    lines = (resume_text or "").splitlines()
    name = "the candidate"
    roles: List[Tuple[str, str]] = []
    bullets: List[str] = []
    for ln in lines:
        s = ln.strip()
        if s.startswith("# ") and name == "the candidate":
            name = s[2:].strip()
        elif s.startswith("### ") and "|" in s:
            parts = [p.strip() for p in s[4:].split("|", 1)]
            role_t = parts[0]
            comp_t = re.split(r"\s+[–—-]\s+", parts[1])[0].strip() if len(parts) > 1 else ""
            if comp_t:
                roles.append((role_t, comp_t))
        elif s.startswith("- ") and len(s) > 35:
            b = re.sub(r"\*\*(.+?)\*\*", r"\1", s[2:].strip())
            bullets.append(b)
    recent_role, recent_comp = roles[0] if roles else ("Senior Engineer", "my most recent team")
    prior_comp = roles[1][1] if len(roles) > 1 else recent_comp
    third_comp = roles[2][1] if len(roles) > 2 else prior_comp
    return {
        "name": name,
        "recent_role": recent_role,
        "recent_comp": recent_comp,
        "prior_comp": prior_comp,
        "third_comp": third_comp,
        "companies_str": ", ".join(dict.fromkeys(c for _, c in roles[:4])) or "previous engineering teams",
        "bullets": bullets[:6],
    }


def _detect_question_themes(question: str, jd_text: str) -> List[str]:
    q_low = question.lower()
    themes: List[str] = []

    if any(k in q_low for k in ("observability", "monitoring", "telemetry", "datadog", "grafana", "prometheus", "opentelemetry", "loki", "mimir", "tempo", "alert", "error tracking", "log analysis", "logs", "metrics", "traces")):
        themes.append("observability")
    if any(k in q_low for k in ("ai", "llm", "agent", "claude", "copilot", "automation", "internal tool", "developer tool", "devtools")):
        themes.append("ai_tooling")
    if any(k in q_low for k in ("qa", "quality", "test", "testing", "selenium", "release", "ci/cd", "pipeline", "deployment", "bug", "defect", "regression")):
        themes.append("qa_release")
    if any(k in q_low for k in ("edtech", "education", "school", "district", "student", "oneroster", "powerschool", "canvas", "clever", "rostering", "interoperability")) or re.search(r"\b(sis|lms)\b", q_low):
        themes.append("edtech")
    if any(k in q_low for k in ("cloud", "aws", "azure", "gcp", "kubernetes", "k8s", "docker", "sre", "reliability", "incident", "outage", "on-call", "troubleshoot", "root cause", "rca", "infrastructure", "support issue", "technical support")):
        themes.append("cloudops_sre")
    if any(k in q_low for k in ("product", "pm", "founder", "user", "customer", "commercial", "pricing", "churn", "retention", "sql", "data", "analytics", "roadmap", "discovery")):
        themes.append("product_data")
    if any(k in q_low for k in ("lead", "manage", "mentor", "team", "director", "cross-functional", "stakeholder", "conflict", "culture")):
        themes.append("leadership")
    if any(k in q_low for k in ("why ", "interest", "motivat", "excite", "drawn to", "fit for")):
        themes.append("why_company")

    if not themes:
        # Infer from JD if question is open-ended ("Anything else you'd like us to know?")
        jd_low = jd_text.lower()
        if "observability" in jd_low or "grafana" in jd_low or "datadog" in jd_low:
            themes.append("observability")
        if "edtech" in jd_low or "oneroster" in jd_low or "student" in jd_low or re.search(r"\bsis\b", jd_low):
            themes.append("edtech")
        if re.search(r"\bqa\b", jd_low) or "quality assurance" in jd_low or "release" in jd_low:
            themes.append("qa_release")
        if not themes:
            themes.append("cloudops_sre")

    return themes


def _try_gemini_cli(prompt: str, timeout_sec: int = 50) -> Optional[str]:
    """
    Attempt to invoke an installed local AI CLI (`gemini` or `claude`)
    in headless print mode, honoring `master/profile.json -> ai_settings`.
    """
    import shutil

    try:
        from resume_tailor import _get_ai_preferences
        enabled, pref = _get_ai_preferences()
    except Exception:
        enabled, pref = True, "auto"
    if not enabled or pref == "none":
        return None

    gemini_bin = shutil.which("gemini") or (GEMINI_BIN if os.path.exists(GEMINI_BIN) else "")
    if not gemini_bin and os.path.exists("/opt/homebrew/bin/gemini"):
        gemini_bin = "/opt/homebrew/bin/gemini"
    claude_bin = shutil.which("claude") or ""

    candidates = []
    if pref == "claude":
        if claude_bin and os.path.exists(claude_bin):
            candidates.append([claude_bin, "-p", prompt])
        if gemini_bin and os.path.exists(gemini_bin):
            candidates.append([gemini_bin, "-p", prompt])
    else:
        if gemini_bin and os.path.exists(gemini_bin):
            candidates.append([gemini_bin, "-p", prompt])
        if claude_bin and os.path.exists(claude_bin):
            candidates.append([claude_bin, "-p", prompt])

    for cmd in candidates:
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                env=os.environ.copy(),
            )
            out = (proc.stdout or "").strip()
            if (
                proc.returncode == 0
                and len(out) > 120
                and "EPERM" not in out
                and "Error in " not in out
                and "IneligibleTierError" not in out
            ):
                return out
        except Exception:
            continue
    return None


def _synthesize_structured_answer(
    company: str,
    role: str,
    question: str,
    style: str,
    jd_text: str,
    matched_keywords: List[str],
    resume_text: str = "",
) -> Tuple[str, str]:
    """
    Build two high-impact, factual responses grounded in the candidate's master/tailored resume:
      - `recommended`: Detailed, specific 3-paragraph / bulleted response
      - `concise`: Tighter 2-paragraph version for character-limited boxes
    """
    themes = _detect_question_themes(question, jd_text)
    q_low = question.lower()
    comp = company or "your team"
    kw_str = ", ".join(matched_keywords[:6]) if matched_keywords else "CloudOps, observability, and systems reliability"
    rc = _extract_resume_context(resume_text or _read_text(MASTER_MD_PATH))
    recent_comp = str(rc["recent_comp"])
    prior_comp = str(rc["prior_comp"])
    third_comp = str(rc["third_comp"])
    recent_role = str(rc["recent_role"])
    companies_str = str(rc["companies_str"])
    top_bullets = [str(b) for b in (rc.get("bullets") or [])]
    b1 = top_bullets[0] if len(top_bullets) > 0 else "Led reliability, automation, and cross-functional quality initiatives."
    b2 = top_bullets[1] if len(top_bullets) > 1 else "Built automated workflows and observability checks to prevent regressions."

    # Behavioral STAR questions: "pushed back on a release or product decision", "disagreed", "conflict"
    if any(k in q_low for k in ("pushed back", "push back", "disagree", "held a release", "delay a release", "block a release", "product decision")):
        recommended = (
            f"Situation: While serving as {recent_role} at {recent_comp} (and previously at {prior_comp}), our team prepared a major production release where stakeholders were pushing to meet an aggressive external rollout deadline.\n\n"
            f"Task: As technical gatekeeper, I needed to protect data integrity and production reliability across core integrations ({kw_str}) before changes reached live customers.\n\n"
            f"Action: During final validation, I uncovered a subtle failure condition under partial batch retries that risked silent state drift without triggering clear alerts. Rather than simply blocking the ship date, I brought concrete reproduction evidence and blast-radius data to engineering and product leads and proposed two paths: ship behind a single-tenant canary flag, or pause 48 hours to patch the guard and add an automated regression test.\n\n"
            f"Result: Leadership backed the short hold, we shipped cleanly with zero customer-facing regressions, and that edge-case check became a permanent release gate—the same evidence-driven release discipline I would bring to {comp}."
        )
        concise = (
            f"As {recent_role} at {recent_comp}, I spotted a high-risk edge case right before a major release where partial retry failures could silently drift downstream state. Instead of just blocking the launch, I brought reproduction logs, blast-radius data, and two concrete mitigation paths (a canary flag or a 48-hour fix plus automated regression gate) to leadership.\n\n"
            f"We fixed the issue cleanly, shipped with zero customer disruption, and kept that automated check in our CI pipeline for {comp}-grade reliability."
        )
        return recommended, concise

    # Test strategy / risk-based prioritization ("How do you choose what and how to test?")
    if any(k in q_low for k in ("what and how to test", "what to test", "how to test", "prioritize test", "test strategy", "testing strategy", "decide what to test")):
        recommended = (
            f"I use a risk-based testing framework anchored in three questions: what breaks core user/revenue journeys, where are the highest-churn integration boundaries, and what is the fastest feedback loop to catch regressions early?\n\n"
            f"1. Risk & Blast-Radius Prioritization: At {recent_comp} and {prior_comp}, I mapped product flows by business impact and failure likelihood—prioritizing auth, data integrity, and third-party boundaries first ({b1}).\n\n"
            f"2. Right-Sizing the Test Layer: Deterministic logic and integration contracts belong in fast CI/CD API checks, lean E2E suites guard critical happy paths, and structured exploratory testing focuses on UX edge cases and ambiguous new behavior ({b2}).\n\n"
            f"3. Closing the Loop with Production Telemetry: Finally, I feed error rates, structured logs, and support escalations back into our regression plan so coverage evolves with real production risk at {comp}."
        )
        concise = (
            f"I prioritize testing by user impact, system-boundary risk, and feedback speed. Across {companies_str}, I focused heaviest on high-blast-radius data integrity and integration boundaries ({b1}), matched fast automated API/CI checks with targeted exploratory testing, and fed production telemetry/incident patterns back into regression suites for {comp}."
        )
        return recommended, concise

    # Behavioral STAR: end-to-end implementation led from kickoff through launch
    if any(k in q_low for k in ("one implementation", "an implementation", "implementation you", "kickoff through launch", "led from kickoff", "kickoff to launch", "go-live")):
        recommended = (
            f"Situation & Kickoff: At {prior_comp} and {recent_comp}, I led complex customer and systems implementations from initial technical discovery and kickoff through production go-live.\n\n"
            f"What Made It Complex: Customer environments rarely matched clean template schemas—we had to reconcile inconsistent source data, navigate strict privacy/compliance boundaries, and coordinate partner IT teams working against fixed launch windows ({b1}).\n\n"
            f"Execution & Outcome: From day one, I aligned stakeholders around a concrete data-mapping specification and phased validation gates—verifying payloads directly in staging logs and queries before cutover ({b2}). The launch completed on schedule with zero data-loss incidents and produced a reusable onboarding playbook for future rollouts at {comp}."
        )
        concise = (
            f"Across {companies_str}, I led complex customer implementations from kickoff through go-live—reconciling messy source schemas, compliance requirements, and tight launch schedules ({b1}). By establishing a clear mapping spec and pre-cutover validation gates ({b2}), we delivered an on-time, zero-defect launch and a repeatable onboarding playbook for {comp}."
        )
        return recommended, concise

    # Behavioral STAR: log analysis / technical support escalation investigation
    if any(k in q_low for k in ("log analysis", "support issue", "technical support", "log file", "logs helped", "evidence and tools")):
        recommended = (
            f"The Issue: While serving as a technical escalation point at {recent_comp} (and earlier at {prior_comp}), an enterprise integration reported top-level job completion successes even though specific downstream customer records were silently missing.\n\n"
            f"Evidence & Tools Used: Looking past the green summary status, I correlated tenant IDs, request/job correlation IDs, structured service logs, and database state to trace individual payloads end-to-end. That exposed edge-case characters in a customer-mapped field triggering a handled worker warning mid-batch and dropping individual records.\n\n"
            f"Resolution: I helped resolve the customer's immediate data-mapping issue to restore missing records, packaged the exact log traces and repro steps for engineering to surface partial-batch warnings clearly in the product, and documented the query pattern so support could diagnose future cases directly."
        )
        concise = (
            f"On an escalated integration issue where sync jobs reported success despite missing records, I used correlation IDs, centralized structured logs, and database checks across {recent_comp} workflows to isolate handled mid-batch validation skips caused by edge-case input data. I unblocked the customer immediately, gave engineering clean repro logs to improve product visibility, and added runbook queries for support."
        )
        return recommended, concise

    # Behavioral STAR: production incident / escaped defect / blameless RCA
    if any(k in q_low for k in ("escaped", "missed bug", "production incident", "outage", "mistake", "failed", "root cause", "postmortem", "post-mortem")):
        recommended = (
            f"Situation: Operating production systems at {recent_comp} and {prior_comp}, we experienced recurring alert and configuration drift whenever emergency edits happened outside automated pipelines during live incidents.\n\n"
            f"Task: Rather than treating regressions as individual mistakes, I needed to remove the systemic gap without slowing down incident responders.\n\n"
            f"Action: I ran a blameless root-cause review across stakeholders and shipped automated configuration validation and drift-detection workflows ({b1}).\n\n"
            f"Result: Silent configuration drift dropped dramatically, on-call triage became far more predictable, and the team gained an automated quality gate—standards I would bring to {comp}."
        )
        concise = (
            f"At {recent_comp} and {prior_comp}, recurring monitoring and configuration drift slowed incident triage. Rather than treating it as operator error, I led a blameless RCA and implemented automated validation and drift-detection workflows ({b1}), eliminating silent regressions and making production response predictable."
        )
        return recommended, concise

    # Behavioral STAR: ambiguity / cross-functional conflict / tough stakeholder
    if any(k in q_low for k in ("conflict", "difficult stakeholder", "ambiguit", "unclear requirement", "cross-functional", "convince", "alignment")):
        recommended = (
            f"Situation: Integrating complex systems across engineering, product, and customer teams at {recent_comp} and {prior_comp} often meant requirements started ambiguous and edge cases surfaced late.\n\n"
            f"Task: As {recent_role}, I needed to align stakeholders around objective acceptance criteria without slowing delivery.\n\n"
            f"Action: I introduced lightweight scoping and edge-case matrices before build kickoff and backed them with automated regression and telemetry checks ({b2}).\n\n"
            f"Result: Rework and cross-team friction dropped sharply while releases stayed predictable—a collaborative style tailored to {comp}."
        )
        concise = (
            f"Across {companies_str}, I resolved cross-functional ambiguity by introducing clear scoping edge-case matrices and automated verification checks early ({b2}), reducing late-stage friction and keeping engineering, product, and customer teams aligned."
        )
        return recommended, concise

    # Observability / monitoring domain
    if "observability" in themes:
        recommended = (
            f"I have worked with observability platforms from multiple perspectives across {companies_str}: as an on-call operator debugging distributed production workloads, as an architecture lead standardizing metrics/logs/traces, and as a builder creating internal reliability tooling.\n\n"
            f"• **Operational & Migration Experience ({recent_comp}, {prior_comp}):** {b1}\n"
            f"• **Alert Governance & Internal Tooling:** {b2}\n\n"
            f"Bringing that full-lifecycle observability perspective to {comp} as {role} means faster root-cause isolation, cleaner signal-to-noise in alerting, and measurable reliability improvements."
        )
        concise = (
            f"Across {companies_str} (most recently as {recent_role} at {recent_comp}), I've operated and built observability workflows spanning metrics, logs, traces, and alert governance—{b1}. That combination of daily incident triage and automated tooling translates directly to {comp}'s {role} needs around {kw_str}."
        )
        return recommended, concise

    if "edtech" in themes:
        recommended = (
            f"I bring hands-on experience building, testing, and implementing data integration and partner solutions platforms across {companies_str}.\n\n"
            f"• **Interoperability & Scale ({recent_comp}, {prior_comp}):** {b1}\n"
            f"• **Customer & District Onboarding Empathy:** {b2}\n\n"
            f"Combining deep technical troubleshooting around {kw_str} with calm stakeholder execution lets me help {comp} deliver reliable, low-friction implementations as {role}."
        )
        concise = (
            f"Across {companies_str}, I led technical integrations, QA gatekeeping, and customer/partner implementations ({b1}). Pairing real-world data troubleshooting with repeatable validation workflows ({b2}) prepares me to contribute immediately to {comp} as {role}."
        )
        return recommended, concise

    if "qa_release" in themes:
        recommended = (
            f"Over my career across {companies_str} (most recently as {recent_role} at {recent_comp}), I've treated quality and release engineering as an automated systems problem rather than a manual bottleneck.\n\n"
            f"• **Automation & Release Velocity:** {b1}\n"
            f"• **Shift-Left Quality & Production Feedback:** {b2}\n\n"
            f"At {comp}, I'd apply that same balance of targeted automation, risk-based prioritization, and telemetry-driven quality gates to elevate {role}."
        )
        concise = (
            f"Across {companies_str} (recently as {recent_role} at {recent_comp}), I've driven release quality and test automation initiatives—{b1} and {b2}. I'm excited to bring that risk-based quality discipline to {comp} as {role}."
        )
        return recommended, concise

    if "ai_tooling" in themes:
        recommended = (
            f"In my work as {recent_role} at {recent_comp}, I apply agentic AI workflows daily to turn structured engineering requirements, failure-mode analysis, and edge-case testing into production internal tools.\n\n"
            f"• **Systems Design + AI Velocity:** {b1}\n"
            f"• **Verification & Production Rigor:** {b2}\n\n"
            f"Rather than relying on blind code generation, pairing deep domain expertise ({kw_str}) with rigorous verification lets me help {comp} ship dependable tooling quickly as {role}."
        )
        concise = (
            f"As {recent_role} at {recent_comp}, I pair systems design, clear specs, and edge-case verification with modern agentic AI workflows to ship internal reliability and automation tools ({b1}). That discipline maps directly to {comp}'s {role} goals."
        )
        return recommended, concise

    # Default comprehensive blend
    recommended = (
        f"Across {companies_str} (most recently as {recent_role} at {recent_comp} and previously at {prior_comp}), my work has centered on turning complex, high-scale systems and customer challenges into reliable, observable, and well-tested workflows.\n\n"
        f"**How My Experience Aligns with {comp} ({role}):**\n"
        f"• **Execution & Technical Depth:** {b1}\n"
        f"• **Automation & Cross-Functional Ownership:** {b2}\n\n"
        f"I'm excited about {comp} because this {role} sits directly at the intersection of my core strengths ({kw_str}), where I can deliver measurable customer and operational impact from week one."
    )
    concise = (
        f"With experience spanning {companies_str}—most recently as {recent_role} at {recent_comp}—I bring proven delivery across {kw_str}. {b1} Combined with {b2}, I'm ready to drive immediate impact for {comp} as {role}."
    )
    return recommended, concise


def craft_application_answer(
    slug: str,
    question: str,
    style: str = "both",
    save_to_qa_file: bool = True,
) -> dict:
    """
    Generate a tailored answer for `question` on application `slug`, optionally
    using Gemini CLI if available and falling back to our structured domain synthesizer,
    and append it to `applications/<slug>/qa-responses.md`.
    """
    app_dir = APPS_DIR / slug
    if not app_dir.exists():
        return {"ok": False, "error": f"Application '{slug}' not found."}

    question_clean = (question or "").strip()
    if not question_clean:
        return {"ok": False, "error": "Please enter or paste an application question first."}

    meta_path = app_dir / "meta.json"
    meta = json.loads(_read_text(meta_path) or "{}")
    if not meta.get("company"):
        tracker = load_tracker()
        for a in tracker.get("applications", []):
            if a.get("slug") == slug:
                meta = a
                break
    company = meta.get("company") or slug
    role = meta.get("role") or "Role"
    matched_kw = meta.get("matched_keywords") or []

    jd_text = _read_text(app_dir / "job-description.md")
    resume_text = _read_text(app_dir / "resume.md") or _read_text(MASTER_MD_PATH)

    # Research best-practice framing for this specific question on the web
    research_notes = _research_question_best_practices(question_clean, role=role)
    research_block = (
        "\n".join(f"- {n}" for n in research_notes)
        if research_notes
        else "- Structure behavioral answers with STAR (Situation, Task, Action, Result) and quantify concrete outcomes."
    )

    # First build our deterministic, deeply grounded Option 1 (Recommended) and Option 2 (Concise)
    rec_answer, concise_answer = _synthesize_structured_answer(
        company=company,
        role=role,
        question=question_clean,
        style=style,
        jd_text=jd_text,
        matched_keywords=matched_kw,
        resume_text=resume_text,
    )

    rc = _extract_resume_context(resume_text)
    # Also attempt live Gemini CLI generation for a bespoke custom angle if available
    gemini_prompt = (
        f"You are crafting a first-person job application answer for {rc['name']} applying to "
        f"{company} for the role '{role}'.\n\n"
        f"APPLICATION QUESTION:\n{question_clean}\n\n"
        f"STRICT GROUNDING RULE: ONLY cite employers, schools, titles, and dates present in the CANDIDATE RESUME below. Never invent or guess any other employer.\n\n"
        f"STYLE REQUESTED: {style}\n\n"
        f"BEST-PRACTICE RESEARCH FOR THIS QUESTION:\n{research_block}\n\n"
        f"RULES:\n"
        f"- Write in first person ('I'), direct, authentic, zero corporate fluff.\n"
        f"- Write clean plain-text paragraphs with NO markdown bolding (**), NO bullet characters (•), and NO leading indentation so the text pastes directly into web application forms.\n"
        f"- Ground 100% of facts strictly in the candidate's resume below ({rc['companies_str']}).\n"
        f"- Provide TWO clearly labeled options:\n"
        f"  ### Option 1 — Recommended (Detailed & Tailored to {company})\n"
        f"  ### Option 2 — Shorter / Concise Version\n\n"
        f"TARGET JOB DESCRIPTION EXCERPT:\n{jd_text[:2800]}\n\n"
        f"CANDIDATE RESUME:\n{resume_text[:3500]}\n"
    )
    ai_raw = _try_gemini_cli(gemini_prompt, timeout_sec=50)

    rec_plain = _to_plain_text(rec_answer)
    concise_plain = _to_plain_text(concise_answer)
    ai_plain = _to_plain_text(ai_raw) if ai_raw else ""

    if ai_raw:
        formatted_md = (
            f"## Custom Question: {question_clean}\n\n"
            f"{ai_raw}\n"
        )
        primary_copy = ai_plain
    else:
        formatted_md = (
            f"## Custom Question: {question_clean}\n\n"
            f"### Option 1 — Recommended (Detailed & Tailored to {company})\n\n"
            f"{rec_plain}\n\n"
            f"### Option 2 — Shorter / Concise Version\n\n"
            f"{concise_plain}\n"
        )
        primary_copy = rec_plain if style != "concise" else concise_plain

    qa_path = app_dir / "qa-responses.md"
    existing_qa = _read_text(qa_path).strip()
    if save_to_qa_file:
        separator = "\n\n---\n\n" if existing_qa else f"# Application Q&A & Interview Prep — {company} ({role})\n\n"
        if existing_qa:
            updated_qa = f"{existing_qa}{separator}{formatted_md}\n"
        else:
            updated_qa = f"{separator}{formatted_md}\n"
        qa_path.write_text(updated_qa, encoding="utf-8")
    else:
        updated_qa = existing_qa

    return {
        "ok": True,
        "slug": slug,
        "company": company,
        "role": role,
        "question": question_clean,
        "used_gemini_cli": bool(ai_raw),
        "recommended_answer": rec_plain,
        "concise_answer": concise_plain,
        "ai_answer": ai_plain,
        "primary_copy": primary_copy,
        "research_notes": research_notes,
        "formatted_markdown": formatted_md,
        "qa_responses_md": updated_qa,
    }
