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


def _extract_readable_excerpt(body: str, max_len: int = 500) -> str:
    """Strip scripts/styles/nav/footer boilerplate and extract a clean readable summary."""
    if not body:
        return ""
    cleaned = re.sub(r"(?is)<(?:script|style|noscript|svg|nav|footer|header)[^>]*>.*?</(?:script|style|noscript|svg|nav|footer|header)>", " ", body)
    paras = re.findall(r"(?is)<(?:p|h1|h2|li)[^>]*>(.*?)</(?:p|h1|h2|li)>", cleaned)
    chunks: List[str] = []
    seen: set = set()
    for raw_p in paras:
        txt = _clean_text(raw_p)
        if len(txt) < 35 or len(txt) > 360:
            continue
        low = txt.lower()
        if any(skip in low for skip in ("cookie", "privacy policy", "all rights reserved", "sign in", "log in", "accept all")):
            continue
        if low in seen:
            continue
        seen.add(low)
        chunks.append(txt)
        if sum(len(c) for c in chunks) >= max_len:
            break
    return " ".join(chunks)[:max_len].strip()


def _extract_meta_from_site(url: str) -> Tuple[str, str, str]:
    """Fetch <title>, meta description, and readable body excerpt from a company page."""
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
        excerpt = _extract_readable_excerpt(body, max_len=480)
        return title[:160], desc[:420], excerpt
    except Exception:
        return "", "", ""


_ATS_AND_MAILER_DOMAINS = (
    "gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "aol.com", "protonmail.com",
    "ashbyhq.com", "greenhouse.io", "greenhouse-mail.io", "lever.co", "workable.com", "workablemail.com",
    "workday.com", "myworkday.com", "myworkdayjobs.com", "bamboohr.com", "smartrecruiters.com",
    "linkedin.com", "indeed.com", "ziprecruiter.com", "paylocity.com", "icims.com", "jobvite.com",
    "rippling.com", "paycomonline.net", "paycor.com", "recruitingbypaycor.com", "ultipro.com",
    "ukg.com", "adp.com", "taleo.net", "successfactors.com", "dayforce.com", "ceridian.com",
    "breezy-mail.com", "breezy.hr", "applytojob.com", "jazz.co", "jazzhr.com", "trinethire.com",
    "recruitee.com", "bamboohr.co.uk", "jobscore.com", "hirebridge.com", "applicantpro.com",
    "clearcompany.com", "jobdiva.com", "bullhorn.com", "comeet-notifications.com", "sendgrid.net",
)


def _is_ats_or_mailer_domain(dom: str) -> bool:
    d = (dom or "").strip().lower().lstrip(".")
    if not d:
        return True
    if any(d == bad or d.endswith("." + bad) for bad in _ATS_AND_MAILER_DOMAINS):
        return True
    first_lbl = d.split(".", 1)[0]
    if first_lbl in ("mail", "email", "mg", "mailer", "notifications", "notify", "noreply", "bounce", "em", "trk"):
        return True
    return False


def _infer_website_from_contacts(contacts: Optional[List[str]]) -> str:
    for c in contacts or []:
        low_c = str(c or "").lower()
        if any(nr in low_c for nr in ("noreply", "no-reply", "do-not-reply", "donotreply", "do_not_reply")):
            continue
        m = re.search(r"@([a-z0-9.-]+\.[a-z]{2,})", low_c)
        if m:
            dom = m.group(1).strip(".")
            if dom and not _is_ats_or_mailer_domain(dom):
                return f"https://www.{dom}"
    return ""


def _fetch_key_subpages(base_url: str) -> List[Dict[str, str]]:
    """Probe common About/Product/Customers/Culture pages on the official website."""
    base = base_url.rstrip("/")
    candidates = (
        ("About Us", "/about"),
        ("About Us", "/about-us"),
        ("Company", "/company"),
        ("Platform / Product", "/platform"),
        ("Product", "/product"),
        ("Customers", "/customers"),
        ("Culture & Careers", "/careers"),
        ("Culture", "/culture"),
    )
    pages: List[Dict[str, str]] = []
    seen_labels: set = set()
    for label, path in candidates:
        if label in seen_labels or len(pages) >= 4:
            continue
        url = f"{base}{path}"
        title, desc, excerpt = _extract_meta_from_site(url)
        summary = desc or excerpt
        if title and summary and "404" not in title.lower() and "not found" not in title.lower():
            seen_labels.add(label)
            pages.append({
                "label": label,
                "url": url,
                "title": title,
                "summary": summary[:360],
            })
    return pages


def _search_web_company(
    company: str,
    role: str = "",
    known_website: str = "",
) -> Dict[str, object]:
    """Run lightweight web search via DuckDuckGo HTML + official website & key subpage fetch."""
    info: Dict[str, object] = {
        "website": (known_website or "").strip(),
        "site_title": "",
        "site_description": "",
        "site_excerpt": "",
        "key_pages": [],
        "snippets": [],
    }
    if not company:
        return info

    # 1. Verify known_website isn't an ATS/mailer domain; if it returns a live title, keep it
    if info["website"]:
        host_known = urllib.parse.urlparse(str(info["website"])).netloc.lower().removeprefix("www.")
        if _is_ats_or_mailer_domain(host_known):
            info["website"] = ""
        else:
            t, d, ex = _extract_meta_from_site(str(info["website"]))
            if t and (d or ex):
                info["site_title"] = t
                info["site_description"] = d
                info["site_excerpt"] = ex
            else:
                info["website"] = ""

    # 2. Query DuckDuckGo HTML search for snippets + website discovery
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

        if not info["website"]:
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

    # 2. Direct domain probe fallback when DuckDuckGo doesn't return the homepage
    if not info["website"]:
        slug = re.sub(r"[^a-z0-9]", "", re.sub(r"\b(?:inc|llc|corp|co|ltd|technologies|software|group)\b", "", company.lower()))
        if len(slug) >= 3:
            for cand_url in (f"https://www.{slug}.com", f"https://{slug}.com", f"https://{slug}.io"):
                t, d, ex = _extract_meta_from_site(cand_url)
                if t and (d or ex):
                    info["website"] = cand_url
                    info["site_title"] = t
                    info["site_description"] = d
                    info["site_excerpt"] = ex
                    break

    # 3. Fetch official homepage metadata + key subpages if website is known
    if info["website"] and not info["site_title"]:
        title, desc, excerpt = _extract_meta_from_site(str(info["website"]))
        info["site_title"] = title
        info["site_description"] = desc
        info["site_excerpt"] = excerpt

    if info["website"]:
        info["key_pages"] = _fetch_key_subpages(str(info["website"]))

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
        if any(nr in low for nr in ("noreply", "no-reply", "do-not-reply", "do_not_reply", "donotreply", "jobs-noreply", "linkedin.com", "ashbyhq.com", "greenhouse.io", "paylocity.com", "icims.com", "workablemail.com", "workday.com")):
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
    known_website: str = "",
) -> str:
    """Build a populated, actionable Company Research & Prep markdown document."""
    contacts = _extract_contacts(timeline_events)
    inferred_site = (known_website or "").strip() or _infer_website_from_contacts(contacts)
    web = (
        _search_web_company(company, role, known_website=inferred_site)
        if use_web
        else {"website": inferred_site, "site_title": "", "site_description": "", "site_excerpt": "", "key_pages": [], "snippets": []}
    )
    tech = _extract_tech_from_jd(jd_text)

    website = str(web.get("website") or "").strip()
    site_title = str(web.get("site_title") or "").strip()
    site_desc = str(web.get("site_description") or "").strip()
    site_excerpt = str(web.get("site_excerpt") or "").strip()
    key_pages = list(web.get("key_pages") or [])
    snippets = [str(s) for s in (web.get("snippets") or []) if s]

    if site_desc:
        core_product = site_desc
    elif site_excerpt:
        core_product = site_excerpt
    elif snippets:
        core_product = snippets[0]
    elif site_title:
        core_product = site_title
    else:
        core_product = f"{company} (add JD or run Auto-Research when online for deeper product summary)"

    combined_ctx = f"{core_product} {site_excerpt} {' '.join(snippets)} {jd_text}"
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

    if site_excerpt and site_excerpt != core_product:
        lines.extend([
            "### 📄 Homepage Summary",
            f"{site_excerpt}",
            "",
        ])

    if key_pages:
        lines.append("### 🔗 Key Website Pages & Company Context")
        for kp in key_pages:
            lines.append(f"- **[{kp['label']}]({kp['url']})** (*{kp['title']}*): {kp['summary']}")
        lines.append("")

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
