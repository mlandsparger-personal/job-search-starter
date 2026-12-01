#!/usr/bin/env python3
"""
Automated Company Research & Prep Generator (`scripts/company_researcher.py`)
for the Job Search Command Center.

Combines:
  1. Live web search (DuckDuckGo HTML/Instant Answer + official website meta tags)
     to pull the company's real website, core product, industry, and positioning.
  2. Job description parsing to extract Cloud/Infra, Observability/Telemetry, and
     CI/CD / QA / Data Integration stacks plus role-specific focus areas.
  3. Timeline contact extraction to populate Recruiters / Key Contacts automatically.
  4. Role-aware mapping to the candidate's strongest relevant career stories.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple


_TECH_BUCKETS = {
    "cloud": [
        "AWS", "Azure", "GCP", "Google Cloud", "Kubernetes", "K8s", "Docker",
        "Terraform", "Linux", "Postgres", "PostgreSQL", "MySQL", "Oracle",
        "MS SQL", "SQL Server", "MongoDB", "Redis", "Snowflake", "Cloudflare",
    ],
    "observability": [
        "Grafana", "Prometheus", "Mimir", "Loki", "Tempo", "OpenTelemetry",
        "Datadog", "Sentry", "New Relic", "Splunk", "PagerDuty", "Opsgenie",
        "CloudWatch", "Honeycomb",
    ],
    "qa_integrations": [
        "Playwright", "Selenium", "Cypress", "Gauge", "Postman", "Jest", "Pytest",
        "GitHub Actions", "GitLab CI", "Bitbucket", "Jenkins", "REST API", "GraphQL",
        "OAuth2", "SFTP", "CSV", "OneRoster", "SIF", "LTI", "PowerSchool", "Canvas",
        "SQL", "Python", "TypeScript", "Go",
    ],
}

_JOB_BOARD_DOMAINS = (
    "linkedin.com", "indeed.com", "glassdoor.com", "greenhouse.io", "lever.co",
    "ashbyhq.com", "workable.com", "smartrecruiters.com", "myworkdayjobs.com",
    "edtechjobs.io", "jobicy.com", "remotive.com", "theladders.com", "ziprecruiter.com",
)


def _http_get(url: str, timeout: int = 8) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
            )
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _clean_text(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def _extract_meta_from_site(url: str) -> Tuple[str, str]:
    """Fetch <title> and meta description from a company homepage."""
    try:
        body = _http_get(url, timeout=7)
        title_m = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
        title = _clean_text(title_m.group(1)) if title_m else ""
        desc = ""
        for pat in (
            r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']description["\']',
            r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']',
        ):
            m = re.search(pat, body, re.S | re.I)
            if m:
                desc = _clean_text(m.group(1))
                break
        return title[:160], desc[:420]
    except Exception:
        return "", ""


def _search_web_company(company: str, role: str = "") -> Dict[str, object]:
    """Run lightweight web search via DuckDuckGo HTML + homepage meta fetch."""
    info: Dict[str, object] = {
        "website": "",
        "site_title": "",
        "site_description": "",
        "snippets": [],
    }
    if not company:
        return info

    # 1. Query DuckDuckGo HTML search
    query = urllib.parse.quote(f'"{company}" company product software')
    ddg_url = f"https://html.duckduckgo.com/html/?q={query}"
    try:
        page = _http_get(ddg_url, timeout=9)
        links = re.findall(
            r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
            page,
            re.S | re.I,
        )
        snips = re.findall(
            r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>|<div[^>]+class="result__snippet"[^>]*>(.*?)</div>',
            page,
            re.S | re.I,
        )
        clean_snips: List[str] = []
        for s1, s2 in snips:
            s = _clean_text(s1 or s2)
            if s and len(s) > 25:
                clean_snips.append(s)
        info["snippets"] = clean_snips[:4]

        for raw_href, _ in links:
            href = html.unescape(raw_href)
            if "uddg=" in href:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                href = qs.get("uddg", [href])[0]
            if not href.startswith("http"):
                continue
            host = urllib.parse.urlparse(href).netloc.lower()
            if any(jb in host for jb in _JOB_BOARD_DOMAINS):
                continue
            if "wikipedia.org" in host or "crunchbase.com" in host or "g2.com" in host:
                continue
            comp_slug = re.sub(r"[^a-z0-9]", "", company.lower())
            if comp_slug[:4] in re.sub(r"[^a-z0-9]", "", host) or not info["website"]:
                parsed = urllib.parse.urlparse(href)
                info["website"] = f"{parsed.scheme}://{parsed.netloc}"
                if comp_slug[:4] in re.sub(r"[^a-z0-9]", "", host):
                    break
    except Exception:
        pass

    # 2. Fetch official homepage metadata if found
    if info["website"]:
        title, desc = _extract_meta_from_site(str(info["website"]))
        info["site_title"] = title
        info["site_description"] = desc

    return info


def _extract_tech_from_jd(jd_text: str) -> Dict[str, List[str]]:
    found: Dict[str, List[str]] = {"cloud": [], "observability": [], "qa_integrations": []}
    if not jd_text:
        return found
    for bucket, terms in _TECH_BUCKETS.items():
        for term in terms:
            pat = r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])"
            if re.search(pat, jd_text, flags=re.IGNORECASE):
                found[bucket].append(term)
    return found


def _extract_contacts(timeline_events: Optional[List[dict]]) -> List[str]:
    contacts: List[str] = []
    seen = set()
    for ev in timeline_events or []:
        sender = (ev.get("sender") or "").strip()
        if not sender:
            continue
        low = sender.lower()
        if any(nr in low for nr in ("noreply", "no-reply", "donotreply", "jobs-noreply", "linkedin.com", "ashbyhq.com", "greenhouse.io")):
            continue
        if sender not in seen:
            seen.add(sender)
            contacts.append(sender)
    return contacts


def _load_candidate_experience_stories() -> List[Tuple[str, str]]:
    """Read (role_company_heading, bullet) pairs from master/master-resume.md."""
    master_md = Path(__file__).resolve().parent.parent / "master" / "master-resume.md"
    if not master_md.exists():
        return []
    raw = master_md.read_text(encoding="utf-8", errors="replace")
    exp = raw.split("## Professional Experience", 1)[1] if "## Professional Experience" in raw else raw
    for stop in ("\n## Education", "\n## Key Personal Projects"):
        if stop in exp:
            exp = exp.split(stop, 1)[0]
    stories: List[Tuple[str, str]] = []
    current_heading = ""
    for line in exp.splitlines():
        s = line.strip()
        if s.startswith("### "):
            current_heading = re.sub(r"\*+", "", s[4:]).strip()
        elif re.match(r"^(?:[-*]|\u2022)\s+", s):
            bullet = re.sub(r"\s+", " ", re.sub(r"^(?:[-*]|\u2022)\s+", "", s).strip())
            if len(bullet) > 25:
                stories.append((current_heading, bullet))
    return stories


def _build_talking_points(company: str, role: str, combined_context: str) -> List[str]:
    ctx = f"{role} {combined_context}".lower()
    stories = _load_candidate_experience_stories()
    points: List[str] = []

    if stories:
        ctx_tokens = {w for w in re.findall(r"[a-z0-9]{3,}", ctx) if w not in ("with", "that", "this", "from", "your", "team", "work", "have")}
        scored: List[Tuple[int, int, str, str]] = []
        for idx, (hdr, bullet) in enumerate(stories):
            b_tokens = set(re.findall(r"[a-z0-9]{3,}", f"{hdr} {bullet}".lower()))
            overlap = len(ctx_tokens & b_tokens)
            scored.append((-overlap, idx, hdr, bullet))
        scored.sort()
        seen_hdrs = set()
        for _, _, hdr, bullet in scored:
            if len(points) >= 4:
                break
            label = hdr or "Relevant Experience"
            if label in seen_hdrs and len(stories) > 4:
                continue
            seen_hdrs.add(label)
            points.append(f"**{label}:** {bullet}")

    if not points:
        points.append(
            f"**Direct {role} Alignment:** Connect prior architecture, cross-functional troubleshooting, and operational ownership directly to {company}'s core technical roadmap."
        )
        points.append(
            f"**Measurable Impact & Automation:** Highlight concrete automation, reliability, or quality improvements ready to translate into {company}'s first 90-day priorities."
        )
    return points


def generate_company_research(
    company: str,
    role: str,
    job_url: str = "",
    jd_text: str = "",
    timeline_events: Optional[List[dict]] = None,
    use_web: bool = True,
) -> str:
    """Build a populated, actionable Company Research & Prep markdown document."""
    web = _search_web_company(company, role) if use_web else {"website": "", "site_title": "", "site_description": "", "snippets": []}
    tech = _extract_tech_from_jd(jd_text)
    contacts = _extract_contacts(timeline_events)

    website = str(web.get("website") or "").strip()
    site_title = str(web.get("site_title") or "").strip()
    site_desc = str(web.get("site_description") or "").strip()
    snippets = [str(s) for s in (web.get("snippets") or []) if s]

    if site_desc:
        core_product = site_desc
    elif snippets:
        core_product = snippets[0]
    elif site_title:
        core_product = site_title
    else:
        core_product = f"{company} (add JD or run Auto-Research when online for deeper product summary)"

    combined_ctx = f"{core_product} {' '.join(snippets)} {jd_text}"
    why_needed = (
        f"Hiring a **{role}** to strengthen product reliability, technical execution, and customer/system quality "
        f"around {company}'s core platform"
        + (f" ({site_title})." if site_title else ".")
    )

    cloud_str = ", ".join(tech["cloud"]) if tech["cloud"] else "Not explicitly listed in JD (verify during screen)"
    obs_str = ", ".join(tech["observability"]) if tech["observability"] else "Not explicitly listed in JD"
    qa_str = ", ".join(tech["qa_integrations"]) if tech["qa_integrations"] else "Not explicitly listed in JD"

    website_display = website or "Not found automatically"
    job_display = job_url or "N/A"
    talking_points = _build_talking_points(company, role, combined_ctx)

    lines = [
        f"# Company Research & Prep — {company}",
        "",
        "## 🏢 Company Overview & Mission",
        f"- **Official Website:** {website_display}",
        f"- **Job Posting Link:** {job_display}",
        f"- **Core Product / Industry:** {core_product}",
        f"- **Why They Need a {role}:** {why_needed}",
        "",
    ]

    if snippets:
        lines.append("### 🌐 Web Research Highlights")
        for sn in snippets[:3]:
            lines.append(f"- {sn}")
        lines.append("")

    lines.extend([
        "## 🛠️ Tech Stack, Observability & Systems Notes",
        f"- **Cloud / Infra:** {cloud_str}",
        f"- **Monitoring / Telemetry:** {obs_str}",
        f"- **CI/CD / QA / Data Integrations:** {qa_str}",
        "",
        "## 👥 Key Contacts & Recruiters",
    ])
    if contacts:
        for c in contacts:
            lines.append(f"- **Contact:** {c}")
    else:
        lines.append("- **Recruiter / Hiring Manager:** *(None logged yet — auto-populates from Gmail correspondence)*")

    lines.extend([
        "",
        f"## 💡 My Key Talking Points for {company}",
    ])
    for tp in talking_points:
        lines.append(f"- {tp}")
    lines.append("")

    return "\n".join(lines)
