#!/usr/bin/env python3
"""
Multi-Board Job Search & Discovery Engine + 8-Hour Automated GitHub Backup
for the Job Search Command Center.

Capabilities:
  1. Live Multi-Board Job Search (`search_job_boards`):
     - Queries multiple public job board APIs & feeds in parallel:
       * Greenhouse Public Job Boards (Grafana Labs, Instructure, Clever, Datadog, GitLab,
         Lucid, Podium, BambooHR, Recursion, MX, etc.)
       * Remotive Remote Tech Jobs API (DevOps/SRE, QA, Software/Systems, Product)
       * Jobicy USA Remote Tech Jobs API
       * Arbeitnow Tech Job Board API
     - Scores every discovered job against the candidate's resume tracks (`analyze_fit` &
       `select_best_track`), tags matched keywords, and ranks high-fit roles first.
     - Generates 1-click deep-search URLs for LinkedIn Jobs, BuiltIn, Indeed,
       Glassdoor, HigherEdJobs, and EdTech job boards.
  2. Automated 8-Hour GitHub Backup (`run_github_backup`):
     - Commits and pushes any new/updated job applications, email timelines, or reports
       to `origin/main` (`https://github.com/YOUR_GITHUB_USER/job-search-starter.git`)
       every 8 hours (and on-demand via 1-click in the Dashboard).
"""

from __future__ import annotations

import concurrent.futures
import datetime
import html
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from gdrive_sync import call_webhook_get
from job_manager import (
    TRACKS_DIR,
    TRACK_LABELS,
    analyze_fit,
    choose_best_track,
    load_tracker,
    now_iso,
    slugify,
)
from slack_notify import load_sync_state, save_sync_state

ROOT_DIR = Path(__file__).resolve().parent.parent
DISCOVERED_CACHE_PATH = ROOT_DIR / "tracker" / "discovered_jobs.json"
ATS_COMPANY_CACHE_PATH = ROOT_DIR / "tracker" / "ats_company_cache.json"
_ATS_CACHE_LOCK = threading.Lock()

# Target Greenhouse public boards for broad cloud, observability, EdTech & climate tech employers
GREENHOUSE_BOARDS = [
    {"token": "grafanalabs", "company": "Grafana Labs", "category": "Observability / CloudOps"},
    {"token": "datadog", "company": "Datadog", "category": "Observability / CloudOps"},
    {"token": "honeycomb", "company": "Honeycomb", "category": "Observability / OpenTelemetry"},
    {"token": "cribl", "company": "Cribl", "category": "Observability / Telemetry"},
    {"token": "elastic", "company": "Elastic", "category": "Observability / CloudOps"},
    {"token": "cloudflare", "company": "Cloudflare", "category": "CloudOps / SRE"},
    {"token": "cockroachlabs", "company": "Cockroach Labs", "category": "Cloud Infrastructure"},
    {"token": "gitlab", "company": "GitLab", "category": "DevOps / Remote"},
    {"token": "instructure", "company": "Instructure", "category": "EdTech"},
    {"token": "clever", "company": "Clever", "category": "EdTech Integration"},
    {"token": "classdojo", "company": "ClassDojo", "category": "EdTech"},
    {"token": "quizlet", "company": "Quizlet", "category": "EdTech"},
    {"token": "duolingo", "company": "Duolingo", "category": "EdTech"},
    {"token": "khanacademy", "company": "Khan Academy", "category": "EdTech"},
    {"token": "newsela", "company": "Newsela", "category": "EdTech"},
    {"token": "planetlabs", "company": "Planet Labs", "category": "Climate / Geospatial"},
    {"token": "watershed", "company": "Watershed", "category": "Climate Tech"},
]

ASHBY_BOARDS = [
    {"token": "posthog", "company": "PostHog", "category": "Observability / DevTools"},
    {"token": "snyk", "company": "Snyk", "category": "DevSecOps / Cloud"},
    {"token": "render", "company": "Render", "category": "Cloud Platform"},
    {"token": "supabase", "company": "Supabase", "category": "Cloud / Data Platform"},
    {"token": "linear", "company": "Linear", "category": "SaaS Engineering"},
    {"token": "notion", "company": "Notion", "category": "SaaS / Platform"},
    {"token": "ramp", "company": "Ramp", "category": "Enterprise SaaS"},
]

# Relevance keywords for filtering broad job boards to the candidate's target domains
RELEVANCE_TERMS = [
    "cloudops",
    "sre",
    "site reliability",
    "reliability engineer",
    "observability",
    "grafana",
    "telemetry",
    "devops",
    "platform engineer",
    "infrastructure",
    "quality assurance",
    "quality engineering",
    "quality engineer",
    "qa ",
    "qa,",
    "test automation",
    "test engineering",
    "release engineer",
    "release manager",
    "solutions engineer",
    "solutions architect",
    "forward deployed",
    "forward deployed product manager",
    "resident solutions architect",
    "integration engineer",
    "partner solutions",
    "onboarding",
    "implementation",
    "integration",
    "enablement",
    "platform operations",
    "edtech",
    "technical operations",
    "director of technology",
    "it operations",
    "systems engineer",
    "support engineer",
    "customer solutions",
]

EXCLUDE_TITLE_TERMS = [
    "account executive",
    "business development representative",
    "bdr",
    "sdr",
    "counselor",
    "custodian",
    "nurse",
    "legal counsel",
    "paralegal",
    "tax ",
    "payroll",
    "accounting",
    "graphic designer",
    "ios developer",
    "android developer",
    "frontend engineer",
    "front-end engineer",
    "fullstack engineer",
    "full-stack engineer",
    "full stack engineer",
    "l1 support",
    "tier 1",
    "tier-1",
    "help desk",
    "helpdesk",
    "part-time",
    "part time",
    "internship",
]

NON_US_LOCATIONS = (
    "canada",
    "ontario",
    "toronto",
    "vancouver",
    "british columbia",
    "spain",
    "portugal",
    "greece",
    "switzerland",
    "italy",
    "belgium",
    "austria",
    "denmark",
    "finland",
    "norway",
    "czech",
    "hungary",
    "bulgaria",
    "serbia",
    "croatia",
    "estonia",
    "latvia",
    "lithuania",
    "ukraine",
    "turkey",
    "united kingdom",
    "uk",
    "london",
    "england",
    "scotland",
    "germany",
    "berlin",
    "munich",
    "india",
    "bangalore",
    "bengaluru",
    "hyderabad",
    "pune",
    "mumbai",
    "australia",
    "sydney",
    "melbourne",
    "new zealand",
    "brazil",
    "france",
    "paris",
    "poland",
    "mexico",
    "ireland",
    "dublin",
    "japan",
    "tokyo",
    "singapore",
    "netherlands",
    "amsterdam",
    "sweden",
    "emea",
    "apac",
    "latam",
    "europe",
    "romania",
    "israel",
    "philippines",
    "colombia",
    "argentina",
    "chile",
    "peru",
    "costa rica",
    "korea",
    "taiwan",
    "china",
    "hong kong",
    "vietnam",
    "thailand",
    "indonesia",
    "malaysia",
    "south africa",
    "egypt",
    "nigeria",
    "kenya",
    "uae",
    "dubai",
)

US_REGION_EXCLUSIONS = re.compile(
    r"\b(east coast|mid[- ]atlantic|southeast|northeast|new england)\b",
    re.IGNORECASE,
)

US_OR_GLOBAL_REMOTE_PATTERN = re.compile(
    r"(\b(united states|usa|u\.s\.|us|americas|north america|global|worldwide|anywhere|mountain|west|western|central|pacific|pst|mst)\b|^remote$|^remote\s*[-–/]\s*us)",
    re.IGNORECASE,
)

_US_STATE_MAP = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california",
    "CO": "colorado", "CT": "connecticut", "DE": "delaware", "FL": "florida", "GA": "georgia",
    "HI": "hawaii", "ID": "idaho", "IL": "illinois", "IN": "indiana", "IA": "iowa",
    "KS": "kansas", "KY": "kentucky", "LA": "louisiana", "ME": "maine", "MD": "maryland",
    "MA": "massachusetts", "MI": "michigan", "MN": "minnesota", "MS": "mississippi",
    "MO": "missouri", "MT": "montana", "NE": "nebraska", "NV": "nevada", "NH": "new hampshire",
    "NJ": "new jersey", "NM": "new mexico", "NY": "new york", "NC": "north carolina",
    "ND": "north dakota", "OH": "ohio", "OK": "oklahoma", "OR": "oregon", "PA": "pennsylvania",
    "RI": "rhode island", "SC": "south carolina", "SD": "south dakota", "TN": "tennessee",
    "TX": "texas", "UT": "utah", "VT": "vermont", "VA": "virginia", "WA": "washington",
    "WV": "west virginia", "WI": "wisconsin", "WY": "wyoming", "DC": "district of columbia",
}


def _load_profile_location_config() -> tuple[str, List[str], List[str]]:
    """Return (candidate_location_str, local_match_terms, target_state_abbrs) from master/profile.json."""
    prof_path = ROOT_DIR / "master" / "profile.json"
    cand_loc = ""
    pref_locs: List[str] = []
    if prof_path.exists():
        try:
            prof = json.loads(prof_path.read_text(encoding="utf-8"))
            cand_loc = str((prof.get("candidate") or {}).get("location") or "").strip()
            pref_locs = [str(x).strip() for x in ((prof.get("search_preferences") or {}).get("locations") or []) if x]
        except Exception:
            pass
    raw_locs = [cand_loc] + pref_locs
    terms: List[str] = []
    state_abbrs: List[str] = []
    ignore = {"united states", "usa", "us", "remote", "city", "state", "your city", "your location"}
    for loc in raw_locs:
        cleaned = re.sub(r"\([^)]*\)", "", loc).strip()
        if not cleaned or cleaned.lower() in ignore:
            continue
        for part in re.split(r"[,/|]+", cleaned):
            tok = part.strip()
            low = tok.lower()
            if not tok or low in ignore or len(tok) < 2:
                continue
            up = tok.upper()
            if up in _US_STATE_MAP:
                state_abbrs.append(up)
                terms.append(_US_STATE_MAP[up])
            else:
                terms.append(low)
                for abbr, full in _US_STATE_MAP.items():
                    if full == low:
                        state_abbrs.append(abbr)
    return cand_loc, list(dict.fromkeys(terms)), list(dict.fromkeys(state_abbrs))


def _matches_configured_local(text_lower: str) -> bool:
    _, terms, abbrs = _load_profile_location_config()
    for t in terms:
        if re.search(r"\b" + re.escape(t) + r"\b", text_lower):
            return True
    for ab in abbrs:
        if re.search(r"(?:,\s*|\b)" + re.escape(ab.lower()) + r"\b", text_lower):
            return True
    return False


def _local_linkedin_location() -> str:
    """Return '<State>, United States' for the configured home location when available."""
    _, _, abbrs = _load_profile_location_config()
    for ab in abbrs:
        full = _US_STATE_MAP.get(ab.upper())
        if full:
            return f"{full.title()}, United States"
    return "United States"


_US_MAJOR_CITIES = (
    "Atlanta", "Austin", "Boston", "Charlotte", "Chicago", "Columbus", "Dallas",
    "Denver", "Detroit", "Houston", "Indianapolis", "Las Vegas", "Los Angeles",
    "Miami", "Minneapolis", "Nashville", "New York", "New York City", "NYC",
    "Orlando", "Philadelphia", "Phoenix", "Pittsburgh", "Portland", "Raleigh",
    "San Antonio", "San Diego", "San Francisco", "San Jose", "Seattle",
    "St. Louis", "Tampa", "Washington",
)
_US_STATE_ABBR_RE = re.compile(r",\s*(?:" + "|".join(_US_STATE_MAP.keys()) + r")\b")
_US_FULL_STATE_OR_CITY_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(v) for v in _US_STATE_MAP.values()) + "|"
    + "|".join(re.escape(c) for c in _US_MAJOR_CITIES) + r")\b",
    re.IGNORECASE,
)


def _has_specific_us_city_state(loc_text: str) -> bool:
    txt = loc_text or ""
    return bool(_US_STATE_ABBR_RE.search(txt) or _US_FULL_STATE_OR_CITY_RE.search(txt))


REMOTE_PATTERN = re.compile(
    r"\b(remote|work from home|wfh|telecommute|fully distributed|distributed team|distributed workforce|anywhere in the u\.?s\.?)\b",
    re.IGNORECASE,
)

_INDUSTRIAL_TITLE_RE = re.compile(
    r"\b(?:plc|scada|controls engineer|manufacturing engineer|process engineer|"
    r"chemical engineer|mechanical engineer|electrical engineer|industrial engineer|"
    r"packaging engineer|bioprocess|facilities engineer|plant engineer|"
    r"quality control technician|lab technician|laboratory technician)\b",
    re.IGNORECASE,
)
_INDUSTRIAL_JD_SIGNALS_RE = re.compile(
    r"\b(?:plc|programmable logic controller|scada|distributed control system|cgmp|"
    r"good manufacturing practice|isa-88|isa-95|gamp|factory acceptance test|"
    r"site acceptance test|installation qualification|operational qualification|"
    r"performance qualification|instrumentation and control|industrial controls|"
    r"manufacturing facility|cleanroom|bioreactor|monoclonal antibody|"
    r"lift and carry|personal protective equipment|building automation systems|"
    r"chemical engineering)\b",
    re.IGNORECASE,
)
_SOFTWARE_QA_CLOUD_SIGNALS_RE = re.compile(
    r"\b(?:playwright|selenium|cypress|kubernetes|terraform|datadog|prometheus|"
    r"grafana|ci/cd|pytest|github actions|oneroster|salesforce|rest api|"
    r"microservices|golang|typescript|javascript)\b",
    re.IGNORECASE,
)


def _is_non_software_industrial_role(title: str, description: str = "") -> bool:
    """Reject manufacturing, PLC/SCADA, bioprocess, and physical controls automation roles."""
    if _INDUSTRIAL_TITLE_RE.search(title or ""):
        return True
    desc = description or ""
    if not desc:
        return False
    ind_hits = {m.group(0).lower() for m in _INDUSTRIAL_JD_SIGNALS_RE.finditer(desc)}
    if len(ind_hits) >= 2 and not _SOFTWARE_QA_CLOUD_SIGNALS_RE.search(desc):
        return True
    return False


def _is_remote_or_utah(
    location: str,
    title: str,
    description: str = "",
    is_remote_flag: bool = False,
    workplace_type: str = "",
) -> tuple[bool, str]:
    """
    Strictly enforce that a job is EITHER:
      1. Located in the candidate's configured local city/state in `master/profile.json`, OR
      2. Genuinely Remote in the United States.
    Rejects non-US roles and rejects on-site/hybrid roles outside the configured local area.
    Returns (is_eligible, normalized_location_label).
    """
    loc_clean = (location or "").strip()
    loc_title = f"{loc_clean} {title}".lower()

    # 1. Always allow configured local city/state roles
    if _matches_configured_local(loc_title):
        return True, loc_clean

    # 1b. Explicitly reject ATS-flagged non-remote workplace types (OnSite / Hybrid / In-Office)
    wp_low = str(workplace_type or "").strip().lower()
    if wp_low in ("onsite", "on-site", "in-office", "in office", "hybrid") and not is_remote_flag:
        return False, loc_clean

    # 2. Reject international / non-US locations unless US is also explicitly in location
    if any(f_loc in loc_title for f_loc in NON_US_LOCATIONS):
        if not re.search(r"\b(united states|usa|u\.s\.|remote,\s*us|remote\s*-\s*us|us\s*remote)\b", loc_title):
            return False, loc_clean

    # 2b. Reject US regional sales/field roles restricted to East Coast / Southeast / Mid-Atlantic
    if US_REGION_EXCLUSIONS.search(loc_title):
        return False, loc_clean

    # 3. Check if location or title explicitly states Remote (and not Hybrid/On-site in another state)
    has_remote_in_loc_or_title = bool(REMOTE_PATTERN.search(loc_title))
    if has_remote_in_loc_or_title:
        # Ensure it's either plain "Remote" or includes US / Americas / Global
        if not US_OR_GLOBAL_REMOTE_PATTERN.search(loc_clean) and loc_clean.lower() not in ("remote", ""):
            if not US_OR_GLOBAL_REMOTE_PATTERN.search(loc_title):
                return False, loc_clean
        label = loc_clean if "remote" in loc_clean.lower() else f"Remote ({loc_clean or 'US'})"
        return True, label

    # 4. Reject if location or title says On-site / Hybrid / In-Office (since it's not local and not Remote)
    if re.search(r"\b(on-?site|in-?office|hybrid)\b", loc_title):
        return False, loc_clean

    # 5. If location is a specific non-local US city/state (e.g. "Austin, TX", "US - California", "Atlanta")
    # and does NOT say Remote in location or title, reject it.
    if _has_specific_us_city_state(loc_clean) and not _matches_configured_local(loc_clean.lower()):
        return False, loc_clean

    # 6. Location is generic ("United States", "USA", "") — require either is_remote_flag
    # or explicit remote confirmation in the JD (and not strictly on-site)
    if is_remote_flag:
        return True, f"Remote ({loc_clean or 'US'})"

    desc_low = (description or "").lower()
    if REMOTE_PATTERN.search(desc_low):
        # Make sure the JD does not specify an on-site/manufacturing requirement
        if not re.search(
            r"\b(not a remote|not remote|no remote|100% on-?site|must work on-?site|on-?site only|"
            r"position is site[- ]based|role is site[- ]based|is an on-?site (?:role|position)|"
            r"this (?:role|position) is (?:on-?site|in-?office|hybrid)|all on-?site|"
            r"expected to be on-?site|work on-?site at|physical position requirements|manufacturing facility)\b",
            desc_low,
        ):
            return True, f"Remote ({loc_clean or 'United States'})"

    return False, loc_clean


def _strip_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    text = html.unescape(raw_html)
    text = re.sub(r"<(br|p|div|li|h[1-6])[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _matches_role_relevance(title: str, description: str, custom_query: str = "", company: str = "") -> bool:
    t_low = title.lower()
    c_low = company.lower()
    if custom_query:
        q_terms = [w.strip().lower() for w in custom_query.split() if len(w.strip()) >= 2]
        combined = f"{t_low}\n{c_low}\n{description.lower()}"
        return all(qt in combined for qt in q_terms)

    if any(ex in t_low for ex in EXCLUDE_TITLE_TERMS):
        return False

    if _is_non_software_industrial_role(title, description):
        return False

    return any(term in t_low for term in RELEVANCE_TERMS)


def _fetch_json(url: str, timeout: int = 12) -> Optional[dict]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) JobSearchCommandCenter/1.0",
        "Accept": "application/json",
    }
    if "bamboohr.com" in (url or "").lower():
        headers["X-Requested-With"] = "XMLHttpRequest"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None


def _fetch_greenhouse_board(board: dict, custom_query: str = "") -> List[dict]:
    token = board["token"]
    company = board["company"]
    url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
    data = _fetch_json(url, timeout=10)
    if not data or not isinstance(data.get("jobs"), list):
        return []

    results = []
    for j in data["jobs"]:
        title = (j.get("title") or "").strip()
        loc = ((j.get("location") or {}).get("name") or "Remote").strip()
        raw_content = j.get("content") or ""
        desc = _strip_html(raw_content)

        ok_loc, norm_loc = _is_remote_or_utah(loc, title, desc, is_remote_flag=False)
        if not ok_loc:
            continue
        if not _matches_role_relevance(title, desc, custom_query, company):
            continue

        job_url = j.get("absolute_url") or f"https://boards.greenhouse.io/{token}"
        posted = (j.get("updated_at") or "")[:10]
        results.append(
            {
                "id": f"gh-{token}-{j.get('id')}",
                "source": f"Greenhouse ({company})",
                "company": company,
                "role": title,
                "location": norm_loc,
                "job_url": job_url,
                "url": job_url,
                "posted_at": posted,
                "updated_at": posted,
                "salary_range": "",
                "jd_text": desc[:6000],
                "jd_snippet": desc[:650],
            }
        )
    return results


def _fetch_linkedin_job_detail(job_id: str) -> str:
    url = f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        m = re.search(r'<div class="show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>', raw, flags=re.S)
        if m:
            return _strip_html(m.group(1))
    except Exception:
        pass
    return ""


def _normalize_track_id(track_id: str) -> str:
    t = (track_id or "").strip().lower()
    if not t or t == "all":
        return ""
    mapping = {
        "sre-cloudops": "sre-cloudops-resume",
        "sre-cloudops-resume": "sre-cloudops-resume",
        "qa-release-leadership": "qa-release-leadership-resume",
        "qa-release-leadership-resume": "qa-release-leadership-resume",
        "edtech-integration": "edtech-integration-resume",
        "edtech-integration-resume": "edtech-integration-resume",
        "director-of-technology": "director-of-tech-resume",
        "director-of-tech": "director-of-tech-resume",
        "director-of-tech-resume": "director-of-tech-resume",
    }
    return mapping.get(t, t)


def _fetch_linkedin_guest_jobs(
    custom_query: str = "",
    track_filter: str = "",
    extra_queries: Optional[List[tuple]] = None,
) -> List[dict]:
    """
    Search LinkedIn's live public guest job search API (`jobs-guest/jobs/api/seeMoreJobPostings/search`)
    and enrich matching cards with full job descriptions from `jobs-guest/jobs/api/jobPosting/<id>`.
    """
    norm_track = _normalize_track_id(track_filter)
    local_loc = _local_linkedin_location()
    if custom_query:
        queries = [
            (custom_query, "United States", "2"),
            (f"{custom_query} Remote", "United States", "2"),
        ]
        if local_loc != "United States":
            queries.append((custom_query, local_loc, ""))
    elif norm_track == "sre-cloudops-resume":
        queries = [
            ("CloudOps OR Grafana OR Observability OR OpenTelemetry", "United States", "2"),
            ("Site Reliability Engineer OR SRE OR Platform Operations", "United States", "2"),
        ]
        if local_loc != "United States":
            queries.append(("CloudOps OR SRE OR DevOps", local_loc, ""))
    elif norm_track == "qa-release-leadership-resume":
        queries = [
            ("QA Lead OR Quality Assurance Manager OR Release Engineer", "United States", "2"),
            ("Quality Engineering Manager OR Playwright OR QA Automation Lead", "United States", "2"),
            ("Test Automation Lead OR Staff QA Engineer OR Release Manager", "United States", "2"),
        ]
        if local_loc != "United States":
            queries.append(("Quality Assurance OR QA Lead OR Release", local_loc, ""))
    elif norm_track == "edtech-integration-resume":
        queries = [
            ("OneRoster OR PowerSchool OR EdTech Integration OR SIS", "United States", "2"),
            ("Forward Deployed Engineer OR Partner Solutions Engineer OR Implementation Lead", "United States", "2"),
            ("EdTech Implementation Engineer OR Solutions Engineer OR Canvas", "United States", "2"),
        ]
        if local_loc != "United States":
            queries.append(("EdTech OR Implementation OR Integration", local_loc, ""))
    elif norm_track == "director-of-tech-resume":
        queries = [
            ("Director of Technology OR Head of IT OR IT Operations Manager", "United States", "2"),
            ("Enterprise IT Manager OR Director Information Systems", "United States", "2"),
        ]
        if local_loc != "United States":
            queries.append(("Director of Technology OR IT Director OR Head of IT", local_loc, ""))
    else:
        queries = [
            ("Forward Deployed Engineer OR Resident Solutions Architect OR Integration Engineer OR Partner Solutions", "United States", "2"),
            ("Implementation Lead OR Technical Implementation OR Onboarding Lead", "United States", "2"),
            ("QA Lead OR Quality Engineering Manager OR Test Automation Lead OR Playwright", "United States", "2"),
            ("CloudOps OR Site Reliability Engineer OR Observability OR Grafana OR OpenTelemetry", "United States", "2"),
            ("OneRoster OR PowerSchool OR EdTech Integration OR SIS Implementation", "United States", "2"),
        ]
        if local_loc != "United States":
            queries.append(("CloudOps OR SRE OR QA Lead OR Solutions Engineer OR Implementation", local_loc, ""))

    if extra_queries:
        for item in extra_queries:
            if isinstance(item, (list, tuple)) and len(item) >= 3:
                queries.append((str(item[0]), str(item[1]), str(item[2])))

    deduped_queries: List[tuple] = []
    seen_q_keys = set()
    for q_text, loc_text, f_wt in queries:
        qk = (q_text.strip().lower(), loc_text.strip().lower(), f_wt.strip())
        if not qk[0] or qk in seen_q_keys:
            continue
        seen_q_keys.add(qk)
        deduped_queries.append((q_text.strip(), loc_text.strip() or "United States", f_wt.strip()))
    queries = deduped_queries[:9]

    parsed_cards: List[dict] = []
    seen_li_ids = set()
    per_query_cap = 8
    max_total_cards = 36

    for q_idx, (q_text, loc_text, f_wt) in enumerate(queries):
        if len(parsed_cards) >= max_total_cards:
            break
        if q_idx > 0:
            time.sleep(0.65)
        params = {
            "keywords": q_text,
            "location": loc_text,
            "start": "0",
        }
        if f_wt:
            params["f_WT"] = f_wt
        url = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml",
            },
        )
        raw_html = ""
        for attempt in range(2):
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    raw_html = resp.read().decode("utf-8", errors="replace")
                break
            except urllib.error.HTTPError as he:
                if he.code == 429 and attempt == 0:
                    time.sleep(2.0)
                    continue
                raw_html = ""
                break
            except Exception:
                raw_html = ""
                break
        if not raw_html:
            continue

        added_this_query = 0
        for card_html in re.findall(r"<li[^>]*>(.*?)</li>", raw_html, flags=re.S):
            id_m = re.search(r"urn:li:jobPosting:(\d+)", card_html)
            if not id_m:
                continue
            li_id = id_m.group(1)
            if li_id in seen_li_ids:
                continue

            title_m = re.search(r'<h3 class="base-search-card__title[^"]*"[^>]*>(.*?)</h3>', card_html, flags=re.S)
            comp_m = re.search(r'<h4 class="base-search-card__subtitle[^"]*"[^>]*>(.*?)</h4>', card_html, flags=re.S)
            loc_m = re.search(r'<span class="job-search-card__location[^"]*"[^>]*>(.*?)</span>', card_html, flags=re.S)
            url_m = re.search(r'href="(https://www\.linkedin\.com/jobs/view/[^"?]+)', card_html)
            date_m = re.search(r'datetime="(\d{4}-\d{2}-\d{2})"', card_html)

            title = _strip_html(title_m.group(1)) if title_m else ""
            company = _strip_html(comp_m.group(1)) if comp_m else ""
            loc = _strip_html(loc_m.group(1)) if loc_m else "United States"
            job_url = url_m.group(1) if url_m else f"https://www.linkedin.com/jobs/view/{li_id}"
            posted = date_m.group(1) if date_m else ""

            if not title or not company:
                continue
            if not custom_query and any(ex in title.lower() for ex in EXCLUDE_TITLE_TERMS):
                continue

            # Pre-filter out non-local on-site cards unless Remote or matching configured local area
            if _has_specific_us_city_state(loc) and not _matches_configured_local(f"{loc} {title}".lower()) and not REMOTE_PATTERN.search(f"{loc} {title}"):
                continue

            seen_li_ids.add(li_id)
            parsed_cards.append(
                {
                    "li_id": li_id,
                    "id": f"li-{li_id}",
                    "source": "LinkedIn Jobs (Live)",
                    "company": company,
                    "role": title,
                    "location": loc,
                    "job_url": job_url,
                    "url": job_url,
                    "posted_at": posted,
                    "updated_at": posted,
                    "salary_range": "",
                    "f_wt": f_wt,
                }
            )
            added_this_query += 1
            if added_this_query >= per_query_cap or len(parsed_cards) >= max_total_cards:
                break

    if not parsed_cards:
        return []

    # Fetch full job descriptions in parallel with conservative concurrency for up to 24 LinkedIn listings
    cards_to_enrich = parsed_cards[:24]
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        future_map = {
            pool.submit(_fetch_linkedin_job_detail, c["li_id"]): c for c in cards_to_enrich
        }
        for fut in concurrent.futures.as_completed(future_map):
            card = future_map[fut]
            try:
                desc = fut.result() or ""
            except Exception:
                desc = ""
            if not desc:
                desc = f"{card['role']} at {card['company']} ({card['location']})"
            card["jd_text"] = desc[:6000]
            card["jd_snippet"] = desc[:650]

    results = []
    for c in cards_to_enrich:
        ok_loc, norm_loc = _is_remote_or_utah(
            c["location"],
            c["role"],
            c.get("jd_text", ""),
            is_remote_flag=False,
        )
        if not ok_loc:
            continue
        c["location"] = norm_loc
        if _matches_role_relevance(c["role"], c.get("jd_text", ""), custom_query, c["company"]):
            results.append(c)
    return results


def _fetch_ashby_board(board: dict, custom_query: str = "") -> List[dict]:
    token = board["token"]
    company = board["company"]
    url = f"https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true"
    data = _fetch_json(url, timeout=10)
    if not data or not isinstance(data.get("jobs"), list):
        return []

    results = []
    for j in data["jobs"]:
        title = (j.get("title") or "").strip()
        wp = str(j.get("workplaceType") or "").strip()
        is_rem = bool(j.get("isRemote") or wp.lower() == "remote")
        loc = (j.get("location") or ("Remote" if is_rem else "United States")).strip()
        desc = (j.get("descriptionPlain") or _strip_html(j.get("descriptionHtml") or "")).strip()

        ok_loc, norm_loc = _is_remote_or_utah(loc, title, desc, is_remote_flag=is_rem, workplace_type=wp)
        if not ok_loc:
            continue
        if not _matches_role_relevance(title, desc, custom_query, company):
            continue

        job_url = (j.get("jobUrl") or j.get("applyUrl") or f"https://jobs.ashbyhq.com/{token}").strip()
        posted = (j.get("publishedAt") or "")[:10]
        comp_summary = ((j.get("compensation") or {}).get("compensationTierSummary") or "").strip()

        results.append(
            {
                "id": f"ashby-{token}-{j.get('id')}",
                "source": f"Ashby ({company})",
                "company": company,
                "role": title,
                "location": norm_loc,
                "job_url": job_url,
                "url": job_url,
                "posted_at": posted,
                "updated_at": posted,
                "salary_range": comp_summary,
                "jd_text": desc[:6000],
                "jd_snippet": desc[:650],
            }
        )
    return results


def _fetch_remotive_jobs(custom_query: str = "") -> List[dict]:
    url = "https://remotive.com/api/remote-jobs?limit=80"
    if custom_query:
        url += "&search=" + urllib.parse.quote(custom_query)
    data = _fetch_json(url, timeout=12)
    if not data or not isinstance(data.get("jobs"), list):
        return []

    results = []
    for j in data["jobs"]:
        title = (j.get("title") or "").strip()
        company = (j.get("company_name") or "").strip()
        loc = (j.get("candidate_required_location") or "Remote").strip()
        loc_low = loc.lower()
        if not any(k in loc_low for k in ("usa", "united states", "worldwide", "anywhere", "north america", "us only")):
            continue

        desc = _strip_html(j.get("description") or "")
        if not _matches_role_relevance(title, desc, custom_query, company):
            continue

        job_url = j.get("url") or ""
        posted = (j.get("publication_date") or "")[:10]
        results.append(
            {
                "id": f"remotive-{j.get('id')}",
                "source": "Remotive",
                "company": company,
                "role": title,
                "location": f"Remote ({loc})",
                "job_url": job_url,
                "url": job_url,
                "posted_at": posted,
                "updated_at": posted,
                "salary_range": (j.get("salary") or "").strip(),
                "jd_text": desc[:6000],
                "jd_snippet": desc[:650],
            }
        )
    return results


def _clean_company_name(company: str) -> str:
    """Clean job board suffixes like 'External Website' from scraped company names."""
    cleaned = html.unescape((company or "").strip())
    cleaned = re.sub(r"\s*External\s+Website\s*$", "", cleaned, flags=re.IGNORECASE).strip()
    return re.sub(r"\s{2,}", " ", cleaned)


def _stable_id_hash(value: str) -> int:
    return zlib.crc32((value or "").encode("utf-8")) & 0xFFFFF


_REMOTEOK_CANARY_RE = re.compile(
    r"\n*Please mention the word\s+\*\*?[A-Z0-9_-]+\*\*?\s+and tag\b.*?see they'?re human\.?",
    re.I | re.S,
)


def _fetch_remoteok_jobs(custom_query: str = "") -> List[dict]:
    """Fetch open-market remote tech roles from RemoteOK's public JSON API."""
    data = _fetch_json("https://remoteok.com/api", timeout=12)
    if not isinstance(data, list):
        return []
    results = []
    for j in data:
        if not isinstance(j, dict) or not j.get("position"):
            continue
        title = (j.get("position") or "").strip()
        company = _clean_company_name(j.get("company") or "")
        loc = (j.get("location") or "Remote").strip() or "Remote"
        if not _is_remote_or_utah(loc, title):
            continue
        desc = _REMOTEOK_CANARY_RE.sub("", _strip_html(j.get("description") or "")).strip()
        if not _matches_role_relevance(title, desc, custom_query, company):
            continue
        job_url = (j.get("url") or j.get("apply_url") or "").strip()
        if job_url and not job_url.startswith("http"):
            job_url = "https://remoteok.com" + job_url
        s_min, s_max = j.get("salary_min"), j.get("salary_max")
        sal_str = f"${int(s_min):,} - ${int(s_max):,}" if s_min and s_max else ""
        posted = (j.get("date") or "")[:10]
        results.append(
            {
                "id": f"remoteok-{j.get('id') or _stable_id_hash(job_url)}",
                "source": "RemoteOK",
                "company": company,
                "role": title,
                "location": f"Remote ({loc})" if "remote" not in loc.lower() else loc,
                "job_url": job_url,
                "url": job_url,
                "posted_at": posted,
                "updated_at": posted,
                "salary_range": sal_str,
                "jd_text": desc[:6000],
                "jd_snippet": desc[:650],
            }
        )
    return results


def _fetch_jobicy_jobs(custom_query: str = "") -> List[dict]:
    url = "https://jobicy.com/api/v2/remote-jobs?count=50&geo=usa"
    if custom_query:
        url += "&tag=" + urllib.parse.quote(custom_query)
    data = _fetch_json(url, timeout=12)
    if not data or not isinstance(data.get("jobs"), list):
        return []

    results = []
    for j in data["jobs"]:
        title = html.unescape((j.get("jobTitle") or "").strip())
        company = html.unescape((j.get("companyName") or "").strip())
        loc = (j.get("jobGeo") or "Remote (USA)").strip()
        desc = _strip_html(j.get("jobDescription") or j.get("jobExcerpt") or "")
        if not _matches_role_relevance(title, desc, custom_query, company):
            continue

        sal_min = j.get("annualSalaryMin")
        sal_max = j.get("annualSalaryMax")
        sal_str = f"${sal_min} - ${sal_max}" if sal_min and sal_max else ""
        job_url = j.get("url") or ""
        posted = (j.get("pubDate") or "")[:10]

        results.append(
            {
                "id": f"jobicy-{j.get('id')}",
                "source": "Jobicy USA Remote",
                "company": company,
                "role": title,
                "location": loc,
                "job_url": job_url,
                "url": job_url,
                "posted_at": posted,
                "updated_at": posted,
                "salary_range": sal_str,
                "jd_text": desc[:6000],
                "jd_snippet": desc[:650],
            }
        )
    return results


def _fetch_himalayas_jobs(custom_query: str = "") -> List[dict]:
    """Fetch US/Worldwide remote roles from Himalayas' keyless public search API."""
    search_queries = (
        [custom_query.strip()]
        if (custom_query or "").strip()
        else [
            "solutions engineer implementation",
            "quality assurance automation",
            "site reliability cloudops",
        ]
    )
    results: List[dict] = []
    seen_keys = set()

    for q in search_queries:
        url = (
            "https://himalayas.app/jobs/api/search?q="
            + urllib.parse.quote(q)
            + "&country=US&worldwide=true&limit=20"
        )
        data = _fetch_json(url, timeout=10)
        if not data or not isinstance(data.get("jobs"), list):
            continue
        for j in data["jobs"]:
            if not isinstance(j, dict):
                continue
            title = html.unescape((j.get("title") or "").strip())
            company = _clean_company_name(j.get("companyName") or "")
            if not title or not company:
                continue

            raw_url = (j.get("applicationLink") or j.get("guid") or "").strip()
            dedupe_tok = raw_url or f"{company.lower()}::{title.lower()}"
            if dedupe_tok in seen_keys:
                continue

            loc_restrictions = [str(x).strip() for x in (j.get("locationRestrictions") or []) if x]
            loc_joined = " ".join(loc_restrictions).lower()
            if loc_restrictions:
                has_us = bool(
                    re.search(r"\b(?:united states|usa|north america|us)\b|u\.s\.", loc_joined)
                )
                if not has_us:
                    continue
                loc_label = "Remote (US)" if len(loc_restrictions) <= 3 else "Remote (US / Worldwide)"
            else:
                loc_label = "Remote (Worldwide)"

            desc = _strip_html(j.get("description") or j.get("excerpt") or "")
            ok_loc, norm_loc = _is_remote_or_utah(loc_label, title, desc, is_remote_flag=True)
            if not ok_loc:
                continue
            if not _matches_role_relevance(title, desc, custom_query, company):
                continue

            sal_str = ""
            currency = str(j.get("currency") or "").strip().upper()
            s_min, s_max = j.get("minSalary"), j.get("maxSalary")
            if currency == "USD" and s_max:
                try:
                    vmax = int(float(s_max))
                    vmin = int(float(s_min)) if s_min else vmax
                    if 30000 <= vmin <= vmax <= 999000:
                        sal_str = f"${vmin:,} - ${vmax:,}"
                except Exception:
                    sal_str = ""

            posted = ""
            pub_raw = j.get("pubDate")
            if isinstance(pub_raw, (int, float)) and pub_raw > 0:
                try:
                    posted = datetime.datetime.fromtimestamp(
                        float(pub_raw), tz=datetime.timezone.utc
                    ).strftime("%Y-%m-%d")
                except Exception:
                    posted = ""
            elif isinstance(pub_raw, str):
                posted = pub_raw.strip()[:10]

            seen_keys.add(dedupe_tok)
            results.append(
                {
                    "id": f"himalayas-{_stable_id_hash(dedupe_tok)}",
                    "source": "Himalayas",
                    "company": company,
                    "role": title,
                    "location": norm_loc,
                    "job_url": raw_url,
                    "url": raw_url,
                    "posted_at": posted,
                    "updated_at": posted,
                    "salary_range": sal_str,
                    "jd_text": desc[:6000],
                    "jd_snippet": desc[:650],
                }
            )
    return results


def _fetch_workingnomads_jobs(custom_query: str = "") -> List[dict]:
    """Fetch open-market US/Worldwide remote roles from Working Nomads' public API."""
    data = _fetch_json("https://www.workingnomads.com/api/exposed_jobs/", timeout=10)
    if not isinstance(data, list):
        return []
    results: List[dict] = []
    for j in data[:120]:
        if not isinstance(j, dict):
            continue
        title = html.unescape((j.get("title") or "").strip())
        company = _clean_company_name(j.get("company_name") or "")
        if not title or not company:
            continue
        raw_loc = (j.get("location") or "Remote").strip() or "Remote"
        loc_low = raw_loc.lower()
        is_us_or_global = bool(
            re.search(r"\b(?:usa|united states|anywhere|worldwide|north america)\b|u\.s\.", loc_low)
        )
        if not is_us_or_global and not _matches_configured_local(loc_low):
            continue

        norm_loc_input = re.sub(r"\bthe\s+u\.s\.|u\.s\.", "United States", raw_loc, flags=re.IGNORECASE)
        if "remote" not in loc_low:
            norm_loc_input = f"Remote ({norm_loc_input})"

        desc = _strip_html(j.get("description") or "")
        ok_loc, norm_loc = _is_remote_or_utah(norm_loc_input, title, desc, is_remote_flag=True)
        if not ok_loc:
            continue
        if not _matches_role_relevance(title, desc, custom_query, company):
            continue

        job_url = (j.get("url") or "").strip()
        posted = (j.get("pub_date") or "")[:10]
        results.append(
            {
                "id": f"wn-{_stable_id_hash(job_url or f'{company}:{title}')}",
                "source": "Working Nomads",
                "company": company,
                "role": title,
                "location": norm_loc,
                "job_url": job_url,
                "url": job_url,
                "posted_at": posted,
                "updated_at": posted,
                "salary_range": "",
                "jd_text": desc[:6000],
                "jd_snippet": desc[:650],
            }
        )
    return results


# ---------------------------------------------------------------------------
# Unified Multi-Board Gmail Job-Alert Harvester + Direct-ATS Auto-Resolver
# ---------------------------------------------------------------------------

_LINKEDIN_ALERT_BOILERPLATE = frozenset({
    "apply with resume & profile",
    "apply now",
    "expand your search",
    "recommendations based on your activity.",
    "recommendations based on your activity",
    "your other saved jobs",
    "fast growing",
    "this company is actively hiring",
    "actively recruiting",
    "connections work here",
    "easy apply",
    "be an early applicant",
    "promoted",
    "new",
    "your profile matches this job",
    "top choice",
    "top applicant",
})

_GMAIL_ALERT_NON_LINKEDIN_QUERY = (
    "(from:jobalert.indeed.com OR from:alert@indeed.com "
    "OR from:alerts@ziprecruiter.com OR from:alert@ziprecruiter.com OR from:phil@ziprecruiter.com "
    "OR from:theladders.com) newer_than:{days}d"
)

_GMAIL_ALERT_LINKEDIN_QUERY = (
    "(from:jobalerts-noreply@linkedin.com OR from:jobs-listings@linkedin.com "
    "OR from:jobs-noreply@linkedin.com) newer_than:{days}d"
)

_GMAIL_ALERT_SEARCH_QUERY = (
    "(from:jobalerts-noreply@linkedin.com OR from:jobs-listings@linkedin.com OR from:jobs-noreply@linkedin.com "
    "OR from:jobalert.indeed.com OR from:alert@indeed.com "
    "OR from:alerts@ziprecruiter.com OR from:alert@ziprecruiter.com OR from:phil@ziprecruiter.com "
    "OR from:theladders.com) newer_than:{days}d"
)


def _get_gmail_job_alerts_label() -> str:
    """Return configured Gmail job-alerts label name (defaults to `Job-Alerts`)."""
    profile_path = ROOT_DIR / "master" / "profile.json"
    raw = "Job-Alerts"
    if profile_path.exists():
        try:
            prof = json.loads(profile_path.read_text(encoding="utf-8"))
            notif = prof.get("notifications") or {}
            gd = prof.get("google_drive") or {}
            raw = str(notif.get("gmail_job_alerts_label") or gd.get("job_alerts_label") or "Job-Alerts").strip()
        except Exception:
            raw = "Job-Alerts"
    return re.sub(r"[^A-Za-z0-9_/-]", "", raw) or "Job-Alerts"


def _gmail_search_via_bridge(query: str, max_threads: int = 30) -> List[dict]:
    """Search Gmail safely via GoogleDriveBridge.gs (`GET ?action=gmail_search`)."""
    profile_path = ROOT_DIR / "master" / "profile.json"
    profile = json.loads(profile_path.read_text(encoding="utf-8")) if profile_path.exists() else {}
    webhook = ((profile.get("google_drive") or {}).get("apps_script_webhook_url") or "").strip()
    if not webhook:
        return []
    try:
        data = call_webhook_get(
            {"action": "gmail_search", "query": query, "maxThreads": str(max_threads)},
            webhook_url=webhook,
        )
    except Exception:
        return []
    if not isinstance(data, dict) or data.get("ok") is False:
        return []
    messages = data.get("messages")
    if not isinstance(messages, list):
        return []
    return [m for m in messages if isinstance(m, dict)]


def _normalize_gmail_salary(text: str) -> str:
    if not text:
        return ""
    m_range = re.search(r"\$\s*(\d{2,3})\s*[kK]\s*[-–—]\s*\$\s*(\d{2,3})\s*[kK]", text)
    if m_range:
        lo, hi = int(m_range.group(1)) * 1000, int(m_range.group(2)) * 1000
        if 30000 <= lo <= hi <= 999000:
            return f"${lo:,} - ${hi:,}"
    m_full = re.search(r"\$\s*(\d{2,3},\d{3})\s*[-–—]\s*\$\s*(\d{2,3},\d{3})", text)
    if m_full:
        return f"${m_full.group(1)} - ${m_full.group(2)}"
    m_single_k = re.search(r"\$\s*(\d{2,3})\s*[kK]\+?", text)
    if m_single_k:
        val = int(m_single_k.group(1)) * 1000
        if 30000 <= val <= 999000:
            return f"${val:,}+" if "+" in m_single_k.group(0) else f"${val:,}"
    return _extract_salary_safe(text)


def _parse_linkedin_alert_email(msg: dict) -> List[dict]:
    """Parse individual job cards from LinkedIn Job Alert (`jobalerts-noreply@linkedin.com` / `jobs-noreply@linkedin.com`) emails."""
    body = str(msg.get("body") or msg.get("snippet") or "").replace("\r", "")
    subj = str(msg.get("subject") or "").strip()
    subj_low = subj.lower()
    date_str = str(msg.get("date") or "")[:10]
    if not body:
        return []
    body_head_low = body[:400].lstrip().lower()
    if any(
        tok in subj_low
        for tok in (
            "your application was sent",
            "application was viewed",
            "update on your application",
            "thank you for applying",
        )
    ) or body_head_low.startswith("your application was sent"):
        return []

    matches = list(
        re.finditer(
            r"(?:view\s+job:\s*)?(https?://(?:www\.)?linkedin\.com/(?:comm/)?jobs/view/(\d+)[^\s<>]*)",
            body,
            flags=re.IGNORECASE,
        )
    )
    leads: List[dict] = []
    seen_ids = set()
    prev_end = 0
    for m in matches:
        job_id = m.group(2)
        chunk = body[prev_end:m.start()]
        prev_end = m.end()
        if job_id in seen_ids:
            continue
        seen_ids.add(job_id)

        raw_lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
        clean_lines: List[str] = []
        salary_raw = ""
        for ln in raw_lines:
            low = ln.lower()
            if set(ln) <= {"-", "_", "=", "*"}:
                continue
            if low.startswith("http") or "linkedin.com/" in low:
                continue
            if re.match(r"^hi\s+[a-z0-9 ,.!]+$", low) and len(ln) <= 40:
                continue
            if (
                "is hiring for a " in low
                or "this is based on your alert" in low
                or "jobs matching your alert" in low
                or "apply with resume" in low
                or "view similar jobs" in low
                or low.startswith("applied on ")
            ):
                continue
            if low in _LINKEDIN_ALERT_BOILERPLATE or re.match(r"^\d+\s+(?:school\s+alumni|connections?)", low):
                continue
            if "$" in ln and any(k in low for k in ("k", ",000", "/yr", "year")):
                salary_raw = _normalize_gmail_salary(ln)
                continue
            clean_lines.append(ln)

        if len(clean_lines) >= 3:
            role, company, loc = clean_lines[-3], clean_lines[-2], clean_lines[-1]
        elif len(clean_lines) == 2:
            role, company, loc = clean_lines[0], clean_lines[1], "United States"
        else:
            continue

        company = _clean_company_name(company)
        if not role or not company:
            continue

        is_rem_hint = "remote" in f"{loc} {role}".lower()
        leads.append(
            {
                "board": "linkedin_alert",
                "board_label": "LinkedIn Alert",
                "require_direct_ats": False,
                "linkedin_job_id": job_id,
                "company": company,
                "role": role,
                "location": loc,
                "is_remote_hint": is_rem_hint,
                "salary_range": salary_raw,
                "posted_at": date_str,
                "snippet": f"{role} at {company} ({loc}) — LinkedIn Job Alert ({subj})",
                "url": f"https://www.linkedin.com/jobs/view/{job_id}/",
            }
        )
    return leads


def _parse_indeed_alert_email(msg: dict) -> List[dict]:
    """Parse individual job cards from Indeed job alert emails (skipping confirmation digests)."""
    sender_low = str(msg.get("from") or "").lower()
    subj = str(msg.get("subject") or "").strip()
    subj_low = subj.lower()
    body = str(msg.get("body") or msg.get("snippet") or "").replace("\r", "")
    body_low = body.lower()
    date_str = str(msg.get("date") or "")[:10]

    if not body or not any(tok in sender_low for tok in ("jobalert", "alert@indeed.com", "@indeed.com")):
        return []
    if (
        "is now active" in subj_low
        or "your job alert is active" in body_low
        or "sign in to indeed" in subj_low
        or "passkey" in subj_low
    ):
        return []

    url_re = re.compile(r"https?://(?:www\.|engage\.)?indeed\.com/[^\s\"'<>)]+", flags=re.IGNORECASE)
    leads: List[dict] = []
    seen_pairs = set()
    lines = [ln.strip() for ln in body.splitlines()]
    last_url_idx = -1

    def _clean_indeed_line(raw_line: str) -> str:
        txt = html.unescape(raw_line or "")
        txt = re.sub(r"<[^>]+>", " ", txt)
        return re.sub(r"\s+", " ", txt).strip()

    skip_phrases = (
        "unsubscribe",
        "manage alert",
        "manage your alert",
        "manage email",
        "manage preferences",
        "manage subscriptions",
        "manage notifications",
        "edit alert",
        "browse new jobs",
        "see matching results on indeed",
        "indeed job alert",
        "privacy",
        "terms",
        "received this email",
    )

    for idx, ln in enumerate(lines):
        m_url = url_re.search(ln)
        if not m_url:
            continue
        raw_u = m_url.group(0).rstrip(".,;)")
        ctx_start = max(last_url_idx + 1, idx - 8)
        last_url_idx = idx
        ctx_before = [
            _clean_indeed_line(x)
            for x in lines[ctx_start:idx]
            if x and not url_re.search(x) and not set(x) <= {"-", "_"}
        ]
        ctx_before = [x for x in ctx_before if x]
        if not ctx_before:
            # Check inline format `Title - Company - Location <url>`
            inline_text = _clean_indeed_line(re.sub(url_re, "", ln)).strip(" <>|-")
            if inline_text:
                ctx_before = [inline_text]
            else:
                continue

        joined_ctx = " ".join(ctx_before).lower()
        if any(skip in joined_ctx for skip in skip_phrases):
            continue

        inline_title = _clean_indeed_line(re.sub(url_re, "", ln)).strip(" <>")
        if inline_title and inline_title not in ctx_before:
            ctx_before.append(inline_title)

        salary = ""
        cleaned_ctx: List[str] = []
        for item in ctx_before:
            item_low = item.lower()
            if re.match(r"^(?:\d+\+?\s+(?:day|hour|minute|week|month)s?\s+ago|just posted|today|posted today)$", item_low):
                continue
            if re.match(r"^(?:\d+\s+new\s+.+\s+jobs\b|jobs\s+\d+[-–]\d+\s+of\s+\d+\b)", item_low):
                continue
            if "$" in item and any(k in item_low for k in ("a year", "/yr", "k", ",000")):
                if not salary:
                    salary = _normalize_gmail_salary(item)
                continue
            cleaned_ctx.append(item)

        if not cleaned_ctx:
            continue
        role = cleaned_ctx[0]
        company = ""
        loc = "Remote"
        if len(cleaned_ctx) >= 2:
            line2 = cleaned_ctx[1]
            if " - " in line2:
                parts = [p.strip() for p in line2.split(" - ") if p.strip()]
                company = parts[0]
                if len(parts) > 1:
                    loc = parts[-1]
            else:
                company = line2
                if len(cleaned_ctx) >= 3:
                    loc = cleaned_ctx[2]
        elif " - " in role:
            parts = [p.strip() for p in role.split(" - ") if p.strip()]
            if len(parts) >= 2:
                role, company = parts[0], parts[1]
                if len(parts) >= 3:
                    loc = parts[2]

        company = _clean_company_name(company)
        if not role or not company:
            continue
        key = (company.lower(), role.lower())
        if key in seen_pairs:
            continue
        seen_pairs.add(key)

        jk_m = re.search(r"[?&](?:jk|vjk)=([A-Za-z0-9_-]{6,})", raw_u)
        if jk_m:
            clean_url = f"https://www.indeed.com/viewjob?jk={jk_m.group(1)}"
        else:
            q_enc = urllib.parse.urlencode({"q": f"{role} {company}", "l": "Remote"})
            clean_url = f"https://www.indeed.com/jobs?{q_enc}"

        leads.append(
            {
                "board": "indeed_alert",
                "board_label": "Indeed Alert",
                "require_direct_ats": False,
                "company": company,
                "role": role,
                "location": loc,
                "is_remote_hint": "remote" in f"{loc} {role} {subj}".lower(),
                "salary_range": salary,
                "posted_at": date_str,
                "snippet": " · ".join(cleaned_ctx[:4])[:600],
                "url": clean_url,
            }
        )
    return leads


def _parse_ziprecruiter_alert_email(msg: dict) -> List[dict]:
    """Parse individual job cards from ZipRecruiter daily alert emails."""
    sender_low = str(msg.get("from") or "").lower()
    subj = str(msg.get("subject") or "").strip()
    body = str(msg.get("body") or msg.get("snippet") or "").replace("\r", "")
    if not body or "support@ziprecruiter.com" in sender_low or "privacy policy" in subj.lower():
        return []
    date_str = str(msg.get("date") or "")[:10]

    lines = [ln.strip() for ln in body.splitlines()]
    leads: List[dict] = []
    seen_pairs = set()
    link_re = re.compile(r"^(.+?)\s+<(https?://(?:www\.)?ziprecruiter\.com/[^\s<>]+)>\s*$")
    skip_titles = {
        "1-click apply",
        "apply",
        "view details",
        "view job",
        "learn more",
        "see job",
        "view all jobs",
        "unsubscribe",
        "manage notifications",
    }

    for i, ln in enumerate(lines):
        m = link_re.match(ln)
        if not m:
            continue
        title = m.group(1).strip()
        if not title or title.lower() in skip_titles:
            continue

        company = ""
        loc = "Remote (United States)" if ("remote" in title.lower() or "remote" in subj.lower()) else "United States"
        salary = ""
        for j in range(i + 1, min(len(lines), i + 15)):
            nxt = lines[j]
            if not nxt:
                continue
            nxt_low = nxt.lower()
            if link_re.match(nxt) or nxt_low.startswith(("1-click apply", "view details")):
                break
            if "•" in nxt or "·" in nxt:
                parts = [p.strip() for p in re.split(r"[•·]", nxt) if p.strip()]
                if parts:
                    company = _clean_company_name(parts[0])
                    if len(parts) > 1:
                        geo_parts = parts[1:]
                        if any("remote" in p.lower() for p in geo_parts):
                            non_rem = [p for p in geo_parts if "remote" not in p.lower()]
                            loc = f"Remote ({', '.join(non_rem)})" if non_rem else "Remote (United States)"
                        else:
                            loc = ", ".join(geo_parts)
                continue
            if "$" in nxt:
                if not salary:
                    salary = _normalize_gmail_salary(nxt)
                continue
            if (
                not company
                and len(nxt) <= 90
                and not any(tok in nxt_low for tok in ("$", "/hr", "/yr", "per hour", "a year", "http://", "https://"))
                and not nxt_low.startswith(("hi ", "here are ", "while you're", "unsubscribe", "manage ", "view ", "1-click"))
                and nxt_low not in ("remote", "hybrid", "on-site", "onsite", "full-time", "part-time", "contract", "new", "featured")
            ):
                company = _clean_company_name(nxt)

        if not company:
            continue
        key = (company.lower(), title.lower())
        if key in seen_pairs:
            continue
        seen_pairs.add(key)

        q_enc = urllib.parse.urlencode({"search": f"{title} {company}", "location": "Remote"})
        safe_url = f"https://www.ziprecruiter.com/jobs-search?{q_enc}"
        leads.append(
            {
                "board": "ziprecruiter_alert",
                "board_label": "ZipRecruiter Alert",
                "require_direct_ats": False,
                "company": company,
                "role": title,
                "location": loc,
                "is_remote_hint": "remote" in loc.lower() or "remote" in title.lower(),
                "salary_range": salary,
                "posted_at": date_str,
                "snippet": f"{title} at {company} ({loc}) — ZipRecruiter Job Alert",
                "url": safe_url,
            }
        )
    return leads


def _parse_ladders_alert_email(msg: dict) -> List[dict]:
    """Parse job cards from Ladders alert emails (enforcing Direct-ATS resolution only)."""
    sender_low = str(msg.get("from") or "").lower()
    subj = str(msg.get("subject") or "").strip()
    subj_low = subj.lower()
    body = str(msg.get("body") or msg.get("snippet") or "").replace("\r", "")
    body_low = body.lower()
    if (
        not body
        or "account@inform.theladders.com" in sender_low
        or "password" in subj_low
        or "reset ladders password" in body_low
    ):
        return []
    date_str = str(msg.get("date") or "")[:10]

    url_re = re.compile(r"https?://(?:www\.)?theladders\.com/(?:job|job-listing)/[^\s\"'<>)]+", flags=re.IGNORECASE)
    leads: List[dict] = []
    seen_urls = set()
    for m in url_re.finditer(body):
        clean_u = m.group(0).split("?")[0].rstrip(".,;)")
        if clean_u in seen_urls:
            continue
        seen_urls.add(clean_u)

        ctx_before = body[max(0, m.start() - 280) : m.start()]
        ctx_lines = [
            ln.strip()
            for ln in ctx_before.splitlines()
            if ln.strip() and "http" not in ln.lower() and not re.match(r"^\$?\s*\d{2,3}\s*[kK]", ln.strip())
        ]
        role = ctx_lines[-1] if ctx_lines else subj
        company = _extract_ladders_company_from_url(clean_u, role)
        if not company and len(ctx_lines) >= 2:
            company = ctx_lines[-2]
        company = _clean_company_name(company)
        if not role or not company:
            continue

        salary = _normalize_gmail_salary(ctx_before) or "$100,000+"
        leads.append(
            {
                "board": "ladders_alert",
                "board_label": "Ladders Alert",
                "require_direct_ats": True,
                "company": company,
                "role": role,
                "location": "Remote (United States)",
                "is_remote_hint": True,
                "salary_range": salary,
                "posted_at": date_str,
                "snippet": ctx_before[-400:].strip() or subj,
                "url": clean_u,
            }
        )
    return leads


def _build_resolved_gmail_card(ld: dict, resolved: dict, id_prefix: str = "ga") -> Optional[dict]:
    """Build a scored card dict for a Gmail alert resolved to a free direct ATS posting."""
    direct_url = str(resolved.get("url") or "").strip()
    if not direct_url or any(bad in direct_url.lower() for bad in _BLOCKED_AGGREGATOR_URL_MARKERS):
        return None
    jd_final = str(resolved.get("jd_text") or ld.get("jd_text") or ld.get("snippet") or "")[:6000]
    sal_final = str(resolved.get("salary_range") or ld.get("salary_range") or "").strip()
    if not _meets_min_salary(sal_final, jd_final, min_salary=120000):
        return None
    posted = str(resolved.get("posted_at") or ld.get("posted_at") or "")[:10]
    board = str(ld.get("board") or "gmail_alert")
    board_label = str(ld.get("board_label") or "Gmail Alert")
    return {
        "id": f"{id_prefix}-{board}-{resolved['ats']}-{_stable_id_hash(direct_url)}",
        "source": f"{board_label} -> Direct ATS ({resolved['ats'].title()})",
        "company": resolved["company"],
        "role": resolved["role"],
        "location": resolved["location"],
        "job_url": direct_url,
        "url": direct_url,
        "posted_at": posted,
        "updated_at": posted,
        "salary_range": sal_final,
        "jd_text": jd_final,
        "jd_snippet": jd_final[:650],
        "direct_ats_resolved": True,
        "resolved_ats": {
            "ats": resolved["ats"],
            "token": resolved["token"],
            "company": resolved["company"],
        },
    }


def _fetch_gmail_job_alerts(custom_query: str = "", days: int = 14) -> List[dict]:
    """
    Scan Gmail via the Apps Script GET bridge across your configured `Job-Alerts`
    label plus LinkedIn, Indeed, ZipRecruiter, and TheLadders sender digests,
    enrich/verify eligibility, and resolve leads straight to Direct Employer ATS pages.
    """
    if os.environ.get("JOBSEARCH_DISABLE_GMAIL_ALERTS") == "1":
        return []

    alerts_label = _get_gmail_job_alerts_label()
    queries: List[str] = []
    if alerts_label:
        queries.append(f"label:{alerts_label} newer_than:{days}d")
    queries.append(_GMAIL_ALERT_NON_LINKEDIN_QUERY.format(days=days))
    queries.append(_GMAIL_ALERT_LINKEDIN_QUERY.format(days=days))

    messages: List[dict] = []
    seen_msg_keys = set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(queries)) as pool:
        futs = [pool.submit(_gmail_search_via_bridge, q, 25) for q in queries]
        for fut in concurrent.futures.as_completed(futs):
            try:
                batch = fut.result() or []
            except Exception:
                batch = []
            for m in batch:
                mid = str(m.get("id") or "").strip()
                mk = mid or (
                    str(m.get("from") or "").lower(),
                    str(m.get("subject") or ""),
                    str(m.get("date") or ""),
                    str(m.get("body") or m.get("snippet") or "")[:120],
                )
                if mk in seen_msg_keys:
                    continue
                seen_msg_keys.add(mk)
                messages.append(m)

    if not messages:
        return []

    raw_leads: List[dict] = []
    for msg in messages:
        sender_low = str(msg.get("from") or "").lower()
        if "linkedin.com" in sender_low:
            raw_leads.extend(_parse_linkedin_alert_email(msg))
        elif "indeed.com" in sender_low:
            raw_leads.extend(_parse_indeed_alert_email(msg))
        elif "ziprecruiter.com" in sender_low:
            raw_leads.extend(_parse_ziprecruiter_alert_email(msg))
        elif "theladders.com" in sender_low or "ladders.com" in sender_low:
            raw_leads.extend(_parse_ladders_alert_email(msg))

    filtered_leads: List[dict] = []
    seen_comp_role = set()
    for lead in raw_leads:
        comp = _clean_company_name(lead.get("company") or "")
        role = str(lead.get("role") or "").strip()
        if not comp or not role:
            continue
        if not _matches_role_relevance(role, lead.get("snippet") or "", custom_query, comp):
            continue
        sal = str(lead.get("salary_range") or "")
        if sal and not _meets_min_salary(sal, "", min_salary=120000):
            continue

        loc = str(lead.get("location") or "United States")
        is_us_generic = loc.strip().lower() in ("united states", "usa", "us")
        if not (lead.get("board") == "linkedin_alert" and is_us_generic):
            ok_loc, norm_loc = _is_remote_or_utah(
                loc,
                role,
                lead.get("snippet") or "",
                is_remote_flag=bool(lead.get("is_remote_hint")),
            )
            if not ok_loc:
                continue
            lead["location"] = norm_loc or loc

        dk = (slugify(comp), slugify(role))
        if dk in seen_comp_role:
            continue
        seen_comp_role.add(dk)
        lead["company"] = comp
        filtered_leads.append(lead)

    if not filtered_leads:
        return []

    # Concurrently fetch full public JD for top LinkedIn alert cards lacking full JD
    li_indices = [i for i, ld in enumerate(filtered_leads) if ld.get("linkedin_job_id")][:15]
    if li_indices:
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            futs = {
                pool.submit(_fetch_linkedin_job_detail, filtered_leads[i]["linkedin_job_id"]): i
                for i in li_indices
            }
            for fut in concurrent.futures.as_completed(futs):
                idx = futs[fut]
                try:
                    full_jd = fut.result() or ""
                except Exception:
                    full_jd = ""
                if full_jd:
                    filtered_leads[idx]["jd_text"] = full_jd

    # Concurrently upgrade Gmail alert leads straight to Free Direct Employer ATS URLs
    probe_targets = filtered_leads[:30]
    resolved_map: Dict[int, Optional[dict]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        def _resolve_idx(pair: Tuple[int, dict]) -> Tuple[int, Optional[dict]]:
            idx, ld = pair
            hint = str(ld.get("jd_text") or ld.get("snippet") or "")
            return idx, resolve_direct_ats_job(ld["company"], ld["role"], hint)

        for idx, res in pool.map(_resolve_idx, enumerate(probe_targets)):
            resolved_map[idx] = res

    results: List[dict] = []
    for idx, ld in enumerate(filtered_leads):
        resolved = resolved_map.get(idx) if idx < len(probe_targets) else None
        if resolved and resolved.get("rejected_location"):
            continue

        if resolved:
            card = _build_resolved_gmail_card(ld, resolved, id_prefix="ga")
            if card:
                results.append(card)
            continue

        if ld.get("require_direct_ats"):
            continue

        jd_final = str(ld.get("jd_text") or ld.get("snippet") or "")[:6000]
        sal_final = str(ld.get("salary_range") or "").strip() or _extract_salary_safe(jd_final)
        ok_loc, norm_loc = _is_remote_or_utah(
            ld.get("location") or "",
            ld.get("role") or "",
            jd_final,
            is_remote_flag=bool(ld.get("is_remote_hint")),
        )
        if not ok_loc:
            continue
        if not _meets_min_salary(sal_final, jd_final, min_salary=120000):
            continue

        clean_u = str(ld.get("url") or "").strip()
        if not clean_u.startswith("https://") or any(bad in clean_u.lower() for bad in _BLOCKED_AGGREGATOR_URL_MARKERS):
            continue

        board = str(ld.get("board") or "gmail_alert")
        board_label = str(ld.get("board_label") or "Gmail Alert")
        posted = str(ld.get("posted_at") or "")[:10]
        ld_comp = ld["company"]
        ld_role = ld["role"]
        results.append(
            {
                "id": f"ga-{board}-{_stable_id_hash(f'{ld_comp}:{ld_role}:{clean_u}')}",
                "source": f"{board_label.replace(' Alert', '')} (Gmail Alert)",
                "company": ld_comp,
                "role": ld_role,
                "location": norm_loc or ld.get("location") or "Remote",
                "job_url": clean_u,
                "url": clean_u,
                "posted_at": posted,
                "updated_at": posted,
                "salary_range": sal_final,
                "jd_text": jd_final,
                "jd_snippet": jd_final[:650],
                "direct_ats_resolved": False,
            }
        )

    return results


def _fetch_ladders_from_gmail(custom_query: str = "") -> List[dict]:
    """Scan Gmail via the Apps Script GET bridge for Ladders alert emails (Direct-ATS only)."""
    q = 'from:theladders.com OR "theladders.com/job-listing" newer_than:30d'
    if custom_query:
        q += f' "{custom_query}"'
    messages = _gmail_search_via_bridge(q, max_threads=15)
    if not messages:
        return []

    results: List[dict] = []
    for msg in messages:
        for ld in _parse_ladders_alert_email(msg):
            if not _matches_role_relevance(ld["role"], ld.get("snippet") or "", custom_query, ld["company"]):
                continue
            resolved = resolve_direct_ats_job(ld["company"], ld["role"], ld.get("snippet") or "")
            if resolved and not resolved.get("rejected_location"):
                card = _build_resolved_gmail_card(ld, resolved, id_prefix="ladders-gmail")
                if card:
                    results.append(card)
    return results


# ---------------------------------------------------------------------------
# Universal Direct-ATS Resolver, WWR Lead Radar -> Direct ATS & HN Who's Hiring
# ---------------------------------------------------------------------------

_SAFE_ATS_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,50}$")
_COMMON_FIRST_WORD_STOPS = frozenset(
    {
        "first", "united", "national", "global", "american", "modern", "future",
        "smart", "cloud", "digital", "prime", "general", "pacific", "atlantic",
        "summit", "apex", "open", "true", "next", "clear", "direct", "better",
    }
)
_AGGREGATOR_OR_GENERIC_HOSTS = (
    "greenhouse.io", "ashbyhq.com", "lever.co", "workable.com", "rippling.com",
    "myworkdayjobs.com", "smartrecruiters.com", "bamboohr.com", "jobvite.com",
    "weworkremotely.com", "himalayas.app", "jobicy.com", "remoteok.com", "remotive.com",
    "workingnomads.com", "linkedin.com", "indeed.com", "ziprecruiter.com", "theladders.com",
    "github.com", "youtube.com", "youtu.be", "twitter.com", "x.com", "ycombinator.com",
    "cloudflare.com", "cloudfront.net", "amazonaws.com", "bit.ly", "t.co",
    "mailchi.mp", "hubspot.com", "typeform.com", "google.com", "forms.gle",
)
_TITLE_STOP_WORDS = frozenset(
    {
        "senior", "staff", "lead", "principal", "junior", "associate", "remote",
        "usa", "the", "and", "for", "with", "opportunity", "full", "time",
        "in", "on", "at", "to", "of", "by", "as", "is", "or", "an", "us", "uk", "ii", "iii", "iv",
    }
)
_DIRECT_ATS_POSITIVE_TTL = 30 * 86400
_DIRECT_ATS_NEGATIVE_TTL = 7 * 86400


def _extract_salary_safe(text: str) -> str:
    try:
        from resume_tailor import extract_salary_from_text
        return extract_salary_from_text(text)
    except Exception:
        m = re.search(r"\$\d{2,3},\d{3}(?:\s*[-–]\s*\$\d{2,3},\d{3})?", text or "")
        return m.group(0) if m else ""


def _is_direct_ats_url(url: str) -> bool:
    u = (url or "").strip().lower()
    return any(
        marker in u
        for marker in (
            "greenhouse.io",
            "ashbyhq.com",
            "lever.co",
            "apply.workable.com",
            "ats.rippling.com",
            "myworkdayjobs.com",
            "smartrecruiters.com",
            "bamboohr.com/careers/",
            "gh_jid=",
        )
    )


def _load_ats_company_cache() -> dict:
    with _ATS_CACHE_LOCK:
        if ATS_COMPANY_CACHE_PATH.exists():
            try:
                data = json.loads(ATS_COMPANY_CACHE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}


def _save_ats_company_cache(cache: dict) -> None:
    with _ATS_CACHE_LOCK:
        try:
            ATS_COMPANY_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            ATS_COMPANY_CACHE_PATH.write_text(json.dumps(cache, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass


def _lookup_known_board(company: str) -> Optional[tuple]:
    """Return cached or watchlist/seed (ats, token) for a company name when known."""
    norm = re.sub(r"[^a-z0-9]+", "", (company or "").lower())
    if not norm:
        return None

    for b in GREENHOUSE_BOARDS:
        if re.sub(r"[^a-z0-9]+", "", (b.get("company") or "").lower()) == norm:
            return ("greenhouse", b["token"])
    for b in ASHBY_BOARDS:
        if re.sub(r"[^a-z0-9]+", "", (b.get("company") or "").lower()) == norm:
            return ("ashby", b["token"])

    prof_path = ROOT_DIR / "master" / "profile.json"
    if prof_path.exists():
        try:
            prof = json.loads(prof_path.read_text(encoding="utf-8"))
            for w in (prof.get("passion_profile") or {}).get("watchlist") or []:
                ats = str(w.get("ats") or "").strip().lower()
                tok = str(w.get("token") or "").strip()
                w_norm = re.sub(r"[^a-z0-9]+", "", str(w.get("company") or "").lower())
                if (
                    w_norm == norm
                    and ats in ("greenhouse", "ashby", "lever", "workable", "rippling", "smartrecruiters", "bamboohr")
                    and tok
                ):
                    return (ats, tok)
        except Exception:
            pass
    return None


_GLUED_COMPANY_SUFFIXES = (
    "technologies", "technology", "solutions", "systems", "software",
    "insurance", "robotics", "health", "financial", "holdings", "group",
)
_SAFE_SR_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,60}$")


def _candidate_ats_slugs(company: str, jd_text: str = "") -> List[str]:
    """Generate safe, bounded candidate ATS board slugs for an unknown employer."""
    clean = _clean_company_name(company)
    stripped = re.sub(
        r"[\s,]+(?:inc\.?|llc|l\.l\.c\.|ltd\.?|corp\.?|corporation|company|co\.|group|holdings|"
        r"technologies|technology|solutions|systems|labs|software|ai)$",
        "",
        clean,
        flags=re.IGNORECASE,
    ).strip(" ,.-")
    base_name = stripped if len(stripped) >= 3 else clean
    base = re.sub(r"[^a-z0-9]+", "", base_name.lower())
    dash = re.sub(r"[^a-z0-9]+", "-", base_name.lower()).strip("-")
    words = [re.sub(r"[^a-z0-9]+", "", w.lower()) for w in base_name.split() if w.strip()]
    first = words[0] if words else ""

    raw_cands: List[str] = []
    if base:
        raw_cands.append(base)
        for glued_suf in _GLUED_COMPANY_SUFFIXES:
            if base.endswith(glued_suf) and len(base) - len(glued_suf) >= 4:
                raw_cands.append(base[: -len(glued_suf)])
    if dash and dash != base:
        raw_cands.append(dash)
    if first and len(first) >= 5 and first not in _COMMON_FIRST_WORD_STOPS and first != base:
        raw_cands.append(first)

    for url_m in re.findall(r"https?://([a-z0-9.-]+)", jd_text or "", flags=re.IGNORECASE):
        host = url_m.lower().lstrip("www.")
        if not host or any(host == d or host.endswith("." + d) for d in _AGGREGATOR_OR_GENERIC_HOSTS):
            continue
        labels = [lbl for lbl in host.split(".") if lbl and lbl not in ("www", "careers", "jobs", "apply")]
        if len(labels) >= 2:
            stem = re.sub(r"[^a-z0-9-]+", "", labels[-2])
            if stem and stem not in raw_cands:
                raw_cands.append(stem)

    if base:
        for suf in ("work", "hq", "labs", "inc", "ai", "io"):
            raw_cands.append(f"{base}{suf}")

    out: List[str] = []
    seen = set()
    for c in raw_cands:
        cand = c.strip().lower()
        if ".." in cand or "/" in cand or not _SAFE_ATS_SLUG_RE.fullmatch(cand):
            continue
        if cand not in seen:
            seen.add(cand)
            out.append(cand)
        if len(out) >= 8:
            break
    return out


def _title_tokens(title: str) -> set:
    return {
        w
        for w in re.findall(r"[a-z0-9]{2,}", (title or "").lower())
        if w not in _TITLE_STOP_WORDS
    }


def _title_overlap_score(target_role: str, candidate_title: str) -> float:
    t_words = _title_tokens(target_role)
    if not t_words:
        return 0.0
    c_words = _title_tokens(candidate_title)
    if not c_words:
        return 0.0
    return len(t_words.intersection(c_words)) / float(len(t_words))


def _format_bamboohr_loc(j: dict) -> Tuple[str, bool]:
    is_rem = bool(j.get("isRemote")) or str(j.get("locationType") or "") == "1"
    loc_obj = (
        j.get("location")
        if isinstance(j.get("location"), dict)
        else (j.get("atsLocation") if isinstance(j.get("atsLocation"), dict) else {})
    )
    parts = [str(loc_obj.get(k) or "").strip() for k in ("city", "state", "country") if loc_obj.get(k)]
    loc = ", ".join(parts)
    if is_rem:
        loc = f"Remote ({loc})" if loc and "remote" not in loc.lower() else (loc or "Remote")
    return loc or ("Remote" if is_rem else "United States"), is_rem


def _probe_company_ats_jobs(ats: str, token: str) -> Optional[List[dict]]:
    """Query an employer's free public ATS job list API; return None if board missing, else list."""
    a = (ats or "").strip().lower()
    raw_t = (token or "").strip()
    t = raw_t if a == "smartrecruiters" else raw_t.lower()
    slug_re = _SAFE_SR_SLUG_RE if a == "smartrecruiters" else _SAFE_ATS_SLUG_RE
    if ".." in t or "/" in t or not slug_re.fullmatch(t):
        return None
    qt = urllib.parse.quote(t, safe="")

    if a == "greenhouse":
        data = _fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{qt}/jobs", timeout=5)
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list) or not jobs:
            return None
        out = []
        for j in jobs:
            loc = ((j.get("location") or {}).get("name") or "").strip() or "United States"
            out.append({
                "id": j.get("id"),
                "title": (j.get("title") or "").strip(),
                "location": loc,
                "url": (j.get("absolute_url") or f"https://boards.greenhouse.io/{qt}/jobs/{j.get('id')}").strip(),
                "is_remote": "remote" in loc.lower(),
                "posted_at": (j.get("updated_at") or j.get("first_published") or "")[:10],
                "jd_text": "",
                "salary_range": "",
            })
        return out

    if a == "ashby":
        data = _fetch_json(f"https://api.ashbyhq.com/posting-api/job-board/{qt}", timeout=5)
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list) or not jobs:
            return None
        out = []
        for j in jobs:
            wp = str(j.get("workplaceType") or "").strip()
            is_rem = bool(j.get("isRemote") or wp.lower() == "remote")
            loc = (j.get("location") or ("Remote" if is_rem else "United States")).strip()
            sec = [str(s.get("location") or "").strip() for s in (j.get("secondaryLocations") or []) if isinstance(s, dict) and s.get("location")]
            if sec and "remote" not in loc.lower() and any("remote" in sl.lower() for sl in sec):
                loc = next(sl for sl in sec if "remote" in sl.lower())
            desc = (j.get("descriptionPlain") or _strip_html(j.get("descriptionHtml") or "")).strip()
            comp_sum = ((j.get("compensation") or {}).get("compensationTierSummary") or "").strip()
            out.append({
                "id": j.get("id"),
                "title": (j.get("title") or "").strip(),
                "location": loc,
                "url": (j.get("jobUrl") or j.get("applyUrl") or f"https://jobs.ashbyhq.com/{qt}").strip(),
                "is_remote": is_rem,
                "workplace_type": wp,
                "posted_at": (j.get("publishedAt") or "")[:10],
                "jd_text": desc[:6000],
                "salary_range": comp_sum or _extract_salary_safe(desc),
            })
        return out

    if a == "lever":
        data = _fetch_json(f"https://api.lever.co/v0/postings/{qt}?mode=json", timeout=5)
        postings = data if isinstance(data, list) else (data.get("data") or data.get("jobs") if isinstance(data, dict) else None)
        if not isinstance(postings, list) or not postings:
            return None
        out = []
        for j in postings:
            if not isinstance(j, dict):
                continue
            cats = j.get("categories") or {}
            wp = str(j.get("workplaceType") or "").strip()
            is_rem = wp.lower() == "remote"
            loc = str(cats.get("location") or ("Remote" if is_rem else "United States")).strip()
            desc = str(j.get("descriptionPlain") or _strip_html(j.get("description") or "")).strip()
            sr = j.get("salaryRange") or {}
            sal_str = ""
            if isinstance(sr, dict) and sr.get("min") and sr.get("max"):
                try:
                    vmin, vmax = int(float(sr["min"])), int(float(sr["max"]))
                    if 30000 <= vmin <= vmax <= 999000:
                        sal_str = f"${vmin:,} - ${vmax:,}"
                except Exception:
                    pass
            posted = ""
            if isinstance(j.get("createdAt"), (int, float)) and j["createdAt"] > 0:
                try:
                    posted = datetime.datetime.fromtimestamp(j["createdAt"] / 1000.0, tz=datetime.timezone.utc).strftime("%Y-%m-%d")
                except Exception:
                    posted = ""
            out.append({
                "id": j.get("id"),
                "title": (j.get("text") or j.get("title") or "").strip(),
                "location": loc,
                "url": (j.get("hostedUrl") or j.get("applyUrl") or f"https://jobs.lever.co/{qt}").strip(),
                "is_remote": is_rem,
                "workplace_type": wp,
                "posted_at": posted,
                "jd_text": desc[:6000],
                "salary_range": sal_str or _extract_salary_safe(desc),
            })
        return out

    if a == "workable":
        data = _fetch_json(f"https://apply.workable.com/api/v1/widget/accounts/{qt}", timeout=5)
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list) or not jobs:
            return None
        out = []
        for j in jobs:
            is_rem = bool(j.get("telecommuting"))
            loc_parts = [str(j.get(k) or "").strip() for k in ("city", "state", "country") if j.get(k)]
            loc = ", ".join(loc_parts) or ("Remote" if is_rem else "United States")
            if is_rem and "remote" not in loc.lower():
                loc = f"Remote ({loc})"
            out.append({
                "id": j.get("shortcode") or j.get("code") or "",
                "title": (j.get("title") or "").strip(),
                "location": loc,
                "url": (j.get("url") or j.get("application_url") or f"https://apply.workable.com/{qt}/").strip(),
                "is_remote": is_rem,
                "posted_at": (j.get("published_on") or j.get("created_at") or "")[:10],
                "jd_text": "",
                "salary_range": "",
            })
        return out

    if a == "rippling":
        data = _fetch_json(f"https://api.rippling.com/platform/api/ats/v1/board/{qt}/jobs", timeout=5)
        jobs = data if isinstance(data, list) else (data.get("items") or data.get("jobs") or data.get("results") if isinstance(data, dict) else None)
        if not isinstance(jobs, list) or not jobs:
            return None
        out = []
        for j in jobs:
            if not isinstance(j, dict):
                continue
            wl = j.get("workLocation") or j.get("location") or {}
            loc = wl if isinstance(wl, str) else (str(wl.get("label") or wl.get("name") or "") if isinstance(wl, dict) else "")
            is_rem = "remote" in loc.lower()
            out.append({
                "id": j.get("uuid") or j.get("id") or "",
                "title": (j.get("name") or j.get("title") or "").strip(),
                "location": loc or ("Remote" if is_rem else "United States"),
                "url": (j.get("url") or f"https://ats.rippling.com/{qt}").strip(),
                "is_remote": is_rem,
                "posted_at": str(j.get("updatedAt") or j.get("createdAt") or "")[:10],
                "jd_text": "",
                "salary_range": "",
            })
        return out

    if a == "smartrecruiters":
        data = _fetch_json(f"https://api.smartrecruiters.com/v1/companies/{qt}/postings?limit=100", timeout=5)
        jobs = data.get("content") if isinstance(data, dict) else None
        if not isinstance(jobs, list) or not jobs:
            return None
        out = []
        for j in jobs:
            if not isinstance(j, dict):
                continue
            pid = str(j.get("id") or "").strip()
            title = (j.get("name") or "").strip()
            if not pid or not title:
                continue
            loc_obj = j.get("location") if isinstance(j.get("location"), dict) else {}
            is_rem = bool(loc_obj.get("remote"))
            loc_parts = [str(loc_obj.get(k) or "").strip() for k in ("city", "region", "country") if loc_obj.get(k)]
            loc = str(loc_obj.get("fullLocation") or ", ".join(loc_parts) or ("Remote" if is_rem else "United States")).strip()
            out.append({
                "id": pid,
                "title": title,
                "location": loc,
                "url": f"https://jobs.smartrecruiters.com/{qt}/{urllib.parse.quote(pid, safe='')}",
                "is_remote": is_rem,
                "posted_at": str(j.get("releasedDate") or "")[:10],
                "jd_text": "",
                "salary_range": "",
            })
        return out

    if a == "bamboohr":
        data = _fetch_json(f"https://{qt}.bamboohr.com/careers/list", timeout=5)
        jobs = data.get("result") if isinstance(data, dict) else None
        if not isinstance(jobs, list) or not jobs:
            return None
        out = []
        for j in jobs:
            if not isinstance(j, dict):
                continue
            jid = str(j.get("id") or "").strip()
            title = (j.get("jobOpeningName") or j.get("title") or "").strip()
            if not jid or not title:
                continue
            loc, is_rem = _format_bamboohr_loc(j)
            out.append({
                "id": jid,
                "title": title,
                "location": loc,
                "url": f"https://{qt}.bamboohr.com/careers/{urllib.parse.quote(jid, safe='')}",
                "is_remote": is_rem,
                "posted_at": "",
                "jd_text": "",
                "salary_range": "",
            })
        return out

    return None


def resolve_direct_ats_job(company: str, role: str, jd_hint: str = "") -> Optional[dict]:
    """
    Resolve an employer + role title to its FREE, direct official ATS application page
    across Greenhouse, Ashby, Lever, Workable, Rippling, SmartRecruiters, or BambooHR
    (with 30d/7d persistent cache). Returns None if unresolvable, or
    {"rejected_location": True} if real posting fails location filter.
    """
    clean_comp = _clean_company_name(company)
    if not clean_comp or not (role or "").strip():
        return None
    cache_key = re.sub(r"[^a-z0-9]+", "", clean_comp.lower())
    if not cache_key:
        return None

    now_ts = time.time()
    cache = _load_ats_company_cache()
    cached_entry = cache.get(cache_key) if isinstance(cache, dict) else None

    board_pair: Optional[tuple] = None
    board_jobs: Optional[List[dict]] = None

    known = _lookup_known_board(clean_comp)
    if known:
        board_pair = known
        board_jobs = _probe_company_ats_jobs(known[0], known[1])

    if board_jobs is None and isinstance(cached_entry, dict):
        ts = float(cached_entry.get("ts") or 0)
        if cached_entry.get("ats") and cached_entry.get("token") and (now_ts - ts) <= _DIRECT_ATS_POSITIVE_TTL:
            board_pair = (cached_entry["ats"], cached_entry["token"])
            board_jobs = _probe_company_ats_jobs(cached_entry["ats"], cached_entry["token"])
        elif cached_entry.get("miss") and (now_ts - ts) <= _DIRECT_ATS_NEGATIVE_TTL:
            return None

    if board_jobs is None:
        slugs = _candidate_ats_slugs(clean_comp, jd_hint)
        for idx, slug in enumerate(slugs):
            ats_order = (
                ("greenhouse", "ashby", "lever", "workable", "rippling", "smartrecruiters", "bamboohr")
                if idx < 2
                else ("greenhouse", "ashby", "lever", "smartrecruiters")
            )
            for ats_name in ats_order:
                jobs = _probe_company_ats_jobs(ats_name, slug)
                if jobs:
                    board_pair = (ats_name, slug)
                    board_jobs = jobs
                    cache[cache_key] = {"ats": ats_name, "token": slug, "company": clean_comp, "ts": int(now_ts)}
                    _save_ats_company_cache(cache)
                    break
            if board_jobs:
                break

        if not board_jobs:
            cache[cache_key] = {"miss": True, "company": clean_comp, "ts": int(now_ts)}
            _save_ats_company_cache(cache)
            return None

    assert board_pair is not None
    ats, token = board_pair

    scored_cands: List[Tuple[tuple, dict]] = []
    for item in board_jobs:
        ov = _title_overlap_score(role, item.get("title") or "")
        if ov < 0.55:
            continue
        ok_pre, _ = _is_remote_or_utah(
            item.get("location") or "",
            item.get("title") or "",
            "",
            is_remote_flag=bool(item.get("is_remote")),
            workplace_type=str(item.get("workplace_type") or ""),
        )
        exact_boost = 1 if (item.get("title") or "").strip().lower() == role.strip().lower() else 0
        scored_cands.append(((round(ov, 2), 1 if ok_pre else 0, exact_boost), item))

    if not scored_cands:
        return None

    scored_cands.sort(key=lambda pair: pair[0], reverse=True)
    best = dict(scored_cands[0][1])

    resolved_loc = best.get("location") or "United States"
    resolved_url = best.get("url") or ""
    resolved_jd = best.get("jd_text") or ""
    resolved_sal = best.get("salary_range") or ""
    resolved_rem = bool(best.get("is_remote"))
    resolved_title = best.get("title") or role
    resolved_posted = best.get("posted_at") or ""

    if best.get("id"):
        qt = urllib.parse.quote(token, safe="")
        jid_q = urllib.parse.quote(str(best["id"]), safe="")
        if ats == "greenhouse":
            detail = _fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{qt}/jobs/{jid_q}", timeout=5)
            if isinstance(detail, dict):
                resolved_title = (detail.get("title") or resolved_title).strip()
                resolved_url = (detail.get("absolute_url") or resolved_url).strip()
                det_loc = ((detail.get("location") or {}).get("name") or resolved_loc).strip()
                offices = [str(o.get("name") or "").strip() for o in (detail.get("offices") or []) if isinstance(o, dict) and o.get("name")]
                if det_loc.lower() == "remote" and offices:
                    det_loc = f"Remote ({', '.join(offices[:2])})"
                resolved_loc = det_loc
                resolved_rem = "remote" in resolved_loc.lower()
                resolved_jd = _strip_html(detail.get("content") or "")[:6000]
                for pr in detail.get("pay_input_ranges") or []:
                    if isinstance(pr, dict) and pr.get("min_cents") and pr.get("max_cents"):
                        try:
                            vmin = int(pr["min_cents"]) // 100
                            vmax = int(pr["max_cents"]) // 100
                            if 30000 <= vmin <= vmax <= 999000:
                                resolved_sal = f"${vmin:,} - ${vmax:,}"
                                break
                        except Exception:
                            pass
                if not resolved_sal:
                    resolved_sal = _extract_salary_safe(resolved_jd)
                if detail.get("updated_at"):
                    resolved_posted = str(detail["updated_at"])[:10]
        elif ats == "smartrecruiters":
            detail = _fetch_json(f"https://api.smartrecruiters.com/v1/companies/{qt}/postings/{jid_q}", timeout=5)
            if isinstance(detail, dict):
                sections = (detail.get("jobAd") or {}).get("sections") or {}
                if isinstance(sections, dict):
                    parts = [
                        _strip_html(str(sections[k]["text"]))
                        for k in ("companyDescription", "jobDescription", "qualifications", "additionalInformation")
                        if isinstance(sections.get(k), dict) and sections[k].get("text")
                    ]
                    if parts:
                        resolved_jd = "\n\n".join(parts)[:6000]
                post_u = str(detail.get("postingUrl") or detail.get("applyUrl") or "").strip()
                if post_u.startswith("http"):
                    resolved_url = post_u
                if not resolved_sal:
                    resolved_sal = _extract_salary_safe(resolved_jd)
        elif ats == "bamboohr":
            detail = _fetch_json(f"https://{qt}.bamboohr.com/careers/{jid_q}/detail", timeout=5)
            if isinstance(detail, dict):
                opening = (detail.get("result") or {}).get("jobOpening") or {}
                if isinstance(opening, dict):
                    if opening.get("description"):
                        resolved_jd = _strip_html(str(opening["description"]))[:6000]
                    if opening.get("compensation"):
                        resolved_sal = str(opening["compensation"]).strip()
                    if opening.get("datePosted"):
                        resolved_posted = str(opening["datePosted"])[:10]
                    share_u = str(opening.get("jobOpeningShareUrl") or "").strip()
                    if share_u.startswith("http"):
                        resolved_url = share_u
                if not resolved_sal:
                    resolved_sal = _extract_salary_safe(resolved_jd)

    ok_final, norm_loc = _is_remote_or_utah(
        resolved_loc,
        resolved_title,
        resolved_jd,
        is_remote_flag=resolved_rem,
        workplace_type=str(best.get("workplace_type") or ""),
    )
    if not ok_final:
        return {"rejected_location": True}

    return {
        "ats": ats,
        "token": token,
        "company": clean_comp,
        "role": resolved_title,
        "location": norm_loc or resolved_loc,
        "url": resolved_url,
        "jd_text": resolved_jd,
        "salary_range": resolved_sal,
        "posted_at": resolved_posted,
    }


_WWR_RADAR_CATEGORY_PREFIXES = {
    "programming", "design", "devops and sysadmin", "customer support",
    "management and finance", "product", "sales and marketing",
    "full-stack programming", "front-end programming", "back-end programming",
    "all other remote", "other",
}


def _fetch_wwr_direct_ats_leads(custom_query: str = "") -> List[dict]:
    """
    Use WWR's public RSS feed strictly as a company+role discovery radar, then resolve
    each matching posting straight to the employer's FREE direct ATS URL.
    Never emits any `weworkremotely.com` link.
    """
    import xml.etree.ElementTree as ET

    req = urllib.request.Request(
        "https://weworkremotely.com/remote-jobs.rss",
        headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) JobSearchCommandCenter/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        root = ET.fromstring(raw)
    except Exception:
        return []

    leads: List[dict] = []
    seen_pairs = set()
    for item in root.findall("./channel/item"):
        full_title = html.unescape((item.findtext("title") or "").strip())
        item_cat = html.unescape((item.findtext("category") or "").strip())
        full_title = re.sub(r"^\[[^\]]{2,40}\]\s*", "", full_title).strip()
        if item_cat and full_title.lower().startswith(item_cat.lower() + ":"):
            full_title = full_title[len(item_cat) + 1 :].strip()
        elif full_title.count(":") >= 2:
            first_seg, rest = full_title.split(":", 1)
            if first_seg.strip().lower() in _WWR_RADAR_CATEGORY_PREFIXES:
                full_title = rest.strip()
        if ":" not in full_title:
            continue
        company, title = [p.strip() for p in full_title.split(":", 1)]
        company = _clean_company_name(company)
        title = html.unescape(title).strip()
        if not company or not title:
            continue

        desc = _strip_html(item.findtext("description") or "")
        region = (item.findtext("region") or "Remote").strip() or "Remote"
        reg_low = region.lower()
        is_us_or_global_wwr = bool(
            re.search(r"\b(?:usa|united states|anywhere|worldwide|north america|remote)\b|u\.s\.", reg_low)
        )
        reg_input = region if ("remote" in reg_low or not is_us_or_global_wwr) else f"Remote ({region})"
        ok_pre, _ = _is_remote_or_utah(reg_input, title, desc, is_remote_flag=is_us_or_global_wwr)
        if not ok_pre:
            continue
        if not _matches_role_relevance(title, desc, custom_query, company):
            continue

        key = (company.lower(), title.lower())
        if key in seen_pairs:
            continue
        seen_pairs.add(key)
        leads.append({
            "company": company,
            "role": title,
            "desc": desc,
            "pub": (item.findtext("pubDate") or "")[:16],
        })
        if len(leads) >= 16:
            break

    if not leads:
        return []

    def _resolve_lead(lead: dict) -> Optional[dict]:
        resolved = resolve_direct_ats_job(lead["company"], lead["role"], lead["desc"])
        if not resolved or resolved.get("rejected_location"):
            return None
        direct_url = (resolved.get("url") or "").strip()
        if not direct_url or "weworkremotely.com" in direct_url.lower():
            return None
        jd_final = resolved.get("jd_text") or lead["desc"]
        sal_final = resolved.get("salary_range") or _extract_salary_safe(jd_final)
        posted = resolved.get("posted_at") or lead["pub"]
        return {
            "id": f"direct-{resolved['ats']}-{resolved['token']}-{_stable_id_hash(direct_url)}",
            "source": f"Direct ATS ({resolved['ats'].title()} — Lead Radar)",
            "company": resolved["company"],
            "role": resolved["role"],
            "location": resolved["location"],
            "job_url": direct_url,
            "url": direct_url,
            "posted_at": posted,
            "updated_at": posted,
            "salary_range": sal_final,
            "jd_text": jd_final[:6000],
            "jd_snippet": jd_final[:650],
            "direct_ats_resolved": True,
            "resolved_ats": {
                "ats": resolved["ats"],
                "token": resolved["token"],
                "company": resolved["company"],
            },
        }

    results: List[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for res in pool.map(_resolve_lead, leads):
            if res:
                results.append(res)
    return results


_PAYWALLED_AGGREGATOR_HOSTS = ("remoteok.com", "weworkremotely.com", "theladders.com", "hiringcafe.com")


def _upgrade_jobs_to_direct_ats(jobs: List[dict], max_probes: int = 8) -> List[dict]:
    """Upgrade eligible open-market aggregator job cards to direct free employer ATS URLs."""
    paywalled_indices: List[int] = []
    other_indices: List[int] = []
    for idx, j in enumerate(jobs):
        url_cur = (j.get("job_url") or j.get("url") or "").strip()
        comp_cur = _clean_company_name(j.get("company") or "")
        if not comp_cur or comp_cur.lower() in ("remote employer", "ladders ($100k+ alert)"):
            continue
        if j.get("direct_ats_resolved") or _is_direct_ats_url(url_cur):
            continue
        url_low = url_cur.lower()
        if any(host in url_low for host in _PAYWALLED_AGGREGATOR_HOSTS):
            paywalled_indices.append(idx)
        else:
            other_indices.append(idx)

    probe_indices = (paywalled_indices + other_indices)[: max(0, int(max_probes or 0))]

    def _try_idx(i: int) -> tuple:
        j = jobs[i]
        return i, resolve_direct_ats_job(j.get("company") or "", j.get("role") or "", j.get("jd_text") or "")

    drop_indices = set()
    if probe_indices:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for i, resolved in pool.map(_try_idx, probe_indices):
                if not resolved:
                    continue
                if resolved.get("rejected_location"):
                    drop_indices.add(i)
                    continue
                direct_url = (resolved.get("url") or "").strip()
                if not direct_url or "weworkremotely.com" in direct_url.lower() or "remoteok.com" in direct_url.lower():
                    continue
                j = dict(jobs[i])
                j["job_url"] = direct_url
                j["url"] = direct_url
                j["location"] = resolved["location"] or j.get("location") or "Remote"
                if resolved.get("jd_text") and len(resolved["jd_text"]) > len(j.get("jd_text") or ""):
                    j["jd_text"] = resolved["jd_text"][:6000]
                    j["jd_snippet"] = resolved["jd_text"][:650]
                if resolved.get("salary_range") and not j.get("salary_range"):
                    j["salary_range"] = resolved["salary_range"]
                j["direct_ats_resolved"] = True
                j["resolved_ats"] = {
                    "ats": resolved["ats"],
                    "token": resolved["token"],
                    "company": resolved["company"],
                }
                jobs[i] = j

    cleaned: List[dict] = []
    for idx, j in enumerate(jobs):
        if idx in drop_indices:
            continue
        final_url_low = (j.get("job_url") or j.get("url") or "").strip().lower()
        if "remoteok.com" in final_url_low or "weworkremotely.com" in final_url_low:
            continue
        cleaned.append(j)
    return cleaned


_HN_LOC_MARKER_RE = re.compile(
    r"\b(remote|onsite|on-?site|hybrid|usa?|united states|full[- ]time|contract)\b",
    flags=re.IGNORECASE,
)


def _fetch_hn_whoishiring_jobs(custom_query: str = "") -> List[dict]:
    """
    Search the latest Hacker News 'Ask HN: Who is hiring?' monthly thread via Algolia's
    keyless API and extract US/Worldwide remote engineering manager, SRE, QA & integration roles.
    """
    stories_data = _fetch_json(
        "https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&query=Who+is+hiring&hitsPerPage=3",
        timeout=8,
    )
    stories = stories_data.get("hits") if isinstance(stories_data, dict) else None
    if not isinstance(stories, list) or not stories:
        return []
    story = next(
        (s for s in stories if "who is hiring" in str(s.get("title") or "").lower() and s.get("objectID")),
        None,
    )
    if not story:
        return []
    try:
        sid = int(story["objectID"])
    except Exception:
        return []

    q_param = urllib.parse.quote((custom_query or "").strip() or "remote")
    comments_data = _fetch_json(
        f"https://hn.algolia.com/api/v1/search?tags=comment,story_{sid}&query={q_param}&hitsPerPage=100",
        timeout=8,
    )
    hits = comments_data.get("hits") if isinstance(comments_data, dict) else None
    if not isinstance(hits, list):
        return []

    results: List[dict] = []
    for h in hits:
        if not isinstance(h, dict):
            continue
        try:
            if int(h.get("parent_id") or 0) != sid:
                continue
        except Exception:
            continue

        raw_html = html.unescape(str(h.get("comment_text") or ""))
        clean_text = _strip_html(raw_html)
        if not clean_text:
            continue
        first_line = next((ln.strip() for ln in clean_text.splitlines() if ln.strip()), "")
        parts = [p.strip() for p in first_line.split("|") if p.strip()]
        if len(parts) < 2:
            continue

        company = _clean_company_name(parts[0][:60])
        if not company:
            continue

        if len(parts) >= 3 and _HN_LOC_MARKER_RE.search(parts[1]) and not _HN_LOC_MARKER_RE.search(parts[2]):
            role_cand = parts[2][:100]
            loc_cand = parts[1]
        else:
            role_cand = parts[1][:100]
            loc_cand = " | ".join(parts[2:4]) if len(parts) > 2 else first_line

        role_low = role_cand.lower()
        if not custom_query and any(ex in role_low for ex in EXCLUDE_TITLE_TERMS):
            continue

        ok_loc, norm_loc = _is_remote_or_utah(
            loc_cand,
            role_cand,
            clean_text,
            is_remote_flag="remote" in first_line.lower(),
        )
        if not ok_loc:
            continue
        if not _matches_role_relevance(f"{role_cand} {first_line}", clean_text, custom_query, company):
            continue

        raw_urls = re.findall(r'https?://[^\s"\'<>)]+', raw_html)
        clean_urls = [u.rstrip(".,;)") for u in raw_urls]
        best_url = next((u for u in clean_urls if _is_direct_ats_url(u)), "")
        if not best_url:
            best_url = next(
                (u for u in clean_urls if any(tok in u.lower() for tok in ("/careers", "/jobs", "apply", "lever", "ashby", "greenhouse"))),
                "",
            )
        if not best_url and h.get("objectID"):
            best_url = f"https://news.ycombinator.com/item?id={h['objectID']}"

        obj_id = str(h.get("objectID") or _stable_id_hash(first_line))
        posted = str(h.get("created_at") or "")[:10]
        sal_str = _extract_salary_safe(f"{first_line}\n{clean_text}")

        results.append(
            {
                "id": f"hn-{obj_id}",
                "source": "HN Who's Hiring",
                "company": company,
                "role": role_cand,
                "location": norm_loc,
                "job_url": best_url,
                "url": best_url,
                "posted_at": posted,
                "updated_at": posted,
                "salary_range": sal_str,
                "jd_text": clean_text[:6000],
                "jd_snippet": clean_text[:650],
            }
        )
    return results


# ---------------------------------------------------------------------------
# Headless Playwright Browser Scout (Public Un-Gated Boards + Direct ATS)
# ---------------------------------------------------------------------------

_DEFAULT_BROWSER_SCOUT_QUERIES = [
    "Site Reliability Engineer",
    "Quality Engineering Lead",
    "Solutions Engineer Implementation",
]
_BLOCKED_AGGREGATOR_URL_MARKERS = (
    "weworkremotely.com",
    "hiringcafe.com",
    "theladders.com",
)


def _extract_ladders_company_from_url(url: str, title: str = "", location: str = "") -> str:
    """Derive clean company name from a TheLadders `/job/<role>-<company>-<loc>_<id>` slug."""
    try:
        path = urllib.parse.urlparse(url or "").path or ""
    except Exception:
        return ""
    m = re.search(r"/job/([^/?#]+)", path, flags=re.IGNORECASE)
    if not m:
        return ""
    slug = re.sub(r"_\d+$", "", m.group(1)).lower()
    slug = re.sub(
        r"(?:-(?:virtual-travel|work-from-home|united-states|remote))+(?:-in-[a-z0-9-]+)?$",
        "",
        slug,
    )
    if location:
        loc_slug = re.sub(r"\bremote\b", " ", location.lower())
        loc_slug = re.sub(r"[^a-z0-9]+", "-", loc_slug).strip("-")
        if loc_slug and slug.endswith("-" + loc_slug):
            slug = slug[: -(len(loc_slug) + 1)]
        for piece in re.split(r"[,|·]+", location):
            p_slug = re.sub(r"[^a-z0-9]+", "-", piece.lower()).strip("-")
            if p_slug and len(p_slug) >= 2 and slug.endswith("-" + p_slug):
                slug = slug[: -(len(p_slug) + 1)]

    title_slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    if title_slug and slug.startswith(title_slug + "-"):
        slug = slug[len(title_slug) + 1 :]
    elif title_slug:
        s_toks = [t for t in slug.split("-") if t]
        t_toks = [t for t in title_slug.split("-") if t]
        idx = 0
        while idx < len(t_toks) and idx < len(s_toks) and s_toks[idx] == t_toks[idx]:
            idx += 1
        if 0 < idx < len(s_toks):
            slug = "-".join(s_toks[idx:])

    slug = re.sub(r"^(?:i{1,3}|iv|sre|remote)-+", "", slug).strip("-")
    if not slug or len(slug) < 2:
        return ""
    upper_words = {"llc", "inc", "ai", "io", "us", "ecs"}
    return " ".join(w.upper() if w in upper_words else w.capitalize() for w in slug.split("-") if w)


def _derive_browser_scout_queries(custom_query: str = "", profile: Optional[dict] = None) -> List[str]:
    """Build up to 3 crisp search queries from custom_query or configured target_roles."""
    if (custom_query or "").strip():
        return [custom_query.strip()]

    full_profile = profile if (isinstance(profile, dict) and "search_preferences" in profile) else None
    if full_profile is None:
        prof_path = ROOT_DIR / "master" / "profile.json"
        if prof_path.exists():
            try:
                full_profile = json.loads(prof_path.read_text(encoding="utf-8"))
            except Exception:
                full_profile = {}

    target_roles = [
        str(r).strip()
        for r in ((full_profile or {}).get("search_preferences") or {}).get("target_roles") or []
        if str(r).strip()
    ]
    if not target_roles:
        return list(_DEFAULT_BROWSER_SCOUT_QUERIES)

    joined = " ".join(target_roles).lower()
    queries: List[str] = []
    if any(k in joined for k in ("sre", "cloudops", "reliability", "observability", "telemetry", "devops")):
        queries.append("Site Reliability Engineer")
    if any(k in joined for k in ("qa", "quality", "release", "test")):
        queries.append("Quality Engineering Lead")
    if any(k in joined for k in ("forward", "solutions", "integration", "implementation", "onboarding", "edtech")):
        queries.append("Solutions Engineer Implementation")

    for role_item in target_roles:
        if len(queries) >= 3:
            break
        cleaned = re.sub(r"\([^)]*\)", "", role_item).split("/")[0].strip()
        words = [w for w in cleaned.split() if w.lower() not in ("staff", "senior", "lead", "principal")]
        cand = " ".join(words[:4]).strip()
        if cand and all(cand.lower() not in q.lower() and q.lower() not in cand.lower() for q in queries):
            queries.append(cand)

    return (queries or list(_DEFAULT_BROWSER_SCOUT_QUERIES))[:3]


def _fetch_browser_scout_jobs(
    custom_query: str = "",
    profile: Optional[dict] = None,
    boards: Optional[List[str]] = None,
    timeout_sec: int = 55,
) -> Tuple[List[dict], dict]:
    """
    Launch `scripts/browser_scout.js` in headless Chromium/Chrome to harvest public,
    non-gated job cards across TheLadders ($100K+), ZipRecruiter, BuiltIn, SimplyHired,
    and Hiring.cafe, then resolve leads via `resolve_direct_ats_job()` into direct
    free employer ATS postings.
    """
    if os.environ.get("JOBSEARCH_DISABLE_BROWSER_SCOUT") == "1":
        return [], {"enabled": False, "skipped": True, "reason": "disabled_by_env"}

    node_bin = shutil.which("node") or (
        "/usr/local/bin/node"
        if os.path.exists("/usr/local/bin/node")
        else ("/opt/homebrew/bin/node" if os.path.exists("/opt/homebrew/bin/node") else "")
    )
    script_path = ROOT_DIR / "scripts" / "browser_scout.js"
    if not node_bin or not script_path.exists():
        return [], {"enabled": False, "skipped": True, "reason": "node_or_script_missing"}

    queries = _derive_browser_scout_queries(custom_query, profile)
    cmd = [
        node_bin,
        str(script_path),
        "--queries-json",
        json.dumps(queries),
        "--max-per-board",
        "18",
        "--deadline-ms",
        "40000",
    ]
    if boards:
        cmd.extend(["--boards", ",".join(str(b).strip().lower() for b in boards if str(b).strip())])

    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except Exception as exc:
        return [], {
            "enabled": False,
            "skipped": True,
            "reason": "subprocess_error",
            "error": str(exc)[:160],
        }

    raw_stdout = (proc.stdout or "").strip()
    data = None
    for line in reversed(raw_stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                break
            except Exception:
                continue

    if not isinstance(data, dict) or not data.get("ok"):
        return [], {
            "enabled": False,
            "skipped": True,
            "reason": (data or {}).get("reason") or "browser_scout_failed",
            "error": (data or {}).get("error") or (proc.stderr or "")[:160],
        }

    raw_leads = data.get("jobs") if isinstance(data.get("jobs"), list) else []
    board_meta = data.get("boards") if isinstance(data.get("boards"), dict) else {}

    filtered_leads: List[dict] = []
    seen_comp_role = set()
    for lead in raw_leads:
        if not isinstance(lead, dict):
            continue
        board = str(lead.get("board") or "").strip().lower()
        title = str(lead.get("title") or "").strip()
        raw_url = str(lead.get("url") or "").strip()
        loc = str(lead.get("location") or "Remote").strip() or "Remote"
        snippet = str(lead.get("snippet") or "").strip()
        company = _clean_company_name(str(lead.get("company") or ""))
        if not company and board == "ladders" and raw_url:
            company = _clean_company_name(_extract_ladders_company_from_url(raw_url, title, loc))
        if not company or not title:
            continue

        is_rem = ("remote" in loc.lower()) or ("remote" in title.lower())
        ok_loc, norm_loc = _is_remote_or_utah(loc, title, snippet, is_remote_flag=is_rem)
        if not ok_loc:
            continue
        if not _matches_role_relevance(title, snippet, custom_query, company):
            continue

        dedupe_key = (slugify(company), slugify(title))
        if dedupe_key in seen_comp_role:
            continue
        seen_comp_role.add(dedupe_key)

        item = dict(lead)
        item["company"] = company
        item["location"] = norm_loc or loc
        filtered_leads.append(item)

    # Prioritize paywall/Cloudflare-detail boards requiring Direct ATS resolution first
    filtered_leads.sort(key=lambda x: 0 if x.get("require_direct_ats") else 1)
    probe_targets = filtered_leads[:30]
    overflow_leads = [x for x in filtered_leads[30:] if not x.get("require_direct_ats")]

    resolved_map: Dict[int, Optional[dict]] = {}
    if probe_targets:
        def _probe_one(idx_and_lead: Tuple[int, dict]) -> Tuple[int, Optional[dict]]:
            idx, lead = idx_and_lead
            domain = str(lead.get("company_domain") or "").strip()
            snippet = str(lead.get("snippet") or "").strip()
            jd_hint = f"https://{domain}\n{snippet}".strip() if domain else snippet
            return idx, resolve_direct_ats_job(lead["company"], lead["title"], jd_hint)

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            for idx, res in pool.map(_probe_one, enumerate(probe_targets)):
                resolved_map[idx] = res

    emitted_jobs: List[dict] = []
    direct_ats_count = 0
    per_board_emitted: Dict[str, dict] = {}
    for b_name, b_info in board_meta.items():
        per_board_emitted[b_name] = {
            "status": b_info.get("status", "ok"),
            "raw_count": int(b_info.get("count") or 0),
            "emitted": 0,
            "direct_ats": 0,
            **({"reason": b_info["reason"]} if b_info.get("reason") else {}),
        }

    def _emit_resolved_or_fallback(lead: dict, resolved: Optional[dict]) -> None:
        nonlocal direct_ats_count
        board = str(lead.get("board") or "browser").strip().lower()
        board_label = str(lead.get("board_label") or board.title()).strip()
        b_stat = per_board_emitted.setdefault(board, {"status": "ok", "raw_count": 0, "emitted": 0, "direct_ats": 0})

        if resolved and resolved.get("rejected_location"):
            return

        if resolved:
            direct_url = str(resolved.get("url") or "").strip()
            if not direct_url or any(bad in direct_url.lower() for bad in _BLOCKED_AGGREGATOR_URL_MARKERS):
                return
            jd_final = str(resolved.get("jd_text") or lead.get("snippet") or "")[:6000]
            sal_final = str(resolved.get("salary_range") or lead.get("salary") or "").strip()
            if not _meets_min_salary(sal_final, jd_final, min_salary=120000):
                return
            posted = str(resolved.get("posted_at") or lead.get("posted_at") or "")[:10]
            direct_ats_count += 1
            b_stat["emitted"] += 1
            b_stat["direct_ats"] += 1
            emitted_jobs.append(
                {
                    "id": f"bs-{board}-{resolved['ats']}-{_stable_id_hash(direct_url)}",
                    "source": f"{board_label} -> Direct ATS ({resolved['ats'].title()})",
                    "company": resolved["company"],
                    "role": resolved["role"],
                    "location": resolved["location"],
                    "job_url": direct_url,
                    "url": direct_url,
                    "posted_at": posted,
                    "updated_at": posted,
                    "salary_range": sal_final,
                    "jd_text": jd_final,
                    "jd_snippet": jd_final[:650],
                    "direct_ats_resolved": True,
                    "resolved_ats": {
                        "ats": resolved["ats"],
                        "token": resolved["token"],
                        "company": resolved["company"],
                    },
                    "browser_scout_board": board,
                }
            )
            return

        if lead.get("require_direct_ats"):
            return

        lead_url = str(lead.get("url") or "").strip()
        if not lead_url.startswith("https://") or any(bad in lead_url.lower() for bad in _BLOCKED_AGGREGATOR_URL_MARKERS):
            return
        jd_final = str(lead.get("snippet") or "")[:6000]
        sal_final = str(lead.get("salary") or "").strip()
        if not _meets_min_salary(sal_final, jd_final, min_salary=120000):
            return
        posted = str(lead.get("posted_at") or "")[:10]
        b_stat["emitted"] += 1
        lead_comp = lead["company"]
        lead_title = lead["title"]
        emitted_jobs.append(
            {
                "id": f"bs-{board}-{_stable_id_hash(f'{lead_comp}:{lead_title}:{lead_url}')}",
                "source": f"{board_label} (Browser Scout)",
                "company": lead_comp,
                "role": lead_title,
                "location": lead["location"],
                "job_url": lead_url,
                "url": lead_url,
                "posted_at": posted,
                "updated_at": posted,
                "salary_range": sal_final,
                "jd_text": jd_final,
                "jd_snippet": jd_final[:650],
                "direct_ats_resolved": False,
                "browser_scout_board": board,
            }
        )

    for idx, lead in enumerate(probe_targets):
        _emit_resolved_or_fallback(lead, resolved_map.get(idx))
    for lead in overflow_leads:
        _emit_resolved_or_fallback(lead, None)

    stats = {
        "enabled": True,
        "queries": queries,
        "raw_leads": len(raw_leads),
        "filtered_leads": len(filtered_leads),
        "probed": len(probe_targets),
        "direct_ats_resolved": direct_ats_count,
        "emitted": len(emitted_jobs),
        "duration_sec": round(time.monotonic() - t0, 2),
        "boards": per_board_emitted,
    }
    return emitted_jobs, stats


def _load_passion_domains_for_launchers() -> List[dict]:
    """Load enabled passion domains sorted by weight descending for dynamic search launchers."""
    domains: List[dict] = []
    prof_path = ROOT_DIR / "master" / "profile.json"
    if prof_path.exists():
        try:
            prof = json.loads(prof_path.read_text(encoding="utf-8"))
            raw_domains = (prof.get("passion_profile") or {}).get("domains") or []
            domains = [
                d
                for d in raw_domains
                if isinstance(d, dict) and d.get("enabled", True) and (d.get("keywords") or [])
            ]
        except Exception:
            domains = []
    if not domains:
        domains = [
            {
                "id": "cloud-devtools",
                "name": "Cloud & Developer Tools",
                "weight": 5,
                "keywords": ["observability", "kubernetes", "grafana", "opentelemetry"],
            },
            {
                "id": "edtech-learning",
                "name": "EdTech & Learning Systems",
                "weight": 5,
                "keywords": ["edtech", "k-12", "oneroster", "powerschool"],
            },
        ]
    domains.sort(key=lambda d: int(d.get("weight") or 3), reverse=True)
    return domains


def _format_or_terms(terms: List[str]) -> str:
    cleaned = [str(t).strip() for t in terms if str(t).strip()]
    return " OR ".join(f'"{t}"' if " " in t else t for t in cleaned)


def get_curated_board_launchers() -> List[dict]:
    """
    Return 1-click pre-filtered search URLs across LinkedIn Saved Searches (including dynamic
    Passion Domains), Indeed, ZipRecruiter, Ladders ($100K+), BuiltIn, USAJobs, and HigherEdJobs.
    """
    local_loc = _local_linkedin_location()
    domains = _load_passion_domains_for_launchers()

    def _li_url(query: str, loc: str = "United States", remote_only: bool = True, tpr: str = "r604800") -> str:
        params = {"keywords": query, "location": loc, "f_TPR": tpr}
        if remote_only:
            params["f_WT"] = "2"
        return "https://www.linkedin.com/jobs/search/?" + urllib.parse.urlencode(params)

    def _indeed_url(query: str, loc: str = "Remote", days: int = 7) -> str:
        return "https://www.indeed.com/jobs?" + urllib.parse.urlencode(
            {"q": query, "l": loc, "fromage": str(days)}
        )

    def _zip_url(query: str, loc: str = "Remote", days: int = 7) -> str:
        return "https://www.ziprecruiter.com/jobs-search?" + urllib.parse.urlencode(
            {"search": query, "location": loc, "days": str(days)}
        )

    def _xray_url(query: str, days_flag: str = "qdr:w") -> str:
        return "https://www.google.com/search?" + urllib.parse.urlencode(
            {"q": query, "tbs": days_flag}
        )

    li_fde_q = '("Forward Deployed Engineer" OR "Resident Solutions Architect" OR "Integration Engineer" OR "Partner Solutions")'
    li_sre_q = '("CloudOps" OR "Site Reliability" OR "Observability" OR "Grafana" OR "OpenTelemetry")'
    li_qa_q = '("Quality Assurance" OR "QA Lead" OR "Quality Engineering Manager" OR "Playwright" OR "Release Engineer")'
    li_impl_q = '("EdTech" OR "OneRoster" OR "SIS" OR "Solutions Engineer" OR "Systems Integration")'
    li_local_q = '("SRE" OR "CloudOps" OR "QA Lead" OR "Solutions Engineer" OR "Implementation")'

    ats_sites = "(site:job-boards.greenhouse.io OR site:jobs.ashbyhq.com OR site:jobs.lever.co)"
    xray_fde_q = f'{ats_sites} ("Forward Deployed" OR "Integration Engineer" OR "Resident Solutions Architect" OR "Solutions Architect") ("Remote - US" OR "Remote, US" OR "US Remote")'
    xray_sre_q = f'{ats_sites} ("Staff SRE" OR "Site Reliability" OR "CloudOps" OR "Observability" OR "Grafana") ("Remote - US" OR "Remote, US" OR "United States")'
    xray_qa_q = f'{ats_sites} ("QA Lead" OR "Quality Engineering Manager" OR "Quality Assurance" OR "Playwright" OR "Release Engineer") ("Remote - US" OR "Remote, US" OR "United States")'

    launchers: List[dict] = [
        {
            "category": "xray",
            "board": "Direct ATS X-Ray (Past 7d)",
            "track": "Forward-Deployed & Integration",
            "label": "Greenhouse / Ashby / Lever: FDE, Integration Engineer & Solutions Architect",
            "query": xray_fde_q,
            "notes": "Searches employers' free direct ATS boards over the last 7 days ($0 paywall).",
            "url": _xray_url(xray_fde_q, "qdr:w"),
        },
        {
            "category": "xray",
            "board": "Direct ATS X-Ray (Past 7d)",
            "track": "Staff SRE, CloudOps & Observability",
            "label": "Greenhouse / Ashby / Lever: SRE, CloudOps, Grafana & OpenTelemetry",
            "query": xray_sre_q,
            "notes": "Searches employers' free direct ATS boards for US Remote SRE/Observability roles.",
            "url": _xray_url(xray_sre_q, "qdr:w"),
        },
        {
            "category": "xray",
            "board": "Direct ATS X-Ray (Past 7d)",
            "track": "QA Leadership & Playwright",
            "label": "Greenhouse / Ashby / Lever: QA Lead, QE Manager & Playwright",
            "query": xray_qa_q,
            "notes": "Searches employers' free direct ATS boards for US Remote QA leadership roles.",
            "url": _xray_url(xray_qa_q, "qdr:w"),
        },
    ]

    dom_top_xray: List[str] = []
    for dom in domains[:3]:
        dom_top_xray.extend([str(k).strip() for k in (dom.get("keywords") or [])[:2]])
    dom_top_xray = list(dict.fromkeys(k for k in dom_top_xray if k))[:6]
    xray_passion_q = (
        f'{ats_sites} ({_format_or_terms(dom_top_xray)}) ("Solutions" OR "Implementation" OR "QA" OR "SRE") ("Remote - US" OR "United States")'
        if dom_top_xray
        else xray_fde_q
    )
    launchers.extend(
        [
            {
                "category": "xray",
                "board": "Direct ATS X-Ray (Past Month)",
                "track": "Top Passion Domains",
                "label": f"Direct ATS Passion Search ({', '.join(d.get('name', '') for d in domains[:3])})",
                "query": xray_passion_q,
                "notes": "Finds unknown mission-aligned employers hosting direct ATS boards.",
                "url": _xray_url(xray_passion_q, "qdr:m"),
            },
            {
                "category": "xray",
                "board": "Hiring.cafe (Direct ATS Index)",
                "track": "100K+ Company Career Pages",
                "label": "Hiring.cafe — Direct-to-ATS Job Index (Zero Paywalls)",
                "query": '"Forward Deployed" OR "Integration Engineer" OR "Solutions Architect" OR "QA Lead"',
                "notes": "Aggregates company Greenhouse/Ashby/Lever/Workday pages directly.",
                "url": "https://hiring.cafe/",
            },
        ]
    )

    launchers.extend(
        [
            {
                "category": "linkedin",
                "board": "LinkedIn Jobs (Past 24h)",
                "track": "Forward-Deployed, Architect & Integration",
                "label": "Remote FDE, Resident Solutions Architect & Integration Engineer",
                "query": li_fde_q,
                "notes": "US Remote saved search filtered to Past 24 Hours.",
                "url": _li_url(li_fde_q, tpr="r86400"),
            },
            {
                "category": "linkedin",
                "board": "LinkedIn Jobs (Past 24h)",
                "track": "CloudOps, SRE & Observability",
                "label": "Remote CloudOps, SRE, Grafana & OpenTelemetry",
                "query": li_sre_q,
                "notes": "US Remote saved search filtered to Past 24 Hours.",
                "url": _li_url(li_sre_q, tpr="r86400"),
            },
            {
                "category": "linkedin",
                "board": "LinkedIn Jobs (Past Week)",
                "track": "QA Leadership, Playwright & Release",
                "label": "Remote QA Lead, QE Manager, Playwright & Release",
                "query": li_qa_q,
                "notes": "US Remote player-coach QA & release leadership roles (7d).",
                "url": _li_url(li_qa_q, tpr="r604800"),
            },
            {
                "category": "linkedin",
                "board": "LinkedIn Jobs (Past Week)",
                "track": "Implementation, Onboarding & Integrations",
                "label": "Remote EdTech, OneRoster, Solutions & Integration",
                "query": li_impl_q,
                "notes": "US Remote implementation & partner integration roles (7d).",
                "url": _li_url(li_impl_q, tpr="r604800"),
            },
            {
                "category": "linkedin",
                "board": "LinkedIn Jobs (Local / Hybrid)",
                "track": local_loc if local_loc != "United States" else "Home Region",
                "label": f"Local / Hybrid in {local_loc}: SRE, QA & Solutions",
                "query": li_local_q,
                "notes": f"Saved LinkedIn alert scoped to {local_loc} (Past Week).",
                "url": _li_url(li_local_q, loc=local_loc, remote_only=False, tpr="r604800"),
            },
        ]
    )

    for dom in domains[:4]:
        dom_name = str(dom.get("name") or dom.get("id") or "Passion Domain").strip()
        kws_expr = _format_or_terms((dom.get("keywords") or [])[:4])
        if not kws_expr:
            continue
        dom_q = f'({kws_expr}) ("Solutions" OR "Implementation" OR "QA" OR "Engineer")'
        launchers.append(
            {
                "category": "linkedin",
                "board": "LinkedIn (Passion Domain)",
                "track": dom_name,
                "label": f"Remote {dom_name}: Solutions, Implementation, QA & Engineering",
                "query": dom_q,
                "notes": f"Generated dynamically from your {dom_name} keywords.",
                "url": _li_url(dom_q, tpr="r604800"),
            }
        )

    # Indeed 1-click saved searches
    ind_role_q = '("Forward Deployed" OR "Resident Solutions Architect" OR "Integration Engineer" OR "Partner Solutions" OR "QA Lead" OR "CloudOps")'
    dom_top_kws: List[str] = []
    for dom in domains[:3]:
        dom_top_kws.extend([str(k).strip() for k in (dom.get("keywords") or [])[:2]])
    dom_top_kws = list(dict.fromkeys(k for k in dom_top_kws if k))[:6]
    ind_passion_q = (
        f'({_format_or_terms(dom_top_kws)}) ("Solutions" OR "Implementation" OR "QA" OR "SRE")'
        if dom_top_kws
        else ind_role_q
    )
    launchers.extend(
        [
            {
                "category": "indeed",
                "board": "Indeed (USA Remote — 7d)",
                "track": "Forward-Deployed, QA Lead & CloudOps",
                "label": "Indeed Remote: FDE, Resident Architect, Integration & QA Lead",
                "query": ind_role_q,
                "notes": "Opens Indeed pre-filtered to Remote roles posted in the last 7 days.",
                "url": _indeed_url(ind_role_q, loc="Remote", days=7),
            },
            {
                "category": "indeed",
                "board": "Indeed (USA Remote — 7d)",
                "track": "Top Passion Domains",
                "label": f"Indeed Remote Passion Search ({', '.join(d.get('name', '') for d in domains[:3])})",
                "query": ind_passion_q,
                "notes": "Combines your top Passion Domain keywords with Solutions, Implementation & QA.",
                "url": _indeed_url(ind_passion_q, loc="Remote", days=7),
            },
        ]
    )

    # ZipRecruiter 1-click saved searches
    zip_fde_q = '"Forward Deployed Engineer" OR "Integration Engineer" OR "Resident Solutions Architect" OR "Partner Solutions"'
    zip_qa_sre_q = '"QA Lead" OR "Quality Engineering Manager" OR "CloudOps" OR "Site Reliability"'
    zip_passion_q = (
        f'({_format_or_terms(dom_top_kws[:4])}) (Solutions OR Implementation OR QA OR Engineer)'
        if dom_top_kws
        else zip_fde_q
    )
    launchers.extend(
        [
            {
                "category": "ziprecruiter",
                "board": "ZipRecruiter (USA Remote — 7d)",
                "track": "Forward-Deployed & Implementation",
                "label": "ZipRecruiter Remote: FDE, Partner Solutions & Implementation",
                "query": zip_fde_q,
                "notes": "Opens ZipRecruiter pre-filtered to Remote roles (last 7 days).",
                "url": _zip_url(zip_fde_q, loc="Remote", days=7),
            },
            {
                "category": "ziprecruiter",
                "board": "ZipRecruiter (USA Remote — 7d)",
                "track": "QA Lead, CloudOps & SRE",
                "label": "ZipRecruiter Remote: QA Lead, QE Manager & CloudOps",
                "query": zip_qa_sre_q,
                "notes": "Opens ZipRecruiter pre-filtered to Remote QA & CloudOps (7d).",
                "url": _zip_url(zip_qa_sre_q, loc="Remote", days=7),
            },
            {
                "category": "ziprecruiter",
                "board": "ZipRecruiter (USA Remote — 7d)",
                "track": "Passion Domain Tech",
                "label": "ZipRecruiter Remote: Passion-Domain Engineering & Implementation",
                "query": zip_passion_q,
                "notes": "Built dynamically from your highest-weight Passion Domains.",
                "url": _zip_url(zip_passion_q, loc="Remote", days=7),
            },
        ]
    )

    # Ladders ($100K+) & Niche Boards
    launchers.extend(
        [
            {
                "category": "niche",
                "board": "Ladders ($100K+ Club)",
                "track": "CloudOps, SRE & Observability",
                "label": "Ladders $100K+ Remote: CloudOps, SRE, Observability & Grafana",
                "query": "CloudOps OR Site Reliability OR Observability OR Grafana",
                "notes": "Opens Ladders ($100K+ verified roles) filtered to Remote + Last 7 Days.",
                "url": "https://www.theladders.com/jobs/searchresults-jobs?keywords=CloudOps%20OR%20Site%20Reliability%20OR%20Observability%20OR%20Grafana&remoteFlags=Remote&daysPublished=7",
            },
            {
                "category": "niche",
                "board": "Ladders ($100K+ Club)",
                "track": "QA Leadership, Release & Director of Tech",
                "label": "Ladders $100K+ Remote: QA Lead, Quality Assurance Manager & Release",
                "query": "QA Lead OR Quality Assurance Manager OR Release Manager OR Director of Technology",
                "notes": "Opens Ladders ($100K+ verified roles) for QA/Release & IT Leadership.",
                "url": "https://www.theladders.com/jobs/searchresults-jobs?keywords=QA%20Lead%20OR%20Quality%20Assurance%20Manager%20OR%20Release%20Manager%20OR%20Director%20of%20Technology&remoteFlags=Remote&daysPublished=7",
            },
            {
                "category": "niche",
                "board": "Ladders ($100K+ Club)",
                "track": "EdTech, SIS & Solutions Leadership",
                "label": "Ladders $100K+ Remote: EdTech, OneRoster, Solutions & Implementation",
                "query": "EdTech OR OneRoster OR PowerSchool OR Solutions Engineering OR Implementation Director",
                "notes": "Opens Ladders ($100K+ verified roles) for EdTech & Enterprise Integration.",
                "url": "https://www.theladders.com/jobs/searchresults-jobs?keywords=EdTech%20OR%20OneRoster%20OR%20PowerSchool%20OR%20Implementation%20Director&remoteFlags=Remote&daysPublished=7",
            },
            {
                "category": "niche",
                "board": "BuiltIn (Remote Tech Jobs)",
                "track": "DevOps, SRE, QA & Engineering (Remote)",
                "label": "BuiltIn Remote Dev, SRE, QA & Engineering Roles",
                "query": "BuiltIn Remote Engineering & Tech Jobs",
                "url": "https://builtin.com/jobs/remote/dev-engineering",
            },
            {
                "category": "niche",
                "board": "USAJobs (Remote Public Sector)",
                "track": "IT, Systems & Conservation",
                "label": "USAJobs Remote: Systems, Cloud, IT & Conservation Roles",
                "query": "Systems OR Cloud OR QA OR IT Specialist",
                "notes": "Public-sector remote tech & conservation technology roles.",
                "url": "https://www.usajobs.gov/Search/Results?k=Systems%20OR%20Cloud%20OR%20QA&rmt=true",
            },
            {
                "category": "niche",
                "board": "HigherEdJobs / EdTech",
                "track": "EdTech & Higher-Ed Systems / Integration",
                "label": "Remote Systems Integration, SIS, Implementation & IT Leadership",
                "query": "Systems Integration, SIS, Implementation & IT Leadership (Remote)",
                "url": "https://www.higheredjobs.com/search/remote.cfm",
            },
        ]
    )

    return launchers


def search_job_boards(custom_query: str = "", track_filter: str = "", include_curated_boards: bool = False) -> dict:
    """
    Search open-market live job boards in parallel, compute the candidate's ATS Fit Score &
    best Resume Track for each listing, and cache the results in `tracker/discovered_jobs.json`.
    By default (`include_curated_boards=False`), searches broad open-market sources only
    (LinkedIn Live, Direct-ATS Lead Radar, HN Who's Hiring, Ladders Gmail Alerts, Himalayas,
    Working Nomads, Remotive, Jobicy, RemoteOK) rather than confining results to specific company boards.
    """
    norm_track = _normalize_track_id(track_filter)
    raw_jobs: List[dict] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futures = [
            pool.submit(_fetch_linkedin_guest_jobs, custom_query, norm_track),
            pool.submit(_fetch_wwr_direct_ats_leads, custom_query),
            pool.submit(_fetch_hn_whoishiring_jobs, custom_query),
            pool.submit(_fetch_gmail_job_alerts, custom_query),
            pool.submit(_fetch_himalayas_jobs, custom_query),
            pool.submit(_fetch_workingnomads_jobs, custom_query),
            pool.submit(_fetch_remotive_jobs, custom_query),
            pool.submit(_fetch_jobicy_jobs, custom_query),
            pool.submit(_fetch_remoteok_jobs, custom_query),
        ]
        if include_curated_boards:
            for b in GREENHOUSE_BOARDS:
                futures.append(pool.submit(_fetch_greenhouse_board, b, custom_query))
            for ab in ASHBY_BOARDS:
                futures.append(pool.submit(_fetch_ashby_board, ab, custom_query))

        for fut in concurrent.futures.as_completed(futures):
            try:
                raw_jobs.extend(fut.result() or [])
            except Exception:
                pass

    raw_jobs = _upgrade_jobs_to_direct_ats(raw_jobs, max_probes=8)

    # Load existing tracked applications to mark already-tracked jobs
    tracker = load_tracker()
    existing_apps = tracker.get("applications", [])
    tracked_urls = {(a.get("job_url") or "").strip().lower() for a in existing_apps if a.get("job_url")}
    tracked_keys = {
        f"{slugify(a.get('company', ''))}::{slugify(a.get('role', ''))}" for a in existing_apps
    }

    scored_jobs: List[dict] = []
    seen_ids = set()
    seen_comp_role: Dict[tuple, int] = {}

    # If scanning by track only (no custom_query), merge with existing cached pool so all 4 tracks stay populated
    if not custom_query and DISCOVERED_CACHE_PATH.exists():
        try:
            prev_data = load_cached_discovered_jobs()
            if not prev_data.get("query"):
                for pj in prev_data.get("jobs", []):
                    src = pj.get("source") or ""
                    if not include_curated_boards and (src.startswith("Greenhouse (") or src.startswith("Ashby (")):
                        continue
                    raw_jobs.append(pj)
        except Exception:
            pass

    for j in raw_jobs:
        jid = j.get("id") or j.get("job_url")
        if not jid or jid in seen_ids:
            continue
        seen_ids.add(jid)

        j["company"] = _clean_company_name(j.get("company") or "")
        dedupe_key = (slugify(j.get("company") or ""), slugify(j.get("role") or ""))

        jd_full = f"{j['role']} {j['company']}\n{j['jd_text']}"
        best_track, resume_md = choose_best_track(j["role"], j["company"], j["jd_text"])

        fit = analyze_fit(jd_full, resume_md)

        j_url = (j.get("job_url") or j.get("url") or "").strip()
        comp_role_key = f"{dedupe_key[0]}::{dedupe_key[1]}"
        already_tracked = (j_url.lower() in tracked_urls) or (comp_role_key in tracked_keys)

        if not _meets_min_salary(j.get("salary_range", ""), j.get("jd_text", ""), min_salary=120000):
            continue

        j["job_url"] = j_url
        j["url"] = j_url
        j["updated_at"] = j.get("updated_at") or j.get("posted_at") or ""
        j["jd_snippet"] = j.get("jd_snippet") or (j.get("jd_text") or "")[:650]
        j["recommended_track"] = best_track
        j["recommended_track_label"] = TRACK_LABELS.get(best_track, best_track)
        j["track_label"] = TRACK_LABELS.get(best_track, best_track)
        j["fit_score"] = fit["fit_score"]
        j["matched_keywords"] = fit["matched_keywords"][:10]
        j["missing_keywords"] = fit["missing_keywords"][:6]
        j["already_tracked"] = already_tracked

        if dedupe_key in seen_comp_role:
            existing_idx = seen_comp_role[dedupe_key]
            existing = scored_jobs[existing_idx]
            new_rank = (j.get("fit_score", 0), bool(j.get("salary_range")), len(j.get("jd_text") or ""))
            old_rank = (existing.get("fit_score", 0), bool(existing.get("salary_range")), len(existing.get("jd_text") or ""))
            if new_rank > old_rank:
                scored_jobs[existing_idx] = j
            continue

        seen_comp_role[dedupe_key] = len(scored_jobs)
        scored_jobs.append(j)

    # Sort by fit_score desc, then matched_keywords count desc, then posted_at desc
    scored_jobs.sort(
        key=lambda x: (x.get("fit_score", 0), len(x.get("matched_keywords", [])), x.get("posted_at", "")),
        reverse=True,
    )

    ts = now_iso()
    payload = {
        "ok": True,
        "searched_at": ts,
        "scanned_at": ts,
        "query": custom_query,
        "track_filter": norm_track,
        "total_found": len(scored_jobs),
        "jobs": scored_jobs[:90],
        "board_launchers": get_curated_board_launchers(),
    }
    DISCOVERED_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    DISCOVERED_CACHE_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def _extract_salary_amounts(salary_range: str, jd_text: str) -> List[int]:
    """Extract annual USD compensation amounts ($30K-$999K) from salary_range and jd_text."""
    text = f"{salary_range or ''}\n{(jd_text or '')[:4000]}"
    amounts: List[int] = []
    for m in re.finditer(r"\$\s*(\d{2,3})(?:,(\d{3}))?\s*([kK])?", text):
        num = int(m.group(1))
        if m.group(2):
            val = num * 1000 + int(m.group(2))
        elif m.group(3):
            val = num * 1000
        else:
            continue
        if 30000 <= val <= 999000:
            amounts.append(val)
    return amounts


def _meets_min_salary(salary_range: str, jd_text: str, min_salary: int = 120000) -> bool:
    """Return False if a posting explicitly lists a max compensation below min_salary."""
    amounts = _extract_salary_amounts(salary_range, jd_text)
    if not amounts:
        return True
    return max(amounts) >= min_salary


def load_cached_discovered_jobs() -> dict:
    if DISCOVERED_CACHE_PATH.exists():
        try:
            data = json.loads(DISCOVERED_CACHE_PATH.read_text(encoding="utf-8"))
            data["board_launchers"] = get_curated_board_launchers()
            if "scanned_at" not in data:
                data["scanned_at"] = data.get("searched_at")
            valid_jobs = []
            seen_comp_role = set()
            for j in data.get("jobs", []):
                src_low = (j.get("source") or "").strip().lower()
                raw_j_url = (j.get("url") or j.get("job_url") or "").strip().lower()
                if (
                    src_low == "we work remotely"
                    or "weworkremotely.com" in raw_j_url
                    or "remoteok.com" in raw_j_url
                    or "hiringcafe.com/job/" in raw_j_url
                ):
                    continue
                j["company"] = _clean_company_name(j.get("company") or "")
                if _is_non_software_industrial_role(j.get("role", ""), j.get("jd_text", "")):
                    continue
                dedupe_key = (slugify(j.get("company") or ""), slugify(j.get("role") or ""))
                if dedupe_key in seen_comp_role:
                    continue
                raw_loc = (j.get("location") or "").strip()
                if raw_loc.lower() == "see posting" and (bool(j.get("is_watchlist")) or src_low.startswith("careers page")):
                    norm_loc = "See Posting"
                else:
                    ok_loc, norm_loc = _is_remote_or_utah(
                        raw_loc,
                        j.get("role", ""),
                        j.get("jd_text", ""),
                        is_remote_flag=False,
                    )
                    if not ok_loc:
                        continue
                j["location"] = norm_loc
                j_url = (j.get("url") or j.get("job_url") or "").strip()
                if not j_url or not j_url.startswith("http"):
                    q = urllib.parse.quote(f"{j.get('company', '')} {j.get('role', '')}".strip())
                    j_url = f"https://www.linkedin.com/jobs/search/?keywords={q}"
                j["url"] = j_url
                effective_min = 100000 if j.get("below_floor_mission_fit") else 120000
                if not _meets_min_salary(j.get("salary_range", ""), j.get("jd_text", ""), min_salary=effective_min):
                    continue

                j["job_url"] = j_url
                j["track_label"] = j.get("track_label") or j.get("recommended_track_label") or j.get("recommended_track") or ""
                j["updated_at"] = j.get("updated_at") or j.get("posted_at") or ""
                j["jd_snippet"] = j.get("jd_snippet") or (j.get("jd_text") or "")[:650]
                seen_comp_role.add(dedupe_key)
                valid_jobs.append(j)
            data["jobs"] = valid_jobs
            data["total_found"] = len(valid_jobs)
            return data
        except Exception:
            pass
    return {
        "ok": True,
        "searched_at": None,
        "scanned_at": None,
        "query": "",
        "track_filter": "",
        "total_found": 0,
        "jobs": [],
        "board_launchers": get_curated_board_launchers(),
    }


def run_github_backup(commit_prefix: str = "Auto-backup") -> dict:
    """
    Check for any uncommitted changes in the repository root,
    commit them, and push to `origin main`. Updates `tracker/sync_state.json`.
    """
    now_dt = datetime.datetime.now(datetime.timezone.utc).astimezone()
    next_dt = now_dt + datetime.timedelta(hours=8)
    ts_str = now_dt.strftime("%Y-%m-%d %H:%M %Z")

    try:
        status_proc = subprocess.run(
            ["git", "-C", str(ROOT_DIR), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        changed_lines = [ln for ln in status_proc.stdout.splitlines() if ln.strip()]

        if not changed_lines:
            # Still verify local commits are pushed to origin/main
            push_proc = subprocess.run(
                ["git", "-C", str(ROOT_DIR), "push", "origin", "main"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            result = {
                "ok": push_proc.returncode == 0,
                "status": "Up to date (0 new file changes — verified remote sync)",
                "changed_files": 0,
                "backed_up_at": now_dt.isoformat(timespec="seconds"),
                "next_backup_at": next_dt.isoformat(timespec="seconds"),
            }
        else:
            subprocess.run(
                ["git", "-C", str(ROOT_DIR), "add", "."],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            commit_msg = f"{commit_prefix}: sync job applications, timelines & reports ({ts_str})"
            commit_proc = subprocess.run(
                ["git", "-C", str(ROOT_DIR), "commit", "-m", commit_msg],
                capture_output=True,
                text=True,
                timeout=90,
            )
            if commit_proc.returncode != 0 and "nothing to commit" not in (commit_proc.stdout + commit_proc.stderr).lower():
                err_detail = (commit_proc.stderr or commit_proc.stdout or "").strip()[:160]
                raise RuntimeError(f"git commit failed (exit {commit_proc.returncode}): {err_detail}")
            push_proc = subprocess.run(
                ["git", "-C", str(ROOT_DIR), "push", "origin", "main"],
                capture_output=True,
                text=True,
                timeout=60,
            )
            result = {
                "ok": push_proc.returncode == 0,
                "status": (
                    f"Committed & pushed {len(changed_lines)} file(s) to GitHub"
                    if push_proc.returncode == 0
                    else f"Committed locally; push error: {push_proc.stderr.strip()[:120]}"
                ),
                "changed_files": len(changed_lines),
                "backed_up_at": now_dt.isoformat(timespec="seconds"),
                "next_backup_at": next_dt.isoformat(timespec="seconds"),
            }
    except Exception as exc:
        result = {
            "ok": False,
            "status": f"Backup error: {exc}",
            "changed_files": 0,
            "backed_up_at": now_dt.isoformat(timespec="seconds"),
            "next_backup_at": next_dt.isoformat(timespec="seconds"),
        }

    state = load_sync_state()
    state["last_github_backup_at"] = result["backed_up_at"]
    state["next_github_backup_at"] = result["next_backup_at"]
    state["last_github_backup_status"] = result["status"]
    save_sync_state(state)
    return result


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Job Discovery & GitHub Backup CLI")
    parser.add_argument("--query", default="", help="Keyword or company to search (e.g. PowerSchool)")
    parser.add_argument("--track", default="", help="Track filter")
    parser.add_argument("--backup", action="store_true", help="Run GitHub backup")
    args = parser.parse_args()

    if args.backup:
        print(json.dumps(run_github_backup(), indent=2))
    else:
        res = search_job_boards(custom_query=args.query, track_filter=args.track)
        print(f"Found {res['total_found']} jobs for query={args.query!r}")
        for j in res["jobs"][:12]:
            print(f"  - [{j['fit_score']}% Fit | {j['source']}] {j['company']} — {j['role']} ({j['location']})")
