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
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
MASTER_MD_PATH = ROOT_DIR / "master" / "master-resume.md"
TRACKS_DIR = ROOT_DIR / "master" / "tracks"
PROFILE_PATH = ROOT_DIR / "master" / "profile.json"
APPS_DIR = ROOT_DIR / "applications"
GEMINI_BIN = "/usr/local/bin/gemini"
AGY_BIN = str(Path.home() / ".local" / "bin" / "agy")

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


def _fetch_workable_job(url: str) -> dict:
    m = re.search(r"apply\.workable\.com/([^/]+)/j/([A-Za-z0-9]+)", url, re.I)
    if not m:
        return {}
    org, shortcode = m.group(1), m.group(2)
    api_url = f"https://apply.workable.com/api/v2/accounts/{urllib.parse.quote(org)}/jobs/{urllib.parse.quote(shortcode)}"
    try:
        data = json.loads(_http_get_text(api_url, accept="application/json"))
        parts = []
        for field in ("description", "requirements", "benefits"):
            val = str(data.get(field) or "").strip()
            if val:
                cleaned = _strip_html(val)
                if cleaned:
                    parts.append(cleaned)
        jd_plain = "\n\n".join(parts)

        loc_obj = data.get("location") if isinstance(data.get("location"), dict) else {}
        loc_bits = [
            str(loc_obj.get(k) or "").strip()
            for k in ("city", "region", "country")
            if str(loc_obj.get(k) or "").strip()
        ]
        loc_str = ", ".join(loc_bits)
        is_remote = bool(data.get("remote")) or str(data.get("workplace") or "").strip().lower() == "remote"
        if is_remote:
            location = f"Remote ({loc_str})" if (loc_str and "remote" not in loc_str.lower()) else "Remote"
        else:
            location = loc_str or "Remote"

        clean_org = re.sub(r"-\d+$", "", org).strip("-") or org
        company = clean_org.replace("-", " ").title()
        return {
            "ok": bool(jd_plain),
            "company": company,
            "role": str(data.get("title") or "").strip(),
            "location": location,
            "salary_range": extract_salary_from_text(jd_plain),
            "jd_text": jd_plain,
            "source": "workable_api",
            "error": "",
        }
    except Exception:
        pass
    return {}


def _fetch_workday_job(url: str) -> dict:
    """
    Fetch structured job posting details from Workday's public CXS JSON API.
    Handles URLs like:
      - https://{tenant}.{wd}.myworkdayjobs.com/en-US/{site}/job/{slug}
      - https://{tenant}.{wd}.myworkdayjobs.com/{site}/job/{loc}/{slug}
      - https://{tenant}.{wd}.myworkdaysite.com/recruiting/{tenant}/{site}/job/{slug}
    """
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    m_host = re.match(r"^([^.]+)\.(wd\d+)\.(myworkdayjobs|myworkdaysite)\.com$", host)
    if not m_host:
        return {}
    tenant = m_host.group(1)
    path = parsed.path.rstrip("/")
    # Strip trailing /apply if pasted from the apply page
    path = re.sub(r"/apply$", "", path, flags=re.I)

    # Extract site and job_path from /[<locale>/]<site>/job/<job_path> or /recruiting/<tenant>/<site>/job/<job_path>
    m_path = re.match(
        r"^/(?:recruiting/[^/]+/|(?:[a-z]{2}(?:-[A-Za-z]{2})?)/)?([^/]+)/(job/.+)$",
        path,
    )
    if not m_path:
        return {}
    site, job_path = m_path.group(1), m_path.group(2)
    api_url = f"https://{host}/wday/cxs/{urllib.parse.quote(tenant)}/{urllib.parse.quote(site)}/{job_path}"
    try:
        data = json.loads(_http_get_text(api_url, accept="application/json", timeout=12))
        jp = data.get("jobPostingInfo") if isinstance(data.get("jobPostingInfo"), dict) else {}
        desc_html = str(jp.get("jobDescription") or "").strip()
        jd_plain = _strip_html(html.unescape(desc_html)) if desc_html else ""
        if not jd_plain:
            return {}

        hiring_org = data.get("hiringOrganization") if isinstance(data.get("hiringOrganization"), dict) else {}
        company = str(hiring_org.get("name") or "").strip()
        if not company:
            company = tenant.replace("-", " ").title()

        loc = str(jp.get("location") or "").strip()
        remote_type = str(jp.get("remoteType") or "").strip()
        if remote_type and "remote" in remote_type.lower() and "remote" not in loc.lower():
            loc = f"Remote ({loc})" if loc else "Remote"

        return {
            "ok": True,
            "company": company,
            "role": str(jp.get("title") or "").strip(),
            "location": loc or "Remote",
            "salary_range": extract_salary_from_text(jd_plain),
            "jd_text": jd_plain,
            "source": "workday_api",
            "error": "",
        }
    except Exception:
        pass
    return {}


def _fetch_paycor_newton_job(url: str) -> dict:
    """
    Fetch structured job posting details from Paycor Recruiting (formerly Newton / gnewton).
    Handles both embedded careers URLs (`?gnk=job&gni=<id>`) and direct Paycor/Newton URLs
    (`recruitingbypaycor.com/career/JobIntroduction.action?id=<id>`).
    """
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    host = (parsed.hostname or "").lower()

    job_id = ""
    if qs.get("gni"):
        job_id = str(qs["gni"][0]).strip()
    elif ("recruitingbypaycor.com" in host or "newtonsoftware.com" in host) and qs.get("id"):
        job_id = str(qs["id"][0]).strip()
    if not job_id or not re.match(r"^[A-Za-z0-9_-]{8,64}$", job_id):
        return {}

    api_url = f"https://recruitingbypaycor.com/career/JobIntroduction.action?id={urllib.parse.quote(job_id)}"
    try:
        raw_html = _http_get_text(api_url, accept="text/html", timeout=12)
        if not raw_html or "gnewton" not in raw_html.lower():
            return {}

        def _extract_by_id(el_id: str) -> str:
            m = re.search(
                rf'(?is)<([a-z0-9]+)\b[^>]*\bid=["\']{re.escape(el_id)}["\'][^>]*>(.*?)</\1>',
                raw_html,
            )
            return _strip_html(html.unescape(m.group(2))).strip() if m else ""

        role = _extract_by_id("gnewtonJobPosition")
        role = re.sub(r"(?i)^position\s*:\s*", "", role).strip()

        location = _extract_by_id("gnewtonJobLocationInfo") or _extract_by_id("gnewtonJobLocation")
        location = re.sub(r"(?i)^location\s*:\s*", "", location).strip()

        jd_plain = _extract_by_id("gnewtonJobDescriptionText")
        if len(jd_plain) < 120:
            jd_plain = _strip_html(html.unescape(raw_html))
        if len(jd_plain) < 120:
            return {}

        # Infer company name from host when embedded on company domain (e.g., acceleratelearning.com)
        company = ""
        if host and "recruitingbypaycor.com" not in host and "newtonsoftware.com" not in host:
            # Prefer exact brand casing if mentioned in the JD intro ("At Accelerate Learning, ...")
            host_base = re.sub(r"^www\.", "", host).split(".")[0]
            m_brand = re.search(
                r"\b(?:At|About|Join)\s+([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,3})\b",
                jd_plain[:600],
            )
            if m_brand:
                cand = m_brand.group(1).strip().rstrip(".,;:")
                if re.sub(r"[^a-z0-9]", "", cand.lower()) == re.sub(r"[^a-z0-9]", "", host_base.lower()):
                    company = cand
            if not company:
                company = host_base.replace("-", " ").title()

        return {
            "ok": True,
            "company": company,
            "role": role,
            "location": location or ("Remote" if "remote" in jd_plain.lower() else ""),
            "salary_range": extract_salary_from_text(jd_plain),
            "jd_text": jd_plain[:12000],
            "source": "paycor_newton_api",
            "error": "",
        }
    except Exception:
        pass
    return {}


def _fetch_bamboohr_job(url: str) -> dict:
    """Fetch structured job posting details from BambooHR's public `/careers/<id>/detail` JSON API."""
    m = re.match(
        r"^https?://([a-z0-9-]+)\.(bamboohr\.(?:com|co\.uk))/careers/(\d+)(?:/detail)?(?:/|\?.*)?$",
        (url or "").strip(),
        re.I,
    )
    if not m:
        return {}
    tenant, domain, job_id = m.group(1).lower(), m.group(2).lower(), m.group(3)
    api_url = f"https://{tenant}.{domain}/careers/{job_id}/detail"
    try:
        raw = _http_get_text(api_url, accept="application/json", timeout=10)
        data = json.loads(raw)
        res_obj = data.get("result") if isinstance(data, dict) else {}
        jo = res_obj.get("jobOpening") if isinstance(res_obj, dict) else {}
        if not isinstance(jo, dict) or not jo:
            return {}
        desc_html = str(jo.get("description") or "")
        jd_plain = _strip_html(html.unescape(desc_html)).strip()
        if len(jd_plain) < 120:
            return {}
        role = str(jo.get("jobOpeningName") or "").strip()
        loc_obj = jo.get("location") or {}
        ats_loc = jo.get("atsLocation") or {}
        loc_parts = []
        for src in (loc_obj, ats_loc):
            if not isinstance(src, dict):
                continue
            parts = [str(src.get(k) or "").strip() for k in ("city", "state", "country") if str(src.get(k) or "").strip()]
            if parts:
                loc_parts = parts
                break
        location = ", ".join(dict.fromkeys(loc_parts))
        if not location and "remote" in jd_plain.lower():
            location = "Remote"
        salary = str(jo.get("compensation") or "").strip() or extract_salary_from_text(jd_plain)

        company = ""
        m_brand = re.search(
            r"\b(?:At|About|Join|with)\s+([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,3})\b",
            jd_plain[:800],
        )
        if m_brand:
            cand = m_brand.group(1).strip().rstrip(".,;:")
            if re.sub(r"[^a-z0-9]", "", cand.lower()) == re.sub(r"[^a-z0-9]", "", tenant):
                company = cand
        if not company:
            # Also scan for exact CamelCase occurrence of tenant anywhere in the JD
            m_cc = re.search(rf"\b({re.escape(tenant)})\b", jd_plain, re.I)
            company = m_cc.group(1) if m_cc else tenant.replace("-", " ").title()

        return {
            "ok": True,
            "company": company,
            "role": role,
            "location": location,
            "salary_range": salary,
            "jd_text": jd_plain[:12000],
            "source": "bamboohr_api",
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
    for fetcher in (_fetch_ashby_job, _fetch_greenhouse_job, _fetch_lever_job, _fetch_workable_job, _fetch_workday_job, _fetch_paycor_newton_job, _fetch_bamboohr_job):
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
            if pref not in ("auto", "agy", "claude", "gemini", "none"):
                pref = "auto"
            return enabled, pref
        except Exception:
            pass
    return True, "auto"


def _resolve_local_ai_binaries(
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
    exists_fn: Optional[Callable[[str], bool]] = None,
) -> Tuple[str, str, str]:
    """Locate installed local AI CLIs `(agy_bin, claude_bin, gemini_bin)`."""
    w_fn = which_fn or shutil.which
    e_fn = exists_fn or os.path.exists

    agy_bin = w_fn("agy") or ""
    if not agy_bin:
        for cand in (AGY_BIN, "/opt/homebrew/bin/agy", "/usr/local/bin/agy"):
            if e_fn(cand):
                agy_bin = cand
                break

    claude_bin = w_fn("claude") or ""
    if not claude_bin:
        for cand in (str(Path.home() / ".local" / "bin" / "claude"), "/opt/homebrew/bin/claude", "/usr/local/bin/claude"):
            if e_fn(cand):
                claude_bin = cand
                break

    gemini_bin = w_fn("gemini") or ""
    if not gemini_bin:
        for cand in (GEMINI_BIN, "/opt/homebrew/bin/gemini"):
            if e_fn(cand):
                gemini_bin = cand
                break

    return agy_bin, claude_bin, gemini_bin


_AGY_GEMINI_MODEL_CACHE: Dict[str, str] = {}


def _resolve_agy_gemini_model(agy_bin: str, force_refresh: bool = False) -> str:
    """
    Return the preferred non-orchestrator Gemini model ID for headless `agy` runs.
    Respects AI opt-out settings (`enabled=False` / `preferred_cli='none'`),
    checks optional `profile.json -> ai_settings.agy_model`, then caches `agy models` lookup.
    """
    enabled, pref = _get_ai_preferences()
    if not enabled or pref == "none":
        return ""
    if PROFILE_PATH.exists():
        try:
            ai_cfg = json.loads(PROFILE_PATH.read_text(encoding="utf-8")).get("ai_settings") or {}
            explicit = str(ai_cfg.get("agy_model") or "").strip()
            if explicit:
                return explicit
        except Exception:
            pass

    if not agy_bin:
        return ""
    if not force_refresh and agy_bin in _AGY_GEMINI_MODEL_CACHE:
        return _AGY_GEMINI_MODEL_CACHE[agy_bin]
    if not (os.path.isfile(agy_bin) and os.access(agy_bin, os.X_OK)):
        return ""

    try:
        sandbox_dir, child_env = _ensure_ai_sandbox_dir()
        proc = subprocess.run(
            [agy_bin, "models"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=12,
            cwd=str(sandbox_dir),
            env=child_env,
        )
        if proc.returncode != 0:
            return ""
        gemini_models: List[str] = []
        for raw_ln in (proc.stdout or "").splitlines():
            parts = raw_ln.strip().split()
            if not parts:
                continue
            tok = parts[0].strip()
            low = tok.lower()
            if low.startswith("gemini-") and "orchestrator" not in low and tok not in gemini_models:
                gemini_models.append(tok)
        if not gemini_models:
            return ""

        selected = next((m for m in gemini_models if "flash" in m.lower()), "")
        if not selected:
            for tier_hint in ("carbon-low", "hydrogen-low", "neon-low"):
                selected = next((m for m in gemini_models if tier_hint in m.lower()), "")
                if selected:
                    break
        if not selected:
            selected = next((m for m in gemini_models if m.lower().endswith("-low")), "")
        if not selected:
            selected = next((m for m in gemini_models if m.lower().endswith("-medium")), "")
        if not selected:
            selected = gemini_models[0]

        _AGY_GEMINI_MODEL_CACHE[agy_bin] = selected
        return selected
    except Exception:
        return ""


_AI_QUOTA_FILE = Path(
    os.environ.get("JOB_SEARCH_AI_QUOTA_FILE") or (Path(tempfile.gettempdir()) / "job-search-ai-quota.json")
)
_AI_QUOTA_DEFAULT_COOLDOWN_SEC = 15 * 60
_AI_QUOTA_RESET_RE = re.compile(
    r"resets?\s+in\s+(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+)\s*s)?", re.IGNORECASE
)


def parse_ai_quota_reset_seconds(text: str) -> Optional[int]:
    """Parse `Resets in 1h16m59s` style text; return seconds, or None if absent."""
    m = _AI_QUOTA_RESET_RE.search(text or "")
    if not m or not any(m.groups()):
        return None
    h, mi, s = (int(g) if g else 0 for g in m.groups())
    return h * 3600 + mi * 60 + s


def note_ai_cli_error(cli_name: str, err_text: str, now: Optional[float] = None) -> bool:
    """
    Record an `agy` quota exhaustion so later calls skip it until the quota resets.
    Returns True when a cooldown was recorded.
    """
    if Path(str(cli_name)).name != "agy" or "quota" not in (err_text or "").lower():
        return False
    now = time.time() if now is None else now
    secs = parse_ai_quota_reset_seconds(err_text)
    cooldown = (secs + 30) if secs is not None else _AI_QUOTA_DEFAULT_COOLDOWN_SEC
    try:
        _AI_QUOTA_FILE.write_text(
            json.dumps({"blocked_until": now + cooldown, "noted_at": now}), encoding="utf-8"
        )
    except OSError:
        return False
    return True


def ai_quota_blocked_seconds(now: Optional[float] = None) -> int:
    """Seconds remaining until `agy` quota is expected to reset (0 when not blocked)."""
    now = time.time() if now is None else now
    try:
        until = float(json.loads(_AI_QUOTA_FILE.read_text(encoding="utf-8")).get("blocked_until", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return 0
    return max(0, int(until - now))


def _build_ai_cli_candidates(
    prompt: str,
    pref: str = "auto",
    timeout_sec: int = 90,
    agy_bin: str = "",
    claude_bin: str = "",
    gemini_bin: str = "",
    agy_model: str = "",
) -> List[List[str]]:
    """
    Build ordered headless CLI commands, keeping `-p, prompt` at indexes `[1], [2]`.
    Prefers `agy` over legacy `gemini` in `auto` mode because `gemini-cli` individual
    OAuth hits `IneligibleTierError`.
    """
    agy_print_timeout = f"{max(10, int(timeout_sec) - 10)}s"
    cmd_map: Dict[str, List[str]] = {}
    if agy_bin:
        agy_cmd = [
            agy_bin,
            "-p",
            prompt,
            "--disable-slash-commands",
            "--output-format",
            "text",
            "--print-timeout",
            agy_print_timeout,
        ]
        if agy_model:
            agy_cmd.extend(["--model", agy_model])
        cmd_map["agy"] = agy_cmd
    if claude_bin:
        cmd_map["claude"] = [claude_bin, "-p", prompt]
    if gemini_bin:
        cmd_map["gemini"] = [gemini_bin, "-p", prompt]

    if pref == "claude":
        order = ("claude", "agy", "gemini")
    elif pref == "gemini":
        order = ("gemini", "agy", "claude")
    else:
        # Omit deprecated standalone gemini fallback in auto mode when agy is installed.
        order = ("agy", "claude") if agy_bin else ("claude", "gemini")
    if ai_quota_blocked_seconds() > 0:
        # `agy` quota is exhausted; skip it until the reset instead of hammering it.
        cmd_map.pop("agy", None)
    return [cmd_map[name] for name in order if name in cmd_map]


def _ensure_ai_sandbox_dir() -> Tuple[Path, Dict[str, str]]:
    """Return `(sandbox_dir, clean_env)` for isolated headless AI CLI execution."""
    sandbox_dir = Path(tempfile.gettempdir()) / "job-search-ai-sandbox"
    sandbox_dir.mkdir(parents=True, exist_ok=True)
    child_env = os.environ.copy()
    for secret_key in ("GOOGLE_OAUTH_CLIENT_SECRET", "SLACK_WEBHOOK_URL", "AUTH_SECRET"):
        child_env.pop(secret_key, None)
    return sandbox_dir, child_env


def _ai_output_has_error(out: str) -> bool:
    low_head = (out or "")[:200].lower()
    return (
        "EPERM" in (out or "")
        or "IneligibleTierError" in (out or "")
        or "Error authenticating" in (out or "")
        or "Error in " in (out or "")[:140]
        or low_head.startswith("error:")
    )


def _run_local_ai_cli(
    prompt: str,
    timeout_sec: int = 120,
    max_timeout_retries: int = 1,
) -> Optional[str]:
    """Run installed local AI CLI (`agy`, `claude`, or `gemini`) in headless mode, honoring ai_settings."""
    enabled, pref = _get_ai_preferences()
    if not enabled or pref == "none":
        return None

    agy_bin, claude_bin, gemini_bin = _resolve_local_ai_binaries(
        which_fn=shutil.which,
        exists_fn=os.path.exists,
    )
    agy_model = _resolve_agy_gemini_model(agy_bin)
    candidates = _build_ai_cli_candidates(
        prompt=prompt,
        pref=pref,
        timeout_sec=timeout_sec,
        agy_bin=agy_bin,
        claude_bin=claude_bin,
        gemini_bin=gemini_bin,
        agy_model=agy_model,
    )
    sandbox_dir, child_env = _ensure_ai_sandbox_dir()

    for cmd in candidates:
        cli_name = Path(cmd[0]).name
        attempts = 1 + (max(0, int(max_timeout_retries)) if cli_name == "agy" else 0)
        for attempt in range(attempts):
            t0 = time.monotonic()
            try:
                proc = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    cwd=str(sandbox_dir),
                    env=child_env,
                )
                elapsed = time.monotonic() - t0
                out = (proc.stdout or "").strip()
                if proc.returncode == 0 and len(out) > 400 and not _ai_output_has_error(out):
                    return out
                err_src = (proc.stderr or out or "").strip().splitlines()
                err_msg = err_src[0][:160] if err_src else f"short/empty output ({len(out)} chars)"
                print(
                    f"[{datetime.datetime.now().isoformat(timespec='seconds')}] "
                    f"[ResumeTailor AI Warning] {cli_name} exited {proc.returncode} "
                    f"(elapsed={elapsed:.1f}s prompt_chars={len(prompt)} attempt={attempt + 1}/{attempts}): {err_msg}",
                    flush=True,
                )
                err_low = err_msg.lower()
                note_ai_cli_error(cli_name, err_msg)
                is_quota = "quota" in err_low or "rate limit" in err_low
                is_timeout = (not is_quota) and ("print timeout" in err_low or "timed out" in err_low)
                if is_timeout and attempt + 1 < attempts:
                    continue
                break
            except subprocess.TimeoutExpired as exc:
                elapsed = time.monotonic() - t0
                print(
                    f"[{datetime.datetime.now().isoformat(timespec='seconds')}] "
                    f"[ResumeTailor AI Warning] {cli_name} failed "
                    f"(elapsed={elapsed:.1f}s prompt_chars={len(prompt)} attempt={attempt + 1}/{attempts}): {str(exc)[:140]}",
                    flush=True,
                )
                if attempt + 1 < attempts:
                    continue
                break
            except Exception as exc:
                elapsed = time.monotonic() - t0
                print(
                    f"[{datetime.datetime.now().isoformat(timespec='seconds')}] "
                    f"[ResumeTailor AI Warning] {cli_name} failed "
                    f"(elapsed={elapsed:.1f}s prompt_chars={len(prompt)} attempt={attempt + 1}/{attempts}): {str(exc)[:140]}",
                    flush=True,
                )
                break
    return None


def check_local_ai_cli_health(timeout_sec: int = 35) -> dict:
    """
    Execute a live non-interactive health check against configured local AI CLIs
    to catch auth/tier errors (like `IneligibleTierError`) before silent fallback.
    """
    enabled, pref = _get_ai_preferences()
    if not enabled or pref == "none":
        return {
            "ok": True,
            "status": "disabled",
            "cli": "none",
            "path": "",
            "detail": "AI CLI disabled in settings (deterministic mode).",
            "duration_ms": 0,
        }

    agy_bin, claude_bin, gemini_bin = _resolve_local_ai_binaries(
        which_fn=shutil.which,
        exists_fn=os.path.exists,
    )
    agy_model = _resolve_agy_gemini_model(agy_bin)
    candidates = _build_ai_cli_candidates(
        prompt="Reply with ONLY the word: OK",
        pref=pref,
        timeout_sec=timeout_sec,
        agy_bin=agy_bin,
        claude_bin=claude_bin,
        gemini_bin=gemini_bin,
        agy_model=agy_model,
    )
    if not candidates:
        return {
            "ok": False,
            "status": "cli_missing",
            "cli": "",
            "path": "",
            "detail": "No local AI CLI binary found (install agy, claude, or gemini).",
            "duration_ms": 0,
        }

    sandbox_dir, child_env = _ensure_ai_sandbox_dir()
    started = time.perf_counter()
    last_cli = Path(candidates[0][0]).name
    last_err = "AI CLI did not return a valid response."
    for cmd in candidates:
        cli_name = Path(cmd[0]).name
        last_cli = cli_name
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                cwd=str(sandbox_dir),
                env=child_env,
            )
            out = (proc.stdout or "").strip()
            if proc.returncode == 0 and out and not _ai_output_has_error(out):
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                return {
                    "ok": True,
                    "status": "healthy",
                    "cli": cli_name,
                    "path": cmd[0],
                    "detail": f"{cli_name} responded cleanly ({elapsed_ms} ms): {out.splitlines()[0][:60]}",
                    "duration_ms": elapsed_ms,
                }
            err_lines = (proc.stderr or out or "").strip().splitlines()
            last_err = err_lines[0][:180] if err_lines else f"exit code {proc.returncode}"
        except Exception as exc:
            last_err = str(exc)[:180]
            continue

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return {
        "ok": False,
        "status": "error",
        "cli": last_cli,
        "path": candidates[0][0],
        "detail": f"{last_cli} health check failed: {last_err}",
        "duration_ms": elapsed_ms,
    }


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
    for stop_hdr in (
        "\n## Education",
        "\n## Key Personal Projects",
        "\n## Innovation & Personal Projects",
        "\n## Personal Projects",
        "\n## Certifications",
    ):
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


_PROJECT_STOPWORDS = frozenset(
    {
        "with", "that", "this", "from", "team", "work", "your", "across", "using",
        "built", "designed", "driven", "into", "over", "role", "systems", "platform",
        "software", "engineering", "engineer", "experience", "through", "between",
    }
)

_CONCEPT_CLUSTERS = (
    (
        "mission",
        ("pet", "pets", "veterinary", "vet", "animal", "animals", "shelter", "canine", "dog", "dogs", "feline", "rescue", "humane", "wildlife"),
        ("animal", "veterinary", "pet", "shelter", "rescues", "rescue", "canine", "dog"),
        8,
    ),
    (
        "mission",
        ("edtech", "k-12", "k12", "school", "district", "student", "classroom", "lms", "sis"),
        ("edtech", "school", "student", "classroom", "learning", "curriculum"),
        6,
    ),
    (
        "mission",
        ("outdoor", "camping", "campground", "rv", "trail", "trails", "conservation", "parks"),
        ("outdoor", "trail", "trails", "conservation", "camping", "park"),
        6,
    ),
    (
        "engineering",
        ("qa", "quality", "test", "testing", "playwright", "pytest", "automation", "release", "ci/cd", "guardrail", "guardrails", "eval", "evals", "agentic", "ai", "llm", "genai", "security", "observability", "sre", "integration", "integrations", "ats", "greenhouse", "ashby", "open-source", "open source"),
        ("playwright", "unittest", "qa", "quality", "guardrail", "guardrails", "evals", "agentic", "ai", "ci", "ci/cd", "automation", "security", "open-source", "ats", "integrations", "workbench", "verification"),
        2,
    ),
)


def _kw_word_match(kw: str, text_low: str) -> bool:
    clean = (kw or "").strip().lower()
    if not clean or not text_low:
        return False
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(clean)}(?![a-z0-9])", text_low))


def _extract_personal_projects(source_md: str) -> List[dict]:
    """Parse `### Project Title` entries and summaries from Personal Projects sections."""
    m_sec = re.search(
        r"(?im)^##\s+(Key Personal Projects|Innovation & Personal Projects|Personal Projects)\s*\n(.*?)(?=\n##\s+|\Z)",
        source_md or "",
        flags=re.S,
    )
    if not m_sec:
        return []
    section_body = m_sec.group(2).strip()
    if not section_body:
        return []

    projects: List[dict] = []
    for chunk in re.split(r"(?m)^(?=###\s+)", section_body):
        block = chunk.strip()
        if not block.startswith("### "):
            continue
        lines = block.splitlines()
        title = re.sub(r"^###\s+", "", lines[0]).strip()
        body_lines = [ln.strip() for ln in lines[1:] if ln.strip()]
        summary_parts = [re.sub(r"^\s*(?:[-*]|\u2022)\s+", "", ln).strip() for ln in body_lines]
        summary = " ".join(p for p in summary_parts if p)
        projects.append(
            {
                "index": len(projects),
                "title": title,
                "raw_block": block,
                "summary": summary,
                "text_lower": f"{title}\n{summary}".lower(),
            }
        )
    return projects


def _match_passion_context(company: str, role: str, jd_text: str, profile: Optional[dict] = None) -> dict:
    """Match target role/company/JD against `master/profile.json -> passion_profile`."""
    prof = profile if isinstance(profile, dict) else _load_profile_safe()
    pp = prof.get("passion_profile") if isinstance(prof, dict) else None
    if not isinstance(pp, dict):
        pp = {}

    north_star = str(pp.get("career_north_star") or "").strip()
    comp_low = (company or "").strip().lower()
    combined_low = f"{company} {role}\n{jd_text}".lower()

    watchlist_domain_id = ""
    is_watchlist = False
    for w in pp.get("watchlist") or []:
        if not isinstance(w, dict) or w.get("enabled") is False:
            continue
        w_comp = str(w.get("company") or "").strip().lower()
        if w_comp and comp_low and (w_comp == comp_low or w_comp in comp_low or comp_low in w_comp):
            is_watchlist = True
            watchlist_domain_id = str(w.get("domain_id") or "").strip()
            break

    best_dom: Optional[dict] = None
    best_rank = (-1, -1, -1)
    for dom in pp.get("domains") or []:
        if not isinstance(dom, dict) or dom.get("enabled") is False:
            continue
        did = str(dom.get("id") or "").strip()
        dname = str(dom.get("name") or did).strip()
        try:
            weight = int(dom.get("weight") or 3)
        except Exception:
            weight = 3
        matched_kws: List[str] = []
        for raw_kw in dom.get("keywords") or []:
            kw = str(raw_kw or "").strip()
            if kw and _kw_word_match(kw, combined_low):
                matched_kws.append(kw)
        is_wl_dom = bool(watchlist_domain_id and did == watchlist_domain_id)
        if matched_kws or is_wl_dom:
            rank = (1 if is_wl_dom else 0, len(matched_kws), weight)
            if rank > best_rank:
                best_rank = rank
                best_dom = {
                    "id": did,
                    "name": dname,
                    "weight": weight,
                    "matched_keywords": matched_kws[:8],
                }

    return {
        "career_north_star": north_star,
        "matched_domain": best_dom,
        "is_watchlist": is_watchlist,
    }


def _select_relevant_projects(projects: List[dict], role: str, jd_text: str, passion_ctx: dict) -> List[dict]:
    """Score and rank personal projects against target role, JD, and matched passion domain."""
    if not projects:
        return []
    dom = passion_ctx.get("matched_domain") or {}
    dom_text = f"{dom.get('name', '')} {' '.join(dom.get('matched_keywords') or [])}"
    target_low = f"{role} {jd_text} {dom_text}".lower()
    target_tokens = {
        t for t in re.findall(r"[a-z0-9][a-z0-9/+-]{2,}", target_low)
        if len(t) >= 4 and t not in _PROJECT_STOPWORDS
    }

    ranked: List[dict] = []
    for proj in projects:
        p_low = proj["text_lower"]
        p_tokens = {
            t for t in re.findall(r"[a-z0-9][a-z0-9/+-]{2,}", p_low)
            if len(t) >= 4 and t not in _PROJECT_STOPWORDS
        }
        overlap_hits = len(target_tokens & p_tokens)
        score = min(6, overlap_hits)
        mission_boost = 0
        eng_boost = 0

        for kind, target_terms, proj_terms, pts in _CONCEPT_CLUSTERS:
            t_hits = sum(1 for t in target_terms if _kw_word_match(t, target_low))
            p_hits = sum(1 for t in proj_terms if _kw_word_match(t, p_low))
            if t_hits > 0 and p_hits > 0:
                if kind == "mission":
                    mission_boost = max(mission_boost, pts + min(4, t_hits))
                else:
                    eng_boost += min(8, min(t_hits, p_hits + 1) * pts)

        total_score = score + mission_boost + eng_boost
        match_kind = "mission" if mission_boost > 0 else ("engineering" if eng_boost >= 2 or total_score >= 3 else "general")
        item = dict(proj)
        item["relevance_score"] = total_score
        item["match_kind"] = match_kind
        ranked.append(item)

    ranked.sort(key=lambda x: (-x["relevance_score"], x["index"]))
    return ranked


def _reorder_personal_projects_section(resume_md: str, ranked_projects: List[dict]) -> str:
    """Place the highest-relevance personal project first when multiple projects exist."""
    if len(ranked_projects) < 2 or ranked_projects[0].get("relevance_score", 0) <= 0:
        return resume_md

    pattern = re.compile(
        r"(?im)^(##\s+(?:Key Personal Projects|Innovation & Personal Projects|Personal Projects)\s*\n)(.*?)(?=\n##\s+|\Z)",
        flags=re.S,
    )
    m = pattern.search(resume_md)
    if not m:
        return resume_md

    new_body = "\n" + "\n\n".join(p["raw_block"] for p in ranked_projects) + "\n"
    return resume_md[: m.start(2)] + new_body + resume_md[m.end(2) :]


def _build_passion_project_closing(
    company: str,
    role: str,
    passion_ctx: dict,
    ranked_projects: List[dict],
    fallback: str,
) -> str:
    """Generate a natural domain/passion & personal-project closing sentence for the cover letter."""
    dom = passion_ctx.get("matched_domain")
    top_proj = ranked_projects[0] if ranked_projects and ranked_projects[0].get("relevance_score", 0) >= 3 else None
    possessive = "'" if company.strip().endswith(("s", "S")) else "'s"

    if top_proj and top_proj.get("match_kind") == "mission":
        if dom:
            return (
                f"In addition, {company}{possessive} mission in **{dom['name']}** resonates deeply with me personally—"
                f"outside of work, I designed and shipped **{top_proj['title']}**, bringing structured product engineering "
                f"and reliable delivery to a mission I care deeply about."
            )
        return (
            f"In addition, as a hands-on builder in the community (**{top_proj['title']}**), {company}{possessive} mission resonates "
            f"strongly—I look forward to bringing client-first ownership and reliable execution to your team."
        )

    if top_proj and top_proj.get("match_kind") == "engineering":
        return (
            f"Outside of work, I also practice what I preach by building **{top_proj['title']}**, combining agentic AI "
            f"workflows, automated release verification gates, and pragmatic systems architecture—craft I would bring "
            f"directly to **{company}** as **{role}**."
        )

    if dom:
        return (
            f"Finally, {company}{possessive} focus in **{dom['name']}** aligns directly with the mission-driven teams I am targeting "
            f"most—I would welcome the opportunity to bring both deep operational rigor and genuine domain enthusiasm to **{role}**."
        )

    return fallback


def _build_heuristic_cover_paragraphs(
    company: str,
    role: str,
    domain: str,
    themes_phrase: str,
    jd_text: str,
    source_md: str,
    passion_ctx: Optional[dict] = None,
    ranked_projects: Optional[List[dict]] = None,
) -> Tuple[str, str, str]:
    """Construct tailored cover-letter body paragraphs dynamically from source_md facts, projects, and passion profile."""
    facts = _extract_resume_career_facts(source_md)
    recent_role = facts["recent_role"]
    recent_comp = facts["recent_company"]
    recent_label = f"**{recent_role} at {recent_comp}**" if recent_comp else f"**{recent_role}**"
    earlier_companies = _format_companies_phrase(facts["companies"][1:] or facts["companies"][:2])
    all_companies = _format_companies_phrase(facts["companies"][:4])

    p_ctx = passion_ctx if isinstance(passion_ctx, dict) else _match_passion_context(company, role, jd_text)
    r_projs = (
        ranked_projects
        if ranked_projects is not None
        else _select_relevant_projects(_extract_personal_projects(source_md), role, jd_text, p_ctx)
    )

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
        default_close = (
            f"What excites me most about **{company}** is the chance to bring this blend of client advocacy, deep technical troubleshooting, and structured execution directly to your team."
        )
        p3 = p3_core + _build_passion_project_closing(company, role, p_ctx, r_projs, default_close)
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
        p3_core = (
            (top_b[1] + " ") if len(top_b) > 1
            else f"Most recently as {recent_label}, I connected production telemetry, alerting governance, and automated quality validation. "
        )
        default_close = f"I would welcome the opportunity to bring this quality-engineering rigor to **{company}** as **{role}**."
        p3 = p3_core + _build_passion_project_closing(company, role, p_ctx, r_projs, default_close)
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
        p3_core = f"Most recently as {recent_label}, I drove cross-team reliability standards, operational tooling, and stakeholder alignment. "
        default_close = f"I look forward to bringing this people-first, accountable leadership to **{company}**."
        p3 = p3_core + _build_passion_project_closing(company, role, p_ctx, r_projs, default_close)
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
        p3_core = (
            (top_b[1] + " ") if len(top_b) > 1
            else f"Previously across {earlier_companies}, I owned CI/CD pipelines, release governance, and production monitoring for cloud platforms. "
        )
        default_close = f"I am excited to bring this operational rigor and automation velocity to **{company}**."
        p3 = p3_core + _build_passion_project_closing(company, role, p_ctx, r_projs, default_close)
    return p1, p2, p3


def _strip_legacy_edu_years(resume_md: str) -> str:
    """Remove graduation/certification years older than ~15 years from the Education section only."""
    m_edu = re.search(r"(^##\s+Education[^\n]*\n)([\s\S]*?)(?=\n##\s+|\Z)", resume_md, flags=re.IGNORECASE | re.MULTILINE)
    if not m_edu:
        return resume_md
    body = re.sub(r"\s*\(\s*(?:19\d{2}|200\d|201[01])\s*\)", "", m_edu.group(2))
    return resume_md[: m_edu.start(2)] + body + resume_md[m_edu.end(2) :]


def _inject_selected_impact_section(
    resume_md: str,
    domain: str,
    bullets: List[str],
) -> str:
    """Insert a crisp 3-bullet top-of-page Selected Impact block right below Summary for Implementation/QA roles."""
    if domain not in ("implementation", "qa") or "## selected " in resume_md.lower():
        return resume_md
    domain_kws = (
        ("implementation", "integration", "onboarding", "migration", "client", "customer", "oneroster", "sis", "lms", "district", "playbook", "escalation")
        if domain == "implementation"
        else ("qa", "quality", "test", "automation", "release", "selenium", "playwright", "gate", "ci/cd", "80%", "jira", "regression")
    )
    picked = _pick_domain_bullets(bullets, domain_kws, limit=3)
    if len(picked) < 2:
        return resume_md
    heading = "## Selected Implementation & Delivery Impact" if domain == "implementation" else "## Selected Quality Engineering Impact"
    block = f"{heading}\n\n" + "\n".join(f"- {b}" for b in picked) + "\n\n"

    for marker in ("## Core Competencies", "## Professional Experience"):
        idx = resume_md.find(marker)
        if idx > 0:
            return resume_md[:idx].rstrip() + "\n\n" + block + resume_md[idx:]
    return resume_md


def _deterministic_tailor(
    company: str,
    role: str,
    jd_text: str,
    selected_track: str,
    base_resume_md: str,
    master_resume_md: str,
) -> Tuple[str, str]:
    """Build a clean, emoji-free, role-aligned resume and domain/passion-aware cover letter without AI CLI."""
    source_md = base_resume_md or master_resume_md
    domain = _classify_role_domain(role, selected_track, jd_text)
    cand_name, contact_line, signoff_contact = _extract_contact_metadata(source_md)
    passion_ctx = _match_passion_context(company, role, jd_text)
    ranked_projects = _select_relevant_projects(_extract_personal_projects(source_md), role, jd_text, passion_ctx)
    facts = _extract_resume_career_facts(source_md)

    # 1. Tailor Resume Headline & Clean Contact Line (zero emojis)
    clean_lines = _strip_emojis(source_md).splitlines()
    out_lines: List[str] = []
    headline_by_domain = {
        "implementation": f"**{role} | Technical Implementations, Integrations & Customer Enablement**",
        "qa": f"**{role} | Product QA, Test Strategy & Release Verification**",
        "director": f"**{role} | IT Operations, Enterprise Systems & Cross-Functional Leadership**",
        "cloudops": f"**{role} | Observability, Dashboards & Cloud Operations**",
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
    tailored_resume = _strip_legacy_edu_years(tailored_resume)
    tailored_resume = _inject_selected_impact_section(tailored_resume, domain, facts.get("bullets") or [])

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

    # Put highest-relevance personal project first when multiple projects exist
    if ranked_projects:
        tailored_resume = _reorder_personal_projects_section(tailored_resume, ranked_projects)

    # 2. Tailor Domain-, Passion- & Project-Aware Cover Letter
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
        passion_ctx=passion_ctx,
        ranked_projects=ranked_projects,
    )
    header_block = f"# {cand_name}\n{contact_line}\n\n{today_str}\n\nHiring Team\n{company}\n\n**Re: {role}**\n\nDear {company} Hiring Team,\n"
    closing = (
        f"Thank you for your time and consideration. I would welcome the opportunity to discuss how my background aligns with **{company}**'s goals for **{role}**.\n\n"
        f"Sincerely,\n\n**{cand_name}**" + (f"\n{signoff_contact}" if signoff_contact else "")
    )
    tailored_cover = f"{header_block}\n{p1}\n\n{p2}\n\n{p3}\n\n{closing}\n"
    return tailored_resume, tailored_cover


def _emit_progress(
    progress_cb: Optional[Callable[[str, str, int, str], None]],
    step_key: str,
    label: str,
    percent: int,
    detail: str = "",
) -> None:
    if not progress_cb:
        return
    try:
        progress_cb(step_key, label, percent, detail)
    except Exception:
        pass


def tailor_resume_and_cover_letter(
    company: str,
    role: str,
    jd_text: str,
    selected_track: str,
    base_resume_md: str,
    company_research_md: str = "",
    master_resume_md: str = "",
    use_ai: bool = True,
    progress_cb: Optional[Callable[[str, str, int, str], None]] = None,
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
        passion_ctx = _match_passion_context(company, role, clean_jd)
        ranked_projects = _select_relevant_projects(_extract_personal_projects(base_md or master_md), role, clean_jd, passion_ctx)
        matched_dom = passion_ctx.get("matched_domain")
        dom_line = (
            f"{matched_dom['name']} (weight {matched_dom['weight']}/5; matched: {', '.join(matched_dom['matched_keywords']) or 'watchlist company'})"
            if matched_dom
            else "None directly matched — keep focus on technical & customer impact"
        )
        proj_lines = "\n".join(
            f"- {p['title']} (relevance {p['relevance_score']}, focus {p['match_kind']}): {p['summary'][:240]}"
            for p in ranked_projects[:3]
        ) or "None listed"

        story_bank_block = ""
        try:
            import story_bank
            ws_master_md = MASTER_MD_PATH.read_text(encoding="utf-8") if MASTER_MD_PATH.exists() else ""
            if story_bank.should_load_workspace_story_bank(master_md, ws_master_md):
                matched_stories = story_bank.match_relevant_stories(f"{company} {role}\n{clean_jd[:1800]}", limit=2)
                formatted_sb = story_bank.format_stories_for_prompt(matched_stories, max_chars=1200)
                if formatted_sb:
                    story_bank_block = (
                        "\nVERIFIED CAREER STORY BANK HIGHLIGHTS (OPTIONAL DEPTH FOR COVER LETTER):\n"
                        f"{formatted_sb}\n"
                    )
        except Exception:
            story_bank_block = ""

        prompt = f"""You are an executive resume & cover letter strategist customizing application materials for a specific job posting.

TARGET APPLICATION:
- Company: {company}
- Role: {role}
- Selected Track Focus: {selected_track}

CANDIDATE PASSION & DOMAIN ALIGNMENT CONTEXT:
- Career North Star: {passion_ctx.get('career_north_star') or 'Partner closely with customers and engineering to ship reliable products.'}
- Matched Passion Domain: {dom_line}
- Watchlist Target Company: {'Yes' if passion_ctx.get('is_watchlist') else 'No'}
- Ranked Personal Projects from Master Resume:
{proj_lines}{story_bank_block}

JOB DESCRIPTION:
{clean_jd[:5500]}

COMPANY RESEARCH CONTEXT:
{(company_research_md or '')[:1200]}

STARTING TRACK RESUME:
{base_md[:6000]}

CANONICAL SOURCE OF TRUTH (MASTER RESUME):
{master_md[:8000]}

NON-NEGOTIABLE GUARDRAILS:
1. ZERO FABRICATION OR OVERCLAIMING: ONLY cite employers, schools, titles, projects, and date ranges present in the CANONICAL MASTER RESUME above. Never invent any employer, school, project, metric, or date; NEVER inflate or alter job titles (e.g., never add "Staff", "Principal", or "Director"); and NEVER claim infrastructure, Kubernetes, Terraform, or IaC management unless explicitly stated in the canonical master resume.
2. ZERO EMOJIS: Do not use any emoji characters anywhere in the resume or cover letter. Separate contact items with " · ".
3. RESUME TAILORING FOR EXACT ROLE ({role}):
   - STRICT LENGTH & 6-SECOND SKIM DISCIPLINE: Keep total length between **620 and 720 words** so the PDF fits strictly within **2 pages** (never spill onto page 3). Omit graduation years and legacy certifications older than 15 years unless explicitly requested by the JD.
   - Keep Markdown sections cleanly structured:
     - `# <Name>`
     - `**<Customized Role-Aligned Headline>**`
     - `<Single contact line with · separators>`
     - `## Professional Summary` (2–3 crisp sentences tailored directly to {company} and {role})
     - For **Implementation / Solutions / Integrations / Customer Success** or **QA / Quality / Release** roles: include `## Selected <Domain> Impact` with 3 concise high-signal bullets right below Summary surfacing your strongest verified domain wins in the top third of Page 1, and reframe recent CloudOps/SRE roles around stakeholder delivery, migration playbooks, release verification, and Tier-3 troubleshooting.
     - For **Observability / Monitoring / CloudOps** roles: lead bullets with concrete dashboarding, telemetry migrations, alerting hygiene, operational outcomes, and internal tooling grounded strictly in the canonical master resume, without inventing infrastructure or Kubernetes claims.
     - `## Core Competencies` (4–5 concise bold-labeled bullets reordered and emphasized for {role}'s top JD requirements)
     - `## Professional Experience` with EVERY verified employer header formatted strictly on two lines:
       `### <Role> | <Company – Location>`
       `<Date Range>`
       Follow each with concise, impact-focused bullets reframed to highlight the experience most relevant to {role}. Condense roles older than ~12 years into a single compact summary block (keeping campus/school leadership only when targeting K-12 EdTech or Director of Technology roles).
     - Preserve `## Key Personal Projects` (ordering the highest-relevance personal project first when applicable, keeping 1 concise bullet per project) and `## Education`.
4. COVER LETTER TAILORING (240–320 words, modern executive tone, zero fluff):
   - Format with `# <Name>`, `<Single contact line>`, today's date ({datetime.date.today().strftime("%B %d, %Y")}), `Hiring Team`, `{company}`, `**Re: {role}**`, `Dear {company} Hiring Team,`, 3 focused paragraphs addressing {company}'s actual mission/product and {role}'s specific responsibilities with 2–3 concrete truthful career examples (never dump unrelated observability boilerplate unless the role is CloudOps/SRE), naturally weave in genuine domain passion and the highest-relevance personal project above when strongly aligned, and end with a clean sign-off.

Return ONLY the two documents delimited exactly by these two markers and nothing else:
===RESUME_MD===
(full tailored resume markdown)
===COVER_LETTER_MD===
(full tailored cover letter markdown)"""

        _emit_progress(
            progress_cb,
            "tailor_resume",
            "Creating custom resume & cover letter (AI)",
            50,
            f"Aligning verified master resume achievements to {role} at {company}...",
        )
        raw_out = _run_local_ai_cli(prompt, timeout_sec=210)
        if raw_out and "===RESUME_MD===" in raw_out and "===COVER_LETTER_MD===" in raw_out:
            _emit_progress(
                progress_cb,
                "tailor_cover",
                "Validating custom resume & cover letter",
                72,
                "Verifying employers and facts against canonical master resume...",
            )
            try:
                res_part = raw_out.split("===RESUME_MD===", 1)[1].split("===COVER_LETTER_MD===", 1)[0].strip()
                cov_part = raw_out.split("===COVER_LETTER_MD===", 1)[1].strip()
                # Strip accidental fenced markdown wrappers
                res_part = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", res_part, flags=re.IGNORECASE).strip()
                cov_part = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", cov_part, flags=re.IGNORECASE).strip()
                res_part = _strip_emojis(res_part)
                cov_part = _strip_emojis(cov_part)
                if _validate_tailored_resume(res_part, master_md, company) and len(cov_part) >= 500:
                    _emit_progress(
                        progress_cb,
                        "tailor_cover",
                        "Custom resume & cover letter ready",
                        76,
                        "AI-tailored strictly from canonical master resume.",
                    )
                    return {
                        "resume_md": res_part + "\n",
                        "cover_letter_md": cov_part + "\n",
                        "used_ai": True,
                        "notes": "AI-tailored strictly from master-resume.md and full job description.",
                    }
            except Exception:
                pass
        _emit_progress(
            progress_cb,
            "tailor_cover",
            "Creating custom cover letter & resume",
            72,
            "Applying domain-aligned deterministic tailoring...",
        )
    else:
        _emit_progress(
            progress_cb,
            "tailor_resume",
            "Creating tailored resume",
            56,
            "Aligning summary and core competencies to selected track...",
        )
        _emit_progress(
            progress_cb,
            "tailor_cover",
            "Creating tailored cover letter",
            72,
            f"Customizing cover letter for {company} — {role}...",
        )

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
    progress_cb: Optional[Callable[[str, str, int, str], None]] = None,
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
        _emit_progress(progress_cb, "fetch_jd", "Fetching job posting & salary details", 14, "Retrieving posting details from URL...")
        fetched_meta = fetch_job_posting_from_url(job_url)
        if fetched_meta.get("ok") and fetched_meta.get("jd_text"):
            merged_jd = merge_job_descriptions(pasted_jd, fetched_meta["jd_text"])
            if not app_rec.get("salary_range") and fetched_meta.get("salary_range"):
                app_rec["salary_range"] = fetched_meta["salary_range"]
            if (not app_rec.get("location") or app_rec.get("location") == "Remote") and fetched_meta.get("location"):
                app_rec["location"] = fetched_meta["location"]
    else:
        _emit_progress(progress_cb, "fetch_jd", "Reading saved job description", 14, "Using captured job description...")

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

    _emit_progress(
        progress_cb,
        "select_track",
        "Selecting optimal resume track",
        30,
        f"Selected track: {TRACK_LABELS.get(selected_track, selected_track)}",
    )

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
        progress_cb=progress_cb,
    )

    (app_dir / "resume.md").write_text(tailored["resume_md"], encoding="utf-8")
    (app_dir / "cover-letter.md").write_text(tailored["cover_letter_md"], encoding="utf-8")
    _emit_progress(progress_cb, "tailor_cover", "Saved custom resume & cover letter", 78, "Wrote tailored Markdown documents.")

    _emit_progress(progress_cb, "ats_fit", "Computing ATS keyword fit score & analysis", 84, "Scoring matched and opportunity keywords...")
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

    _emit_progress(progress_cb, "build_exports", "Exporting HTML, DOCX & PDF files", 91, "Compiling styled resume and cover letter exports...")
    exports = build_application_docs(slug)

    _emit_progress(progress_cb, "finalize", "Updating pipeline tracker", 97, "Saving application metadata and export paths...")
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
