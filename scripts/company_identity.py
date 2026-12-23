#!/usr/bin/env python3
"""
Resolve a company's real web domain (used for logos) from the signals we already have:
known website, non-ATS job URL host, Workday tenant, URLs/emails in the JD, then web search /
domain probing. Candidates are verified by fetching the homepage and checking that it mentions
the company, so a wrong guess never becomes a (broken) logo.

Used by:
  * dashboard `/api/app/<slug>/research` (the "Auto Research" button), and
  * `backfill_missing_domains()` (called periodically by the server for apps with no domain yet).

The dashboard already renders logos from `company_domain`, so saving it is all that is needed.
"""

from __future__ import annotations

import datetime
import re
import urllib.parse
from typing import Dict, List, Optional

import company_researcher as cr
from job_manager import load_tracker, save_tracker

_LEGAL_SUFFIX_RE = re.compile(
    r"\s+(llc|l l c|inc|incorporated|corp|corporation|co|company|ltd|limited|plc|gmbh|lp|llp)$", re.I
)
_TWO_PART_TLDS = {"co", "com", "org", "net", "ac", "gov", "edu"}
_RETRY_AFTER = datetime.timedelta(days=7)
_NOT_COMPANY_DOMAINS = (
    "duckduckgo.com", "google.com", "bing.com", "yahoo.com", "facebook.com", "twitter.com", "x.com",
    "instagram.com", "youtube.com", "wikipedia.org", "crunchbase.com", "glassdoor.com", "g2.com",
    "zoominfo.com", "indeed.com", "linkedin.com", "reddit.com", "github.com",
)


def clean_company_name(company: str) -> str:
    name = re.sub(r"[.,]", "", (company or "").strip())
    return _LEGAL_SUFFIX_RE.sub("", name).strip()


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


_ACRONYM_STOPWORDS = {"of", "the", "for", "and", "in", "at", "to", "a", "an", "on"}


def _company_acronym(company: str) -> str:
    """Return lowercase initials for 3-6 word org names (e.g. 'Western Electricity Coordinating Council' -> 'wecc')."""
    words = [
        w for w in re.findall(r"[A-Za-z0-9]+", clean_company_name(company))
        if w.lower() not in _ACRONYM_STOPWORDS
    ]
    if 3 <= len(words) <= 6:
        acr = "".join(w[0].lower() for w in words)
        if acr.isalpha():
            return acr
    return ""


def registrable_domain(host: str) -> str:
    """`careers.acme.com` -> `acme.com` (handles simple `.co.uk` style suffixes)."""
    parts = [p for p in (host or "").lower().strip(".").removeprefix("www.").split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    if len(parts[-1]) == 2 and parts[-2] in _TWO_PART_TLDS:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _host_of(url: str) -> str:
    try:
        return urllib.parse.urlparse(url if "//" in url else f"//{url}").netloc.lower().split(":")[0]
    except Exception:
        return ""


def candidate_domains(
    company: str,
    job_url: str = "",
    jd_text: str = "",
    known_website: str = "",
) -> List[str]:
    """Ordered, de-duplicated domain candidates (most trustworthy first)."""
    name = clean_company_name(company)
    slug = _slug(name)
    out: List[str] = []

    def add(dom: str) -> None:
        dom = registrable_domain(dom)
        if dom and "." in dom and dom not in out and not cr._is_ats_or_mailer_domain(dom):
            out.append(dom)

    if known_website:
        add(_host_of(known_website))

    host = _host_of(job_url)
    if host:
        m = re.match(r"^([a-z0-9-]+)\.wd\d+\.myworkdayjobs\.com$", host)
        m_bamboo = re.match(r"^([a-z0-9-]+)\.bamboohr\.(?:com|co\.uk)$", host)
        if m:
            for tld in ("com", "org", "edu"):
                add(f"{m.group(1)}.{tld}")
        elif m_bamboo:
            add(f"{m_bamboo.group(1)}.com")
        elif host in (
            "jobs.ashbyhq.com",
            "boards.greenhouse.io",
            "job-boards.greenhouse.io",
            "jobs.lever.co",
            "careers.kula.ai",
            "apply.workable.com",
            "jobs.smartrecruiters.com",
        ):
            path_parts = [p for p in urllib.parse.urlparse(job_url).path.split("/") if p]
            if path_parts:
                ats_slug = re.sub(r"[^a-z0-9-]", "", path_parts[0].lower())
                if len(ats_slug) >= 3:
                    for tld in ("com", "io", "co", "ai", "org"):
                        add(f"{ats_slug}.{tld}")
        elif not cr._is_ats_or_mailer_domain(host):
            add(host)

    # URLs / emails in the JD whose domain looks like the company (e.g. "www.leap.com").
    acr = _company_acronym(company)
    if jd_text and (slug or acr):
        for m in re.finditer(r"(?:https?://|www\.|@)([a-z0-9][a-z0-9.-]*\.[a-z]{2,})", jd_text.lower()):
            dom = registrable_domain(m.group(1))
            dom_lbl = _slug(dom.split(".")[0])
            if (
                (slug and (slug[:4] in dom_lbl or dom_lbl in slug))
                or (acr and (dom_lbl == acr or dom_lbl.startswith(acr)))
            ):
                add(dom)

    # Multi-word org acronyms (e.g. WECC -> wecc.org, WGU -> wgu.edu) before long concatenated slugs.
    if acr:
        for tld in ("org", "com", "edu", "gov", "io"):
            add(f"{acr}.{tld}")

    if len(slug) >= 3:
        for tld in ("com", "org", "edu", "io", "co", "ai"):
            add(f"{slug}.{tld}")
    return out


def verify_domain(domain: str, company: str) -> bool:
    """True when the domain's homepage loads and mentions the company name or its acronym."""
    name = clean_company_name(company).lower()
    tokens = [t for t in re.split(r"[^a-z0-9]+", name) if len(t) >= 4] or [_slug(name)]
    acr = _company_acronym(company)
    for url in (f"https://www.{domain}", f"https://{domain}"):
        title, desc, excerpt = cr._extract_meta_from_site(url)
        raw_text = f"{title} {desc} {excerpt}"
        if not raw_text.strip():
            continue
        hay = _slug(raw_text)
        if any(_slug(t) in hay for t in tokens if t):
            return True
        if acr and re.search(rf"\b{re.escape(acr)}\b", raw_text, re.I):
            return True
    return False


def resolve_company_domain(
    company: str,
    job_url: str = "",
    jd_text: str = "",
    known_website: str = "",
    use_web_search: bool = True,
) -> Dict[str, str]:
    """Return `{"domain", "website"}` (empty strings when nothing verifiable was found)."""
    for dom in candidate_domains(company, job_url, jd_text, known_website)[:12]:
        if verify_domain(dom, company):
            return {"domain": dom, "website": f"https://www.{dom}"}
    if use_web_search:
        try:
            info = cr._search_web_company(clean_company_name(company))
            site = str(info.get("website") or "")
            dom = registrable_domain(_host_of(site))
            label = _slug(dom.split(".")[0])
            acr = _company_acronym(company)
            related = bool(label) and (
                label[:4] in _slug(company)
                or _slug(clean_company_name(company))[:4] in label
                or (bool(acr) and (label == acr or label.startswith(acr)))
            )
            if (
                dom
                and related
                and dom not in _NOT_COMPANY_DOMAINS
                and not cr._is_ats_or_mailer_domain(dom)
                and verify_domain(dom, company)
            ):
                return {"domain": dom, "website": site}
        except Exception:
            pass
    return {"domain": "", "website": ""}


def apply_company_domain(company: str, domain: str, website: str = "", force: bool = False) -> int:
    """Save the domain on every application for the same company. Returns records updated."""
    if not domain:
        return 0
    key = _slug(clean_company_name(company))
    tracker = load_tracker()
    n = 0
    for a in tracker.get("applications", []):
        if _slug(clean_company_name(str(a.get("company") or ""))) != key:
            continue
        if force or not a.get("company_domain"):
            a["company_domain"] = domain
            if website and (force or not a.get("company_website")):
                a["company_website"] = website
            n += 1
    if n:
        save_tracker(tracker)
    return n


def backfill_missing_domains(limit: int = 3, now: Optional[datetime.datetime] = None) -> int:
    """
    Resolve domains for applications that have none (at most `limit` companies per call, each retried
    no more than weekly when nothing is found). Returns the number of records updated.
    """
    now = now or datetime.datetime.now().astimezone()
    tracker = load_tracker()
    todo: Dict[str, dict] = {}
    for a in tracker.get("applications", []):
        if a.get("company_domain") or a.get("logo_url"):
            continue
        company = str(a.get("company") or "").strip()
        key = _slug(clean_company_name(company))
        if not key or key in todo:
            continue
        tried = str(a.get("company_domain_checked_at") or "")
        try:
            if tried and now - datetime.datetime.fromisoformat(tried) < _RETRY_AFTER:
                continue
        except ValueError:
            pass
        todo[key] = a
    updated = 0
    for a in list(todo.values())[: max(0, limit)]:
        company = str(a.get("company") or "")
        jd_text = ""
        try:
            from job_manager import APPS_DIR

            jd_path = APPS_DIR / str(a.get("slug")) / "job-description.md"
            jd_text = jd_path.read_text(encoding="utf-8") if jd_path.exists() else ""
        except Exception:
            pass
        res = resolve_company_domain(company, str(a.get("job_url") or ""), jd_text)
        if res["domain"]:
            updated += apply_company_domain(company, res["domain"], res["website"])
        else:
            _mark_checked(company, now)
    return updated


def _mark_checked(company: str, now: datetime.datetime) -> None:
    key = _slug(clean_company_name(company))
    tracker = load_tracker()
    for a in tracker.get("applications", []):
        if _slug(clean_company_name(str(a.get("company") or ""))) == key:
            a["company_domain_checked_at"] = now.isoformat(timespec="seconds")
    save_tracker(tracker)


if __name__ == "__main__":
    import sys

    print(f"Updated {backfill_missing_domains(limit=int(sys.argv[1]) if len(sys.argv) > 1 else 50)} application(s).")
