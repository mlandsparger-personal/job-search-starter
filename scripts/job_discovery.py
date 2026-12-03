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
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Dict, List, Optional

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
    "observability",
    "grafana",
    "telemetry",
    "devops",
    "platform engineer",
    "infrastructure",
    "quality assurance",
    "qa ",
    "qa,",
    "test automation",
    "release engineer",
    "release manager",
    "solutions engineer",
    "forward deployed",
    "partner solutions",
    "onboarding",
    "implementation",
    "integration",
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


def _has_specific_us_city_state(loc_text: str) -> bool:
    return bool(re.search(r",\s*(?:" + "|".join(_US_STATE_MAP.keys()) + r")\b", loc_text or ""))


REMOTE_PATTERN = re.compile(
    r"\b(remote|work from home|wfh|telecommute|distributed|anywhere in the u\.?s\.?)\b",
    re.IGNORECASE,
)


def _is_remote_or_utah(
    location: str,
    title: str,
    description: str = "",
    is_remote_flag: bool = False,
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

    # 5. If location is a specific non-local US city/state (e.g. "Austin, TX", "San Francisco, CA")
    # and does NOT say Remote in location or title, reject it.
    if _has_specific_us_city_state(loc_clean) and not _matches_configured_local(loc_clean.lower()):
        return False, loc_clean

    # 6. Location is generic ("United States", "USA", "") — require either is_remote_flag
    # or explicit remote confirmation in the JD (and not strictly on-site)
    if is_remote_flag:
        return True, f"Remote ({loc_clean or 'US'})"

    desc_low = (description or "").lower()
    if REMOTE_PATTERN.search(desc_low):
        # Make sure it doesn't say "not a remote position" or "100% on-site"
        if not re.search(r"\b(not a remote|no remote|100% on-?site|must work on-?site|on-?site only)\b", desc_low):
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

    return any(term in t_low for term in RELEVANCE_TERMS)


def _fetch_json(url: str, timeout: int = 12) -> Optional[dict]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) JobSearchCommandCenter/1.0",
            "Accept": "application/json",
        },
    )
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
            ("Forward Deployed Engineer OR Partner Solutions Engineer OR Solutions Architect", "United States", "2"),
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
        is_rem = bool(j.get("isRemote") or str(j.get("workplaceType") or "").lower() == "remote")
        loc = (j.get("location") or ("Remote" if is_rem else "United States")).strip()
        desc = (j.get("descriptionPlain") or _strip_html(j.get("descriptionHtml") or "")).strip()

        ok_loc, norm_loc = _is_remote_or_utah(loc, title, desc, is_remote_flag=is_rem)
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


_WWR_CATEGORY_PREFIXES = {
    "programming",
    "design",
    "devops and sysadmin",
    "customer support",
    "management and finance",
    "product",
    "sales and marketing",
    "full-stack programming",
    "front-end programming",
    "back-end programming",
    "all other remote",
    "other",
}


def _clean_company_name(company: str) -> str:
    """Clean job board suffixes like 'External Website' from scraped company names."""
    cleaned = html.unescape((company or "").strip())
    cleaned = re.sub(r"\s*External\s+Website\s*$", "", cleaned, flags=re.IGNORECASE).strip()
    return re.sub(r"\s{2,}", " ", cleaned)


def _stable_id_hash(value: str) -> int:
    return zlib.crc32((value or "").encode("utf-8")) & 0xFFFFF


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
        desc = _strip_html(j.get("description") or "")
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


def _fetch_weworkremotely_jobs(custom_query: str = "") -> List[dict]:
    """Fetch open-market remote roles from We Work Remotely's public RSS feed."""
    import xml.etree.ElementTree as ET
    req = urllib.request.Request(
        "https://weworkremotely.com/remote-jobs.rss",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        root = ET.fromstring(raw)
    except Exception:
        return []
    results = []
    for item in root.findall("./channel/item")[:80]:
        full_title = html.unescape((item.findtext("title") or "").strip())
        item_cat = html.unescape((item.findtext("category") or "").strip())
        full_title = re.sub(r"^\[[^\]]{2,40}\]\s*", "", full_title).strip()
        if item_cat and full_title.lower().startswith(item_cat.lower() + ":"):
            full_title = full_title[len(item_cat) + 1 :].strip()
        elif full_title.count(":") >= 2:
            first_seg, rest = full_title.split(":", 1)
            if first_seg.strip().lower() in _WWR_CATEGORY_PREFIXES:
                full_title = rest.strip()

        if ":" in full_title:
            company, title = [p.strip() for p in full_title.split(":", 1)]
        else:
            company, title = "Remote Employer", full_title
        company = _clean_company_name(company) or "Remote Employer"
        title = html.unescape(title).strip()

        link = (item.findtext("link") or "").strip()
        desc = _strip_html(item.findtext("description") or "")
        region = (item.findtext("region") or "Remote").strip() or "Remote"
        if not _is_remote_or_utah(region, title):
            continue
        if not _matches_role_relevance(title, desc, custom_query, company):
            continue
        pub = (item.findtext("pubDate") or "")[:16]
        results.append(
            {
                "id": f"wwr-{_stable_id_hash(link or full_title)}",
                "source": "We Work Remotely",
                "company": company,
                "role": title,
                "location": region,
                "job_url": link,
                "url": link,
                "posted_at": pub,
                "updated_at": pub,
                "salary_range": "",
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


def _fetch_ladders_from_gmail(custom_query: str = "") -> List[dict]:
    """
    Note: www.theladders.com sits behind a Cloudflare interactive challenge (HTTP 403)
    for direct server-side HTTP clients. However, Ladders sends daily/weekly job alert
    emails (`@theladders.com`) to Gmail. This function scans Gmail via the Apps Script
    bridge for Ladders job alert emails and extracts any matching job listings!
    """
    profile_path = ROOT_DIR / "master" / "profile.json"
    profile = json.loads(profile_path.read_text(encoding="utf-8")) if profile_path.exists() else {}
    webhook = ((profile.get("google_drive") or {}).get("apps_script_webhook_url") or "").strip()
    if not webhook:
        return []

    q = 'from:theladders.com OR "theladders.com/job-listing" newer_than:30d'
    if custom_query:
        q += f' "{custom_query}"'

    payload = json.dumps({"action": "gmail_search", "query": q, "max_results": 15}).encode("utf-8")
    req = urllib.request.Request(
        webhook,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return []

    messages = data.get("messages") if isinstance(data, dict) else []
    if not isinstance(messages, list):
        return []

    results = []
    seen_urls = set()
    for msg in messages:
        body = (msg.get("body") or msg.get("snippet") or "").strip()
        subj = (msg.get("subject") or "").strip()
        date_str = (msg.get("date") or "")[:10]
        # Extract any theladders.com/job-listing URLs
        urls = re.findall(r"https?://(?:www\.)?theladders\.com/job-listing/[^\s\"'<>]+", body)
        if not urls and "ladders" in (msg.get("from") or "").lower():
            urls = ["https://www.theladders.com/jobs/searchresults-jobs"]

        for u in urls[:5]:
            clean_u = u.split("?")[0]
            if clean_u in seen_urls:
                continue
            seen_urls.add(clean_u)
            title = subj or "Ladders $100K+ Job Alert Match"
            company = "Ladders ($100K+ Alert)"
            if not _matches_role_relevance(title, body, custom_query, company):
                continue
            results.append(
                {
                    "id": f"ladders-gmail-{len(results)+1}-{_stable_id_hash(clean_u)}",
                    "source": "Ladders (via Gmail Alert)",
                    "company": company,
                    "role": title,
                    "location": "Remote / US",
                    "job_url": clean_u,
                    "url": clean_u,
                    "posted_at": date_str,
                    "updated_at": date_str,
                    "salary_range": "$100K+",
                    "jd_text": body[:6000],
                    "jd_snippet": body[:650],
                }
            )
    return results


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

    li_fde_q = '("Forward Deployed Engineer" OR "Partner Solutions" OR "Implementation Lead" OR "Onboarding Lead")'
    li_sre_q = '("CloudOps" OR "Site Reliability" OR "Observability" OR "Grafana" OR "OpenTelemetry")'
    li_qa_q = '("Quality Assurance" OR "QA Lead" OR "Quality Engineering Manager" OR "Playwright" OR "Release Engineer")'
    li_impl_q = '("EdTech" OR "OneRoster" OR "SIS" OR "Solutions Engineer" OR "Systems Integration")'
    li_local_q = '("SRE" OR "CloudOps" OR "QA Lead" OR "Solutions Engineer" OR "Implementation")'

    launchers: List[dict] = [
        {
            "category": "linkedin",
            "board": "LinkedIn Jobs (Past 24h)",
            "track": "Forward-Deployed & Partner Solutions",
            "label": "Remote FDE, Partner Solutions & Implementation Lead",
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
    ind_role_q = '("Forward Deployed" OR "Partner Solutions" OR "Implementation" OR "QA Lead" OR "CloudOps")'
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
                "label": "Indeed Remote: FDE, Partner Solutions, QA Lead & CloudOps",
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
    zip_fde_q = '"Forward Deployed Engineer" OR "Partner Solutions Engineer" OR "Implementation Lead"'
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
    (LinkedIn Live, Ladders Gmail Alerts, Remotive, Jobicy, RemoteOK, We Work Remotely)
    rather than confining results to specific company boards.
    """
    norm_track = _normalize_track_id(track_filter)
    raw_jobs: List[dict] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futures = [
            pool.submit(_fetch_linkedin_guest_jobs, custom_query, norm_track),
            pool.submit(_fetch_ladders_from_gmail, custom_query),
            pool.submit(_fetch_himalayas_jobs, custom_query),
            pool.submit(_fetch_workingnomads_jobs, custom_query),
            pool.submit(_fetch_remotive_jobs, custom_query),
            pool.submit(_fetch_jobicy_jobs, custom_query),
            pool.submit(_fetch_remoteok_jobs, custom_query),
            pool.submit(_fetch_weworkremotely_jobs, custom_query),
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
                j["company"] = _clean_company_name(j.get("company") or "")
                dedupe_key = (slugify(j.get("company") or ""), slugify(j.get("role") or ""))
                if dedupe_key in seen_comp_role:
                    continue
                ok_loc, norm_loc = _is_remote_or_utah(
                    j.get("location", ""),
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
                timeout=15,
                check=True,
            )
            commit_msg = f"{commit_prefix}: sync job applications, timelines & reports ({ts_str})"
            subprocess.run(
                ["git", "-C", str(ROOT_DIR), "commit", "-m", commit_msg],
                capture_output=True,
                text=True,
                timeout=15,
            )
            push_proc = subprocess.run(
                ["git", "-C", str(ROOT_DIR), "push", "origin", "main"],
                capture_output=True,
                text=True,
                timeout=35,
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
