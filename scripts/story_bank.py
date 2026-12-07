#!/usr/bin/env python3
"""
Career Story Bank (`scripts/story_bank.py`) for the Job Search Command Center.

Manages reusable, verified STAR career stories, architectural narratives, and
domain-bridging rationales in `master/story-bank.md`. Stories are matched by
keyword/topic overlap and injected into Craft Answer, Cover Letter tailoring,
and Interview Prep sheets while enforcing H1 candidate isolation.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
STORY_BANK_PATH = ROOT_DIR / "master" / "story-bank.md"

_TEMPLATE_MARKER = "<!-- STORY_BANK_STARTER_TEMPLATE -->"
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "your", "you", "have", "has", "had", "this", "that",
        "what", "how", "why", "when", "where", "who", "which", "from", "into", "about",
        "over", "under", "across", "through", "such", "more", "most", "some", "any",
        "explain", "include", "including", "describe", "please", "answer", "question",
        "context", "experience", "software", "work", "worked", "working", "team", "teams",
        "company", "role", "built", "build", "make", "making", "using", "used",
    }
)


def default_starter_story_bank_md() -> str:
    """Clean starter template shown before a user records their own career stories."""
    return (
        "# Career Story Bank\n"
        f"{_TEMPLATE_MARKER}\n\n"
        "Store your sharpest STAR war stories, difficult tradeoffs, and domain-bridging narratives here.\n"
        "Craft Tailored Answer, Cover Letters, and Interview Prep match relevant stories automatically.\n\n"
        "## Example: Scaling Automated Release Gates Without Slowing Shipping\n"
        "- **Tags:** qa, automation, ci/cd, playwright, release-gatekeeper, leadership\n"
        "- **Employers:** Your Recent Employer\n"
        "- **Best For:** Scaling QA from scratch, release pushback, CI/CD test strategy\n"
        "- **Story:** Replace this example with a concrete STAR story (Situation, Task, Action, measurable Result) describing a release gate or automation initiative you personally led.\n\n"
        "## Example: Bridging Regulated Compliance / Data Integrity to Adjacent Industries\n"
        "- **Tags:** compliance, security, pii, auditability, verification, risk-management, traceability\n"
        "- **Employers:** Your Previous Employer\n"
        "- **Best For:** Regulated / safety-critical screening questions (FDA, HIPAA, SOC 2, FERPA)\n"
        "- **Story:** Replace this example with how you protected sensitive user data, verified edge cases, documented change controls, and maintained traceability.\n"
    )


def _extract_h1_name(markdown_text: str) -> str:
    for ln in (markdown_text or "").splitlines():
        s = ln.strip()
        if s.startswith("# "):
            return re.sub(r"\s+", " ", s[2:].strip().lower())
    return ""


def should_load_workspace_story_bank(resume_text: str, master_resume_text: str) -> bool:
    """
    Only load workspace `master/story-bank.md` when the candidate H1 name matches
    the workspace master resume (prevents synthetic test resumes from pulling live user stories).
    """
    if not STORY_BANK_PATH.exists():
        return False
    master_name = _extract_h1_name(master_resume_text)
    resume_name = _extract_h1_name(resume_text)
    if master_name and resume_name:
        return master_name == resume_name
    return bool(master_name) and not resume_name


def load_story_bank_markdown(path: Optional[Path] = None) -> str:
    target = path or STORY_BANK_PATH
    if target.exists():
        try:
            txt = target.read_text(encoding="utf-8", errors="replace")
            if txt.strip():
                return txt
        except Exception:
            pass
    return default_starter_story_bank_md()


def save_story_bank_markdown(content: str, path: Optional[Path] = None) -> dict:
    target = path or STORY_BANK_PATH
    cleaned = (content or "").replace("\r\n", "\n").strip()
    if not cleaned:
        cleaned = default_starter_story_bank_md().strip()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(cleaned + "\n", encoding="utf-8")
    stories = parse_story_bank(cleaned)
    return {"ok": True, "path": str(target), "count": len(stories), "stories": stories, "markdown": cleaned + "\n"}


def parse_story_bank(md_text: str) -> List[dict]:
    """Parse `## Title` story sections with optional Tags / Employers / Best For metadata."""
    raw = (md_text or "").strip()
    if not raw:
        return []
    is_template = _TEMPLATE_MARKER in raw
    stories: List[dict] = []

    chunks = re.split(r"(?m)^(?=##\s+)", raw)
    for chunk in chunks:
        block = chunk.strip()
        if not block.startswith("## "):
            continue
        lines = block.splitlines()
        title = re.sub(r"^##\s+", "", lines[0]).strip()
        if not title:
            continue

        tags: List[str] = []
        employers = ""
        best_for = ""
        story_parts: List[str] = []

        for ln in lines[1:]:
            s = ln.strip()
            if not s:
                continue
            m_meta = re.match(r"^(?:[-*]|\u2022)?\s*\*\*([^*:]+):\*\*\s*(.*)$", s)
            if m_meta:
                key = m_meta.group(1).strip().lower()
                val = m_meta.group(2).strip()
                if key in ("tags", "keywords"):
                    tags = [t.strip() for t in val.split(",") if t.strip()]
                    continue
                if key in ("employers", "employer", "companies", "company"):
                    employers = val
                    continue
                if key in ("best for", "use for", "when to use"):
                    best_for = val
                    continue
                if key in ("story", "summary", "situation", "narrative"):
                    if val:
                        story_parts.append(val)
                    continue
            story_parts.append(re.sub(r"^(?:[-*]|\u2022)\s+", "", s))

        story_text = re.sub(r"\s+", " ", " ".join(story_parts)).strip()
        stories.append(
            {
                "index": len(stories),
                "title": title,
                "tags": tags,
                "employers": employers,
                "best_for": best_for,
                "story": story_text,
                "is_template": is_template or title.lower().startswith("example:"),
            }
        )
    return stories


def _query_tokens(text: str) -> set:
    raw = re.findall(r"[a-z0-9/]+", (text or "").lower())
    out = set()
    for tok in raw:
        parts = tok.split("/") if "/" in tok else [tok]
        for p in [tok] + parts:
            if (len(p) >= 3 or p in {"qa", "ai", "ci", "cd", "sre", "sis", "lms", "k12"}) and p not in _STOPWORDS:
                out.add(p)
    return out


def match_relevant_stories(
    query_text: str,
    stories: Optional[List[dict]] = None,
    limit: int = 3,
    md_text: Optional[str] = None,
) -> List[dict]:
    """Score parsed stories against `query_text` and return top `limit` matching entries."""
    if stories is None:
        source_md = md_text if md_text is not None else load_story_bank_markdown()
        stories = parse_story_bank(source_md)

    q_toks = _query_tokens(query_text)
    if not q_toks or not stories:
        return []

    scored: List[dict] = []
    for st in stories:
        if st.get("is_template") and md_text is None:
            continue
        tags_low = " ".join(str(t).lower() for t in (st.get("tags") or []))
        title_low = str(st.get("title") or "").lower()
        best_low = str(st.get("best_for") or "").lower()
        emp_low = str(st.get("employers") or "").lower()
        body_low = str(st.get("story") or "").lower()

        body_words = set(re.findall(r"[a-z0-9/]+", f"{body_low} {emp_low}"))
        for w in list(body_words):
            if "/" in w:
                body_words.update(w.split("/"))

        score = 0.0
        for tok in q_toks:
            if tok in tags_low:
                score += 4.0
            if tok in best_low:
                score += 3.0
            if tok in title_low:
                score += 3.0
            if tok in body_words:
                score += 1.2

        if score > 0:
            item = dict(st)
            item["relevance_score"] = round(score, 2)
            scored.append(item)

    scored.sort(key=lambda x: (-x["relevance_score"], int(x.get("index", 0))))
    return scored[:limit]


def append_story_to_bank(
    title: str,
    story_text: str,
    tags: Optional[List[str]] = None,
    employers: str = "",
    best_for: str = "",
    path: Optional[Path] = None,
) -> dict:
    """Append or update a `## <Title>` entry in `master/story-bank.md` cleanly."""
    clean_title = re.sub(r"\s+", " ", (title or "").strip()).lstrip("#").strip()
    clean_story = re.sub(r"\s+", " ", (story_text or "").strip())
    if not clean_title or not clean_story:
        return {"ok": False, "error": "Story title and content are required."}

    target = path or STORY_BANK_PATH
    clean_tags = [re.sub(r"\s+", " ", str(t).strip().lower()) for t in (tags or []) if str(t).strip()]
    new_block = (
        f"## {clean_title}\n"
        f"- **Tags:** {', '.join(clean_tags) if clean_tags else 'experience, verification'}\n"
        f"- **Employers:** {employers.strip() or 'Verified Career History'}\n"
        f"- **Best For:** {best_for.strip() or 'Tailored application questions & interviews'}\n"
        f"- **Story:** {clean_story}\n"
    )

    existing_md = target.read_text(encoding="utf-8", errors="replace") if target.exists() else "# Career Story Bank\n"
    if _TEMPLATE_MARKER in existing_md:
        existing_md = "# Career Story Bank\n\nVerified STAR stories, architectural tradeoffs, and domain-bridging narratives.\n"

    chunks = re.split(r"(?m)^(?=##\s+)", existing_md.strip())
    replaced = False
    out_chunks: List[str] = []
    for chunk in chunks:
        c = chunk.strip()
        if not c:
            continue
        if c.startswith("## "):
            hdr = re.sub(r"^##\s+", "", c.splitlines()[0]).strip().lower()
            if hdr == clean_title.lower():
                out_chunks.append(new_block.strip())
                replaced = True
                continue
        out_chunks.append(c)

    if not replaced:
        out_chunks.append(new_block.strip())

    final_md = "\n\n".join(out_chunks).strip() + "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(final_md, encoding="utf-8")
    stories = parse_story_bank(final_md)
    return {
        "ok": True,
        "title": clean_title,
        "updated": replaced,
        "count": len(stories),
        "stories": stories,
        "markdown": final_md,
    }


def format_stories_for_prompt(stories: List[dict], max_chars: int = 2400) -> str:
    """Format matched stories into a concise plain-text block for AI prompts."""
    if not stories:
        return ""
    parts: List[str] = []
    total = 0
    for idx, st in enumerate(stories, 1):
        emp = f" ({st['employers']})" if st.get("employers") else ""
        tags_str = f" [Tags: {', '.join(st.get('tags') or [])}]" if st.get("tags") else ""
        line = f"{idx}. {st.get('title')}{emp}{tags_str}\n   {str(st.get('story') or '')[:650]}"
        if total + len(line) > max_chars and parts:
            break
        parts.append(line)
        total += len(line) + 2
    return "\n".join(parts)
