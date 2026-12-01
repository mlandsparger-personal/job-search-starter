#!/usr/bin/env python3
"""
URL Job Scraper & AI-Assisted Resume / Cover Letter Tailoring Engine.

Reads job postings both from pasted descriptions and directly from job posting URLs
(Ashby, Greenhouse, Lever, JSON-LD, and generic career pages), selects the optimal
resume track, tailors both `resume.md` and `cover-letter.md` to the exact posting,
validates strictly against canonical career history in `master/master-resume.md`,
and rebuilds modern ATS-friendly HTML/DOCX/PDF exports.
"""

from __future__ import annotations

import datetime
import html
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
MASTER_MD_PATH = ROOT_DIR / "master" / "master-resume.md"
TRACKS_DIR = ROOT_DIR / "master" / "tracks"
PROFILE_PATH = ROOT_DIR / "master" / "profile.json"
APPS_DIR = ROOT_DIR / "applications"
GEMINI_BIN = "/usr/local/bin/gemini"

_JD_PLACEHOLDER_MARKERS = (
    "paste the full job description here",
    "no job description captured yet",
)


def _load_profile_safe() -> dict:
    if PROFILE_PATH.exists():
        try:
            return json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _strip_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    text = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header)[^>]*>.*?</\1>", " ", raw_html)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|li|h[1-6]|tr|section|article)>", "\n", text)
    text = re.sub(r"(?is)<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    cleaned: List[str] = []
    blank_run = 0
    for ln in lines:
        if not ln:
            blank_run += 1
            if blank_run <= 1:
                cleaned.append("")
        else:
            blank_run = 0
            cleaned.append(ln)
    return "\n".join(cleaned).strip()


def _is_disallowed_ip(ip_obj: "ipaddress.IPv4Address | ipaddress.IPv6Address") -> bool:
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_public_http_url(url: str) -> str:
    """Ensure URL uses http/https and resolves strictly to public IP space (SSRF guard)."""
    raw = (url or "").strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http:// and https:// URLs are allowed.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("URL is missing a hostname.")
    if host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError(f"Blocked internal hostname: {host}")

    # Direct IP literal check
    try:
        ip_lit = ipaddress.ip_address(host)
        if _is_disallowed_ip(ip_lit):
            raise ValueError(f"Blocked non-public IP address: {host}")
        return raw
    except ValueError as exc:
        if "Blocked non-public IP" in str(exc):
            raise

    # DNS resolution check to prevent private/link-local/metadata SSRF
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise ValueError(f"Could not resolve hostname '{host}': {exc}") from exc
    for _, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
            if _is_disallowed_ip(ip_obj):
                raise ValueError(f"Blocked resolved non-public IP for '{host}': {ip_str}")
        except ValueError as exc:
            if "Blocked resolved non-public IP" in str(exc):
                raise
    return raw


def _http_get_text(url: str, timeout: int = 12, accept: str = "text/html,application/json") -> str:
    safe_url = validate_public_http_url(url)
    req = urllib.request.Request(
        safe_url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
            "Accept": accept,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def extract_salary_from_text(text: str) -> str:
    """Extract a clean salary or compensation range string from job posting text."""
    if not text:
        return ""
    # Prefer explicit annual dollar range like $90,000 - $150,000 or $120k - $160k
    patterns = [
        r"\$\s*(\d{2,3},\d{3})(?:/year|/yr)?\s*(?:-|–|—|to)\s*\$?\s*(\d{2,3},\d{3})(?:/year|/yr)?",
        r"\$\s*(\d{2,3})\s*[kK]\s*(?:-|–|—|to)\s*\$?\s*(\d{2,3})\s*[kK]",
    ]
    matches: List[Tuple[int, int, str]] = []
    for pat in patterns:
        for m in re.finditer(pat, text):
            g1, g2 = m.group(1), m.group(2)
            v1 = int(g1.replace(",", "")) * (1000 if "k" in pat.lower() and "," not in g1 else 1)
            v2 = int(g2.replace(",", "")) * (1000 if "k" in pat.lower() and "," not in g2 else 1)
            if 40000 <= v1 <= v2 <= 600000:
                matches.append((v1, v2, f"${v1:,} - ${v2:,}"))
    if matches:
        # Prefer widest / US-wide range when multiple regional bands (e.g. US + Colorado) appear
        matches.sort(key=lambda x: (x[1] - x[0], x[1]), reverse=True)
        return matches[0][2]
    return ""


def _parse_json_ld_job(raw_html: str) -> dict:
    """Extract JobPosting structured metadata from <script type='application/ld+json'> tags."""
    out: dict = {}
    for m in re.finditer(r'(?is)<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', raw_html):
        try:
            payload = json.loads(m.group(1).strip())
        except Exception:
            continue
        items = payload if isinstance(payload, list) else [payload]
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("@type") == "JobPosting" or (
                isinstance(item.get("@type"), list) and "JobPosting" in item.get("@type")
            ):
                out["role"] = str(item.get("title") or "").strip()
                org = item.get("hiringOrganization")
                if isinstance(org, dict):
                    out["company"] = str(org.get("name") or "").strip()
                loc = item.get("jobLocation")
                if isinstance(loc, list) and loc:
                    loc = loc[0]
                if isinstance(loc, dict):
                    addr = loc.get("address") or {}
                    if isinstance(addr, dict):
                        parts = [addr.get("addressLocality"), addr.get("addressRegion"), addr.get("addressCountry")]
                        loc_str = ", ".join(str(p).strip() for p in parts if p)
                        if loc_str:
                            out["location"] = loc_str
                if item.get("jobLocationType") == "TELECOMMUTE":
                    out["location"] = f"Remote ({out['location']})" if out.get("location") else "Remote"
                desc_html = str(item.get("description") or "").strip()
                if desc_html:
                    out["jd_text"] = _strip_html(desc_html)
                sal = item.get("baseSalary") or {}
                if isinstance(sal, dict):
                    val = sal.get("value") or {}
                    if isinstance(val, dict) and val.get("minValue") and val.get("maxValue"):
                        try:
                            out["salary_range"] = f"${int(float(val['minValue'])):,} - ${int(float(val['maxValue'])):,}"
                        except Exception:
                            pass
                if out.get("jd_text"):
                    return out
    return out


def _fetch_ashby_job(url: str) -> dict:
    m = re.search(r"jobs\.ashbyhq\.com/([^/]+)/([0-9a-fA-F-]{12,})", url)
    if not m:
        return {}
    org_slug, job_id = m.group(1), m.group(2).rstrip("/")
    api_url = f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(org_slug)}?includeCompensation=true"
    try:
        raw = _http_get_text(api_url, accept="application/json")
        data = json.loads(raw)
        for job in data.get("jobs", []):
            jid = str(job.get("id") or "")
            jurl = str(job.get("jobUrl") or "")
            if jid == job_id or job_id in jurl:
                jd_plain = str(job.get("descriptionPlain") or "").strip()
                if not jd_plain and job.get("descriptionHtml"):
                    jd_plain = _strip_html(job.get("descriptionHtml"))
                comp = job.get("compensation") or {}
                sal = str(comp.get("compensationTierSummary") or "").strip()
                if not sal:
                    sal = extract_salary_from_text(jd_plain)
                loc = str(job.get("location") or ("Remote" if job.get("isRemote") else "")).strip()
                if job.get("isRemote") and loc and "remote" not in loc.lower():
                    loc = f"Remote ({loc})"
                return {
                    "ok": bool(jd_plain),
                    "company": org_slug.replace("-", " ").title() if org_slug.islower() else org_slug,
                    "role": str(job.get("title") or "").strip(),
                    "location": loc or "Remote",
                    "salary_range": sal,
                    "jd_text": jd_plain,
                    "source": "ashby_api",
                    "error": "",
                }
    except Exception:
        pass
    return {}


def _fetch_greenhouse_job(url: str) -> dict:
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    board_token = ""
    job_id = ""
    m = re.search(r"(?:boards|job-boards)\.greenhouse\.io/([^/]+)/jobs/(\d+)", url)
    if m:
        board_token, job_id = m.group(1), m.group(2)
    elif qs.get("gh_jid"):
        job_id = qs["gh_jid"][0]
        # Try deriving token from domain host if company-hosted (e.g., acme.com -> acme)
        host = parsed.hostname or ""
        parts = [p for p in host.replace("www.", "").split(".") if p and p not in ("com", "io", "co", "org", "net", "careers", "jobs")]
        if parts:
            board_token = parts[0]

    if board_token and job_id:
        api_url = f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(board_token)}/jobs/{urllib.parse.quote(job_id)}?content=true"
        try:
            data = json.loads(_http_get_text(api_url, accept="application/json"))
            content_html = data.get("content") or ""
            jd_plain = _strip_html(html.unescape(content_html))
            loc = ((data.get("location") or {}).get("name") or "").strip()
            return {
                "ok": bool(jd_plain),
                "company": str(data.get("company_name") or board_token.title()).strip(),
                "role": str(data.get("title") or "").strip(),
                "location": loc or "Remote",
                "salary_range": extract_salary_from_text(jd_plain),
                "jd_text": jd_plain,
                "source": "greenhouse_api",
                "error": "",
            }
        except Exception:
            pass
    return {}


def _fetch_lever_job(url: str) -> dict:
    m = re.search(r"jobs\.lever\.co/([^/]+)/([0-9a-fA-F-]{8,})", url)
    if not m:
        return {}
    org, job_id = m.group(1), m.group(2)
    api_url = f"https://api.lever.co/v0/postings/{urllib.parse.quote(org)}/{urllib.parse.quote(job_id)}"
    try:
        data = json.loads(_http_get_text(api_url, accept="application/json"))
        parts = [str(data.get("descriptionPlain") or "")]
        for lst in data.get("lists") or []:
            if isinstance(lst, dict):
                parts.append(str(lst.get("text") or ""))
                parts.append(_strip_html(str(lst.get("content") or "")))
        if data.get("additionalPlain"):
            parts.append(str(data.get("additionalPlain")))
        jd_plain = "\n\n".join(p.strip() for p in parts if p and p.strip())
        cats = data.get("categories") or {}
        return {
            "ok": bool(jd_plain),
            "company": org.replace("-", " ").title(),
            "role": str(data.get("text") or "").strip(),
            "location": str(cats.get("location") or "Remote").strip(),
            "salary_range": extract_salary_from_text(jd_plain),
            "jd_text": jd_plain,
            "source": "lever_api",
            "error": "",
        }
    except Exception:
        pass
    return {}


def fetch_job_posting_from_url(url: str) -> dict:
    """
    Fetch structured job posting details (company, role, location, salary_range, jd_text)
    from a posting URL using ATS APIs first, then JSON-LD / clean HTML extraction.
    """
    clean_url = (url or "").strip()
    if not clean_url or not re.match(r"^https?://", clean_url, re.I):
        return {"ok": False, "company": "", "role": "", "location": "", "salary_range": "", "jd_text": "", "source": "none", "error": "Invalid or missing URL"}

    # Try ATS-specific APIs first
    for fetcher in (_fetch_ashby_job, _fetch_greenhouse_job, _fetch_lever_job):
        res = fetcher(clean_url)
        if res.get("ok") and len(res.get("jd_text", "")) >= 120:
            return res

    # Fallback: fetch HTML and parse JSON-LD JobPosting or cleaned body text
    try:
        raw_html = _http_get_text(clean_url, timeout=12)
    except Exception as exc:
        return {"ok": False, "company": "", "role": "", "location": "", "salary_range": "", "jd_text": "", "source": "html_error", "error": str(exc)}

    ld = _parse_json_ld_job(raw_html)
    if ld.get("jd_text") and len(ld["jd_text"]) >= 120:
        if not ld.get("salary_range"):
            ld["salary_range"] = extract_salary_from_text(ld["jd_text"])
        return {
            "ok": True,
            "company": ld.get("company", ""),
            "role": ld.get("role", ""),
            "location": ld.get("location", "") or "Remote",
            "salary_range": ld.get("salary_range", ""),
            "jd_text": ld["jd_text"],
            "source": "json_ld",
            "error": "",
        }

    # Try Ashby inline __appData if embedded in HTML
    m_title = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw_html)
    page_title = html.unescape(m_title.group(1)).strip() if m_title else ""
    body_txt = _strip_html(raw_html)
    if len(body_txt) >= 180:
        role_guess = page_title.split("|")[0].split(" - ")[0].strip() if page_title else ""
        return {
            "ok": True,
            "company": "",
            "role": role_guess,
            "location": "Remote" if "remote" in body_txt.lower() else "",
            "salary_range": extract_salary_from_text(body_txt),
            "jd_text": body_txt[:12000],
            "source": "html_text",
            "error": "",
        }

    return {"ok": False, "company": "", "role": "", "location": "", "salary_range": "", "jd_text": "", "source": "empty", "error": "Could not extract job description text from URL (page may require JS login)"}


def _clean_jd_body(raw_jd: str) -> str:
    txt = (raw_jd or "").strip()
    if not txt:
        return ""
    low = txt.lower()
    if any(m in low for m in _JD_PLACEHOLDER_MARKERS) and len(txt) < 400:
        return ""
    # Strip markdown metadata header if extracting from job-description.md
    if "## Job Description" in txt:
        txt = txt.split("## Job Description", 1)[1].strip()
    return txt


def merge_job_descriptions(pasted_jd: str, fetched_jd: str) -> str:
    """Combine pasted JD and URL-fetched JD cleanly without duplicating identical text."""
    p = _clean_jd_body(pasted_jd)
    f = _clean_jd_body(fetched_jd)
    if not p:
        return f
    if not f:
        return p
    # Check word overlap so we don't duplicate when pasted and fetched are the same text
    p_words = set(re.findall(r"[a-z0-9]{4,}", p.lower()))
    f_words = set(re.findall(r"[a-z0-9]{4,}", f.lower()))
    if p_words and f_words:
        overlap_p_in_f = len(p_words & f_words) / max(len(p_words), 1)
        overlap_f_in_p = len(p_words & f_words) / max(len(f_words), 1)
        if overlap_p_in_f > 0.72 and len(f) >= len(p):
            return f
        if overlap_f_in_p > 0.72 and len(p) >= len(f):
            return p
    return f"{p}\n\n---\n### Additional Context from Posting URL\n\n{f}"


def _strip_emojis(text: str) -> str:
    """Remove decorative emojis while preserving clean ASCII/Latin punctuation and markdown."""
    if not text:
        return ""
    emoji_re = re.compile(
        "["
        "\U0001F300-\U0001FAFF"
        "\U00002600-\U000027BF"
        "\U0000FE0F"
        "\U0000200D"
        "]+",
        flags=re.UNICODE,
    )
    cleaned = emoji_re.sub("", text)
    # Clean leftover double spaces around separators
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return "\n".join(ln.rstrip() for ln in cleaned.splitlines()).strip()


def _extract_verified_employers_from_md(master_md: str) -> set[str]:
    employers: set[str] = set()
    for m in re.finditer(r"(?:^###\s+[^|\n]+\|\s*|^\-\s+\*\*[^|\n]+\|\s*)([^\n–—(]+)", master_md, re.MULTILINE):
        org = m.group(1).strip().rstrip("*").strip()
        for part in re.split(r"\s*[&/]\s*|,\s*LLC", org):
            clean = part.strip().lower()
            if len(clean) >= 3:
                employers.add(clean)
    return employers


def _validate_tailored_resume(resume_md: str, master_md: str, company: str) -> bool:
    if not resume_md or len(resume_md.strip()) < 1600:
        return False
    low = resume_md.lower()
    if "## professional summary" not in low or "## professional experience" not in low:
        return False
    verified = _extract_verified_employers_from_md(master_md)
    if verified:
        for m in re.finditer(r"^###\s+[^|\n]+\|\s*([^\n–—(]+)", resume_md, re.MULTILINE):
            org = m.group(1).strip().lower()
            if not any(v in org for v in verified):
                return False
    return True


def _get_ai_preferences() -> Tuple[bool, str]:
    """Return (enabled, preferred_cli) from master/profile.json -> ai_settings."""
    if PROFILE_PATH.exists():
        try:
            ai_cfg = json.loads(PROFILE_PATH.read_text(encoding="utf-8")).get("ai_settings") or {}
            enabled = True if ai_cfg.get("enabled") is None else bool(ai_cfg.get("enabled"))
            pref = str(ai_cfg.get("preferred_cli") or "auto").strip().lower()
            if pref not in ("auto", "gemini", "claude", "none"):
                pref = "auto"
            return enabled, pref
        except Exception:
            pass
    return True, "auto"


def _run_local_ai_cli(prompt: str, timeout_sec: int = 90) -> Optional[str]:
    """Run installed local AI CLI (`gemini` or `claude`) in headless mode, honoring ai_settings."""
    enabled, pref = _get_ai_preferences()
    if not enabled or pref == "none":
        return None

    gemini_bin = shutil.which("gemini") or (GEMINI_BIN if os.path.exists(GEMINI_BIN) else "")
    if not gemini_bin and os.path.exists("/opt/homebrew/bin/gemini"):
        gemini_bin = "/opt/homebrew/bin/gemini"
    claude_bin = shutil.which("claude") or ""

    candidates: List[List[str]] = []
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
                and len(out) > 400
                and "EPERM" not in out
                and "IneligibleTierError" not in out
                and "Error in " not in out[:120]
            ):
                return out
        except Exception:
            continue
    return None


def _extract_contact_metadata(base_resume_md: str) -> Tuple[str, str, str]:
    """Extract (candidate_name, clean_contact_line, phone_email_line) from resume markdown / profile."""
    profile = _load_profile_safe()
    cand_name = str(profile.get("name") or "").strip()
    lines = [ln.strip() for ln in base_resume_md.splitlines() if ln.strip()]
    for ln in lines:
        if ln.startswith("# ") and not cand_name:
            cand_name = ln[2:].strip()
            break
    if not cand_name:
        cand_name = "Candidate"

    contact_line = ""
    for i, ln in enumerate(lines[:6]):
        if "@" in ln and ("|" in ln or "·" in ln):
            contact_line = _strip_emojis(ln).replace(" | ", " · ").strip(" ·")
            break
    if not contact_line:
        parts = [profile.get("location", ""), profile.get("phone", ""), profile.get("email", ""), profile.get("linkedin", ""), profile.get("github", "")]
        contact_line = " · ".join(str(p).strip() for p in parts if p)

    phone = str(profile.get("phone") or "").strip()
    email = str(profile.get("email") or "").strip()
    signoff_contact = " | ".join(p for p in (phone, email) if p)
    return cand_name, contact_line, signoff_contact


def _extract_jd_themes(role: str, jd_text: str) -> List[str]:
    """Extract high-signal responsibility/domain phrases from a JD for fallback tailoring."""
    text = f"{role}\n{jd_text}".lower()
    theme_map = [
        ("onboarding and customer implementation delivery", ("onboarding", "implementation")),
        ("leading and mentoring high-performing specialists", ("mentor", "coach", "manage a team", "people management", "5+ onboarding")),
        ("complex client data migrations and workflow rollouts", ("migration", "data imports", "go-live", "cutover")),
        ("cross-functional alignment with Product, Engineering, and Support", ("cross-functional", "product", "engineering", "stakeholder")),
        ("scalable playbooks, templates, and repeatable delivery processes", ("playbook", "templates", "scalable process", "project management")),
        ("release quality governance and end-to-end test automation", ("qa", "quality assurance", "test automation", "release", "regression")),
        ("enterprise observability, alert hygiene, and SLO/SLA reliability", ("observability", "grafana", "datadog", "pagerduty", "slo", "sre", "cloudops")),
    ]
    found: List[str] = []
    for label, triggers in theme_map:
        if any(t in text for t in triggers):
            found.append(label)
    return found[:4]


def _classify_role_domain(role: str, selected_track: str, jd_text: str) -> str:
    r = f"{role} {selected_track}".lower()
    if any(k in r for k in ("onboarding", "implementation", "solutions", "client", "customer", "edtech", "sis", "lms")):
        return "implementation"
    if any(k in r for k in ("qa", "quality", "test", "validation", "release")):
        return "qa"
    if any(k in r for k in ("director of tech", "head of it", "campus")):
        return "director"
    return "cloudops"


def _extract_resume_career_facts(source_md: str) -> dict:
    """Parse canonical employers, recent roles, and top accomplishment bullets from source_md."""
    exp_section = source_md
    if "## Professional Experience" in source_md:
        exp_section = source_md.split("## Professional Experience", 1)[1]
    for stop_hdr in ("\n## Education", "\n## Key Personal Projects", "\n## Certifications"):
        if stop_hdr in exp_section:
            exp_section = exp_section.split(stop_hdr, 1)[0]

    roles: List[Tuple[str, str]] = []
    companies: List[str] = []
    for raw_hdr in re.findall(r"^###\s+([^\n]+)", exp_section, flags=re.M):
        clean_hdr = re.sub(r"\*+", "", raw_hdr).strip()
        if clean_hdr.lower().startswith("earlier career"):
            continue
        if "|" in clean_hdr:
            r_title, right = clean_hdr.split("|", 1)
            comp = re.split(r"\s+(?:—|–|-)\s+", right.strip())[0].strip()
            r_title = r_title.strip()
        else:
            parts = re.split(r"\s+(?:—|–)\s+", clean_hdr)
            if len(parts) >= 2:
                r_title = parts[0].strip()
                comp = parts[1].strip()
            else:
                r_title, comp = clean_hdr, ""
        if r_title or comp:
            roles.append((r_title, comp))
            if comp and comp not in companies:
                companies.append(comp)

    bullets = [
        re.sub(r"\s+", " ", b.strip())
        for b in re.findall(r"^\s*(?:[-*]|\u2022)\s+(.+)", exp_section, flags=re.M)
        if len(b.strip()) > 25
    ]

    summary_text = ""
    if "## Professional Summary" in source_md:
        s_chunk = source_md.split("## Professional Summary", 1)[1].split("\n## ", 1)[0].strip()
        summary_lines = [l.strip() for l in s_chunk.splitlines() if l.strip() and not l.strip().startswith("#")]
        if summary_lines:
            summary_text = summary_lines[0]

    return {
        "roles": roles,
        "recent_role": roles[0][0] if roles else "Senior Engineer",
        "recent_company": roles[0][1] if roles else "",
        "prior_role": roles[1][0] if len(roles) > 1 else "",
        "prior_company": roles[1][1] if len(roles) > 1 else "",
        "companies": companies,
        "bullets": bullets,
        "summary": summary_text,
    }


def _pick_domain_bullets(bullets: List[str], keywords: Tuple[str, ...], limit: int = 2) -> List[str]:
    """Select bullets from canonical experience most aligned with domain keywords."""
    scored: List[Tuple[int, int, str]] = []
    for idx, b in enumerate(bullets):
        low = b.lower()
        hits = sum(1 for kw in keywords if kw in low)
        scored.append((-hits, idx, b))
    scored.sort()
    chosen = [item[2] for item in scored[:limit] if item[2]]
    return chosen


def _format_companies_phrase(companies: List[str], limit: int = 3) -> str:
    picked = [f"**{c}**" for c in companies[:limit] if c]
    if not picked:
        return "production engineering and customer delivery teams"
    if len(picked) == 1:
        return picked[0]
    if len(picked) == 2:
        return f"{picked[0]} and {picked[1]}"
    return ", ".join(picked[:-1]) + f", and {picked[-1]}"


def _build_heuristic_cover_paragraphs(
    company: str,
    role: str,
    domain: str,
    themes_phrase: str,
    jd_text: str,
    source_md: str,
) -> Tuple[str, str, str]:
    """Construct tailored cover-letter body paragraphs dynamically from source_md facts."""
    facts = _extract_resume_career_facts(source_md)
    recent_role = facts["recent_role"]
    recent_comp = facts["recent_company"]
    recent_label = f"**{recent_role} at {recent_comp}**" if recent_comp else f"**{recent_role}**"
    earlier_companies = _format_companies_phrase(facts["companies"][1:] or facts["companies"][:2])
    all_companies = _format_companies_phrase(facts["companies"][:4])

    proj_name = ""
    if "## Key Personal Projects" in source_md:
        m_proj = re.search(r"^###\s+([^\n]+)", source_md.split("## Key Personal Projects", 1)[1], re.M)
        if m_proj:
            proj_name = m_proj.group(1).strip()

    bullets = facts["bullets"]
    if domain == "implementation":
        domain_kws = ("implementation", "integration", "onboarding", "migration", "client", "customer", "data", "api")
        top_b = _pick_domain_bullets(bullets, domain_kws, limit=2)
        p1 = (
            f"I am excited to apply for the **{role}** position at **{company}**. Across my career spanning "
            f"{all_companies}, I have led complex SaaS implementations, cross-functional onboarding, and scalable technical delivery "
            f"centered on {themes_phrase}."
        )
        p2 = (
            top_b[0]
            if top_b
            else f"In my roles across {all_companies}, I partnered with clients, Product, and Engineering to lead full-lifecycle "
            f"deployments, staging validation, and complex schema and workflow migrations."
        )
        p3_core = (
            f"Most recently as {recent_label}, I collaborated closely with engineering and operational stakeholders to improve "
            f"configuration reliability and automation readiness. "
        )
        p3 = p3_core + (
            f"In addition, as a hands-on builder in the community (**{proj_name}**), {company}'s mission resonates even more strongly—"
            f"I look forward to bringing client-first ownership and scalable implementation discipline to your team."
            if (proj_name and any(w in jd_text.lower() for w in ("pet", "veterinary", "animal", "community", "nonprofit")))
            else f"What excites me most about **{company}** is the chance to bring this blend of client advocacy, deep technical troubleshooting, and structured execution directly to your team."
        )
    elif domain == "qa":
        domain_kws = ("qa", "quality", "test", "automation", "release", "selenium", "playwright", "gate", "ci/cd")
        top_b = _pick_domain_bullets(bullets, domain_kws, limit=2)
        p1 = (
            f"I am excited to apply for the **{role}** position at **{company}**. Across {all_companies}, I have built "
            f"durable quality strategies, automated release gates, and cross-functional engineering alignment focused on {themes_phrase}."
        )
        p2 = (
            top_b[0]
            if top_b
            else f"Across {earlier_companies}, I owned end-to-end test strategy, release sign-off, and automated verification suites "
            f"to accelerate shipping velocity without sacrificing production stability."
        )
        p3 = (
            (top_b[1] + " ") if len(top_b) > 1
            else f"Most recently as {recent_label}, I connected production telemetry, alerting governance, and automated quality validation. "
        ) + f"I would welcome the opportunity to bring this quality-engineering rigor to **{company}** as **{role}**."
    elif domain == "director":
        domain_kws = ("director", "led", "managed", "strategy", "compliance", "vendor", "infrastructure", "operations", "mentor")
        top_b = _pick_domain_bullets(bullets, domain_kws, limit=2)
        p1 = (
            f"I am excited to apply for the **{role}** position at **{company}**. With broad technical leadership across "
            f"{all_companies}, I combine hands-on systems judgment with pragmatic coaching focused on {themes_phrase}."
        )
        p2 = (
            top_b[0]
            if top_b
            else f"Across {all_companies}, I directed resilient infrastructure operations, compliance standards, vendor evaluations, and "
            f"cross-team technical delivery while mentoring engineers."
        )
        p3 = (
            f"Most recently as {recent_label}, I drove cross-team reliability standards, operational tooling, and stakeholder alignment. "
            f"I look forward to bringing this people-first, accountable leadership to **{company}**."
        )
    else:
        domain_kws = ("cloud", "observability", "grafana", "datadog", "kubernetes", "aws", "sre", "gitops", "alert", "telemetry", "ai")
        top_b = _pick_domain_bullets(bullets, domain_kws, limit=2)
        p1 = (
            f"I am excited to apply for the **{role}** position at **{company}**. Throughout my work across "
            f"{all_companies}, I have specialized in multi-cloud reliability, observability, and automation around {themes_phrase}."
        )
        p2 = (
            f"Most recently as {recent_label}"
            + (f" and previously across {earlier_companies}" if facts["prior_company"] else "")
            + ", "
            + (top_b[0][0].lower() + top_b[0][1:] if top_b else "I led production reliability, alerting governance, and scalable infrastructure automation.")
        )
        p3 = (
            (top_b[1] + " ") if len(top_b) > 1
            else f"Previously across {earlier_companies}, I owned CI/CD pipelines, Kubernetes operations, and zero-downtime cloud releases. "
        ) + f"I am excited to bring this operational rigor and automation velocity to **{company}**."
    return p1, p2, p3


def _deterministic_tailor(
    company: str,
    role: str,
    jd_text: str,
    selected_track: str,
    base_resume_md: str,
    master_resume_md: str,
) -> Tuple[str, str]:
    """Build a clean, emoji-free, role-aligned resume and domain-specific cover letter without AI CLI."""
    source_md = base_resume_md or master_resume_md
    domain = _classify_role_domain(role, selected_track, jd_text)
    cand_name, contact_line, signoff_contact = _extract_contact_metadata(source_md)

    # 1. Tailor Resume Headline & Clean Contact Line (zero emojis)
    clean_lines = _strip_emojis(source_md).splitlines()
    out_lines: List[str] = []
    headline_by_domain = {
        "implementation": f"**{role} | SaaS Implementation, Customer Onboarding & Team Leadership**",
        "qa": f"**{role} | QA Architecture, Release Governance & Test Automation**",
        "director": f"**{role} | IT Operations, Enterprise Systems & Cross-Functional Leadership**",
        "cloudops": f"**{role} | Staff CloudOps, Observability & Site Reliability Leader**",
    }
    replaced_headline = False
    replaced_contact = False
    for idx, ln in enumerate(clean_lines):
        s = ln.strip()
        if idx <= 4 and s.startswith("**") and s.endswith("**") and not replaced_headline:
            out_lines.append(headline_by_domain[domain])
            replaced_headline = True
            continue
        if idx <= 6 and "@" in s and ("|" in s or "·" in s) and not replaced_contact:
            out_lines.append(contact_line)
            replaced_contact = True
            continue
        out_lines.append(ln)

    tailored_resume = "\n".join(out_lines).strip() + "\n"

    # Reorder Core Competencies bullets so domain-relevant lines appear first
    if "## Core Competencies" in tailored_resume and "## Professional Experience" in tailored_resume:
        before_comp, rest = tailored_resume.split("## Core Competencies", 1)
        comp_block, after_comp = rest.split("## Professional Experience", 1)
        comp_bullets = [b.strip() for b in comp_block.strip().splitlines() if b.strip().startswith("- ")]
        jd_tokens = set(re.findall(r"[a-z0-9]{3,}", f"{role} {jd_text}".lower()))
        scored_bullets = []
        for idx_b, b in enumerate(comp_bullets):
            b_tokens = set(re.findall(r"[a-z0-9]{3,}", b.lower()))
            overlap = len(jd_tokens & b_tokens)
            scored_bullets.append((-overlap, idx_b, b))
        scored_bullets.sort()
        reordered = "\n".join(item[2] for item in scored_bullets)
        tailored_resume = f"{before_comp}## Core Competencies\n\n{reordered}\n\n## Professional Experience{after_comp}"

    # 2. Tailor Domain-Specific Cover Letter (never dumps CloudOps/LGTM boilerplate onto Implementation/QA roles)
    today_str = datetime.date.today().strftime("%B %d, %Y")
    themes = _extract_jd_themes(role, jd_text)
    themes_phrase = ", ".join(themes[:3]) if themes else "cross-functional delivery, technical migrations, and operational excellence"
    p1, p2, p3 = _build_heuristic_cover_paragraphs(
        company=company,
        role=role,
        domain=domain,
        themes_phrase=themes_phrase,
        jd_text=jd_text,
        source_md=source_md,
    )
    header_block = f"# {cand_name}\n{contact_line}\n\n{today_str}\n\nHiring Team\n{company}\n\n**Re: {role}**\n\nDear {company} Hiring Team,\n"
    closing = (
        f"Thank you for your time and consideration. I would welcome the opportunity to discuss how my background aligns with **{company}**'s goals for **{role}**.\n\n"
        f"Sincerely,\n\n**{cand_name}**" + (f"\n{signoff_contact}" if signoff_contact else "")
    )
    tailored_cover = f"{header_block}\n{p1}\n\n{p2}\n\n{p3}\n\n{closing}\n"
    return tailored_resume, tailored_cover


def tailor_resume_and_cover_letter(
    company: str,
    role: str,
    jd_text: str,
    selected_track: str,
    base_resume_md: str,
    company_research_md: str = "",
    master_resume_md: str = "",
    use_ai: bool = True,
) -> dict:
    """
    Generate customized `resume.md` and `cover-letter.md` tailored to the exact job posting.
    Tries local AI CLI first when `use_ai=True`, strictly validates employers against `master-resume.md`,
    and falls back to domain-aware deterministic tailoring if AI is unavailable or fails validation.
    """
    master_md = master_resume_md or (MASTER_MD_PATH.read_text(encoding="utf-8") if MASTER_MD_PATH.exists() else "")
    base_md = base_resume_md or master_md
    clean_jd = _clean_jd_body(jd_text)

    if use_ai and len(clean_jd) >= 120:
        prompt = f"""You are an executive resume & cover letter strategist customizing application materials for a specific job posting.

TARGET APPLICATION:
- Company: {company}
- Role: {role}
- Selected Track Focus: {selected_track}

JOB DESCRIPTION:
{clean_jd[:7000]}

COMPANY RESEARCH CONTEXT:
{(company_research_md or '')[:1600]}

STARTING TRACK RESUME:
{base_md[:6000]}

CANONICAL SOURCE OF TRUTH (MASTER RESUME):
{master_md[:7000]}

NON-NEGOTIABLE GUARDRAILS:
1. ZERO FABRICATION: ONLY cite employers, schools, titles, and date ranges present in the CANONICAL MASTER RESUME above. Never invent any employer, school, degree, metric, or date.
2. ZERO EMOJIS: Do not use any emoji characters anywhere in the resume or cover letter. Separate contact items with " · ".
3. RESUME TAILORING FOR EXACT ROLE ({role}):
   - Keep Markdown sections cleanly structured:
     - `# <Name>`
     - `**<Customized Role-Aligned Headline>**`
     - `<Single contact line with · separators>`
     - `## Professional Summary` (3 crisp sentences tailored directly to {company} and {role})
     - `## Core Competencies` (4–5 concise bold-labeled bullets reordered and emphasized for {role}'s top JD requirements)
     - `## Professional Experience` with EVERY verified employer header formatted strictly on two lines:
       `### <Role> | <Company – Location>`
       `<Date Range>`
       Follow each with concise, impact-focused bullets reframed to highlight the experience most relevant to {role} (e.g., if Implementation/Onboarding/Management: emphasize customer onboarding, migrations, coaching teams/contractors, escalation ownership, cross-functional alignment with Product/Engineering, and process playbooks while dialing back deep Kubernetes/Prometheus jargon; if SRE/CloudOps: emphasize telemetry, alert governance, GitOps, multi-cloud reliability; if QA: emphasize release gates, automation, test strategy).
     - Preserve `## Key Personal Projects` (if present in Master Resume and relevant, keep concise 1 bullet) and `## Education & Certifications`.
4. COVER LETTER TAILORING (240–320 words, modern executive tone, zero fluff):
   - Format with `# <Name>`, `<Single contact line>`, today's date ({datetime.date.today().strftime("%B %d, %Y")}), `Hiring Team`, `{company}`, `**Re: {role}**`, `Dear {company} Hiring Team,`, 3 focused paragraphs addressing {company}'s actual mission/product and {role}'s specific responsibilities with 2–3 concrete truthful career examples (never dump unrelated observability boilerplate unless the role is CloudOps/SRE), and clean sign-off.

Return ONLY the two documents delimited exactly by these two markers and nothing else:
===RESUME_MD===
(full tailored resume markdown)
===COVER_LETTER_MD===
(full tailored cover letter markdown)"""

        raw_out = _run_local_ai_cli(prompt, timeout_sec=85)
        if raw_out and "===RESUME_MD===" in raw_out and "===COVER_LETTER_MD===" in raw_out:
            try:
                res_part = raw_out.split("===RESUME_MD===", 1)[1].split("===COVER_LETTER_MD===", 1)[0].strip()
                cov_part = raw_out.split("===COVER_LETTER_MD===", 1)[1].strip()
                # Strip accidental fenced markdown wrappers
                res_part = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", res_part, flags=re.IGNORECASE).strip()
                cov_part = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", cov_part, flags=re.IGNORECASE).strip()
                res_part = _strip_emojis(res_part)
                cov_part = _strip_emojis(cov_part)
                if _validate_tailored_resume(res_part, master_md, company) and len(cov_part) >= 500:
                    return {
                        "resume_md": res_part + "\n",
                        "cover_letter_md": cov_part + "\n",
                        "used_ai": True,
                        "notes": "AI-tailored strictly from master-resume.md and full job description.",
                    }
            except Exception:
                pass

    det_res, det_cov = _deterministic_tailor(company, role, clean_jd, selected_track, base_md, master_md)
    return {
        "resume_md": det_res,
        "cover_letter_md": det_cov,
        "used_ai": False,
        "notes": "Track-aligned & JD-themed deterministic tailoring (AI CLI unavailable or bypassed validation).",
    }


def tailor_application_materials(
    slug: str,
    fetch_url: bool = True,
    use_ai: bool = True,
    force_track: str = "",
) -> dict:
    """
    End-to-end customization for an existing tracked application:
      1. Reads `job-description.md` and optionally fetches latest posting text from `job_url`.
      2. Merges pasted + URL JD text cleanly and updates `salary_range` if empty.
      3. Re-evaluates optimal `resume_track` (unless `force_track` is provided).
      4. Generates tailored `resume.md` and `cover-letter.md`.
      5. Recomputes ATS fit score & `analysis.md`, rebuilds HTML/DOCX/PDF exports, and saves tracker.
    """
    from build_docs import build_application_docs
    from job_manager import (
        TRACK_LABELS,
        analyze_fit,
        choose_best_track,
        load_tracker,
        now_iso,
        save_tracker,
    )

    app_dir = APPS_DIR / slug
    if not app_dir.exists():
        return {"ok": False, "error": f"Application folder not found: {slug}"}

    tracker = load_tracker()
    apps = tracker.get("applications", [])
    app_rec = next((a for a in apps if a.get("slug") == slug), None)
    if not app_rec:
        return {"ok": False, "error": f"Application not found in tracker: {slug}"}

    company = app_rec.get("company", "")
    role = app_rec.get("role", "")
    job_url = (app_rec.get("job_url") or "").strip()

    jd_path = app_dir / "job-description.md"
    raw_jd_file = jd_path.read_text(encoding="utf-8") if jd_path.exists() else ""
    pasted_jd = _clean_jd_body(raw_jd_file)

    fetched_meta: dict = {}
    merged_jd = pasted_jd
    if fetch_url and job_url:
        fetched_meta = fetch_job_posting_from_url(job_url)
        if fetched_meta.get("ok") and fetched_meta.get("jd_text"):
            merged_jd = merge_job_descriptions(pasted_jd, fetched_meta["jd_text"])
            if not app_rec.get("salary_range") and fetched_meta.get("salary_range"):
                app_rec["salary_range"] = fetched_meta["salary_range"]
            if (not app_rec.get("location") or app_rec.get("location") == "Remote") and fetched_meta.get("location"):
                app_rec["location"] = fetched_meta["location"]

    if not app_rec.get("salary_range") and merged_jd:
        extracted_sal = extract_salary_from_text(merged_jd)
        if extracted_sal:
            app_rec["salary_range"] = extracted_sal

    # Update job-description.md cleanly
    jd_header = (
        f"# {role} — {company}\n"
        f"- **URL:** {job_url or 'N/A'}\n"
        f"- **Location:** {app_rec.get('location') or 'Remote'}\n"
        f"- **Salary Range:** {app_rec.get('salary_range') or 'Not listed'}\n"
        f"- **Captured:** {now_iso()[:10]}\n\n"
        f"## Job Description\n\n"
        f"{merged_jd or '*(Paste the full job description here to run ATS keyword & fit analysis.)*'}\n"
    )
    jd_path.write_text(jd_header, encoding="utf-8")

    # Select optimal track unless forced
    selected_track, track_md = choose_best_track(role, company, jd_header)
    if force_track:
        selected_track = force_track
        tpath = TRACKS_DIR / f"{force_track}.md"
        if tpath.exists():
            track_md = tpath.read_text(encoding="utf-8")
        elif MASTER_MD_PATH.exists():
            track_md = MASTER_MD_PATH.read_text(encoding="utf-8")

    research_path = app_dir / "company-research.md"
    research_md = research_path.read_text(encoding="utf-8") if research_path.exists() else ""
    master_md = MASTER_MD_PATH.read_text(encoding="utf-8") if MASTER_MD_PATH.exists() else ""

    tailored = tailor_resume_and_cover_letter(
        company=company,
        role=role,
        jd_text=merged_jd or jd_header,
        selected_track=selected_track,
        base_resume_md=track_md,
        company_research_md=research_md,
        master_resume_md=master_md,
        use_ai=use_ai,
    )

    (app_dir / "resume.md").write_text(tailored["resume_md"], encoding="utf-8")
    (app_dir / "cover-letter.md").write_text(tailored["cover_letter_md"], encoding="utf-8")

    fit = analyze_fit(jd_header, tailored["resume_md"])
    matched_str = ", ".join(f"`{k}`" for k in fit["matched_keywords"]) or "None detected yet"
    missing_str = ", ".join(f"`{k}`" for k in fit["missing_keywords"]) or "None — 100% matched!"
    analysis_md = f"""# Fit & Tailoring Analysis: {company} — {role}

- **ATS Keyword Fit Score:** **{fit['fit_score']}%** ({len(fit['matched_keywords'])}/{fit['total_jd_keywords']} key terms matched)
- **Selected Base Track:** `{TRACK_LABELS.get(selected_track, selected_track)}`
- **Tailoring Mode:** {'AI-Customized (JD + URL)' if tailored['used_ai'] else 'Domain-Aligned Deterministic'}
- **Matched Keywords:** {matched_str}
- **Missing / Opportunity Keywords:** {missing_str}

## Tailoring Checklist
- [x] Align Summary headline and bio with **{role}** priorities at **{company}**.
- [x] Customize Core Competencies and bullet emphasis from the full posting.
- [x] Craft a role-specific cover letter addressing **{company}**'s requirements.
"""
    (app_dir / "analysis.md").write_text(analysis_md, encoding="utf-8")

    exports = build_application_docs(slug)

    app_rec["resume_track"] = selected_track
    app_rec["fit_score"] = fit["fit_score"]
    app_rec["matched_keywords"] = fit["matched_keywords"][:15]
    app_rec["missing_keywords"] = fit["missing_keywords"][:10]
    app_rec["exports"] = {
        "resume_pdf": exports.get("resume", {}).get("pdf", ""),
        "resume_docx": exports.get("resume", {}).get("docx", ""),
        "cover_pdf": exports.get("cover_letter", {}).get("pdf", ""),
        "cover_docx": exports.get("cover_letter", {}).get("docx", ""),
    }
    app_rec["updated_at"] = now_iso()
    save_tracker(tracker)

    return {
        "ok": True,
        "application": app_rec,
        "resume": tailored["resume_md"],
        "cover_letter": tailored["cover_letter_md"],
        "analysis": analysis_md,
        "job_description": jd_header,
        "used_ai": tailored["used_ai"],
        "fetched_from_url": bool(fetched_meta.get("ok")),
    }
