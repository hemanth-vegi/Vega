"""
Multi-Platform Public ATS & Job Discovery Connectors for Vega Career Hub v2.
Fetches real tech internships & fresher roles from zero-auth public ATS feeds:
  - Greenhouse, Lever, Ashby, SmartRecruiters, Workable
plus open developer remote feeds (Remotive, RemoteOK, Arbeitnow).

Features:
  - Bounded concurrent scanning (ThreadPoolExecutor, max_workers=8, 7s timeout)
  - 15-minute in-memory board payload cache (bypassable via force_refresh=True)
  - Hard fault isolation: a single failing/429/timeout board never crashes a scan
  - Live slug validation returning open-job counts
  - Zero login scraping / zero bot submission strictly enforced.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import logging
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from bs4 import BeautifulSoup
import httpx

from career.db import DEFAULT_WATCHLIST_COMPANIES, SUPPORTED_ATS_TYPES, get_watchlist
from career.matcher import NON_TECH_EXCLUSION_REGEX, classify_job_level, classify_job_track
from career.scam_shield import compute_freshness

__all__ = [
    "DEFAULT_WATCHLIST_COMPANIES",
    "SUPPORTED_ATS_TYPES",
    "BOARD_CACHE_TTL_SECONDS",
    "get_watchlist",
    "clear_board_cache",
    "is_india_location",
    "is_worldwide_or_apac_remote",
    "is_india_or_worldwide_remote",
    "classify_location_scope",
    "is_role_relevant",
    "strip_html",
    "parse_greenhouse_payload",
    "parse_lever_payload",
    "parse_ashby_payload",
    "parse_smartrecruiters_payload",
    "parse_workable_payload",
    "parse_arbeitnow_payload",
    "fetch_greenhouse_board",
    "fetch_lever_postings",
    "fetch_ashby_board",
    "fetch_smartrecruiters_board",
    "fetch_workable_board",
    "fetch_remotive_jobs",
    "fetch_remoteok_jobs",
    "fetch_arbeitnow_jobs",
    "fetch_adzuna_india_jobs",
    "validate_ats_slug",
    "is_scan_running",
    "scan_all_feeds",
]

logger = logging.getLogger("vega.career.connectors")

BOARD_CACHE_TTL_SECONDS = 900.0  # 15 minutes
_BOARD_CACHE: Dict[Tuple[str, str], Tuple[float, Any]] = {}
_BOARD_CACHE_LOCK = threading.Lock()


def clear_board_cache() -> None:
    """Clears the in-memory raw ATS board payload cache."""
    with _BOARD_CACHE_LOCK:
        _BOARD_CACHE.clear()


def _cache_get(ats_type: str, slug: str) -> Tuple[bool, Any]:
    key = (ats_type.lower(), slug.lower())
    now = time.monotonic()
    with _BOARD_CACHE_LOCK:
        entry = _BOARD_CACHE.get(key)
        if not entry:
            return False, None
        ts, payload = entry
        if now - ts > BOARD_CACHE_TTL_SECONDS:
            _BOARD_CACHE.pop(key, None)
            return False, None
        return True, payload


def _cache_set(ats_type: str, slug: str, payload: Any) -> None:
    key = (ats_type.lower(), slug.lower())
    with _BOARD_CACHE_LOCK:
        _BOARD_CACHE[key] = (time.monotonic(), payload)


INDIA_LOCATION_REGEX = re.compile(
    r"\b(india|bengaluru|bangalore|hyderabad|chennai|pune|mumbai|delhi|ncr|noida|gurugram|gurgaon|"
    r"kolkata|ahmedabad|kochi|coimbatore|jaipur|indore|visakhapatnam|vizag|pan[- ]?india)\b",
    re.IGNORECASE,
)
WORLDWIDE_REMOTE_INDICATOR_REGEX = re.compile(
    r"\b(worldwide|global remote|anywhere|remote\s*-\s*global|apac|asia[\s-]?pacific)\b",
    re.IGNORECASE,
)
NON_INDIA_REGION_RESTRICTION_REGEX = re.compile(
    r"\b(us|u\.s\.|usa|united states|uk|u\.k\.|united kingdom|london|france|paris|germany|berlin|munich|"
    r"bavaria|estonia|ireland|canada|emea|americas|europe|switzerland|zurich|zürich|singapore|japan|"
    r"tokyo|china|beijing|taiwan|taipei|san francisco|new york|austin|seattle|boston|denver|palo alto|washington)\b",
    re.IGNORECASE,
)

COUNTRY_CODE_NAMES = {
    "in": "India",
    "ind": "India",
    "us": "United States",
    "usa": "United States",
    "gb": "United Kingdom",
    "uk": "United Kingdom",
    "de": "Germany",
    "fr": "France",
    "sg": "Singapore",
    "ca": "Canada",
    "au": "Australia",
    "jp": "Japan",
    "nl": "Netherlands",
    "ie": "Ireland",
}


def _extract_location_and_role(job_or_location: Any) -> Tuple[str, str]:
    if isinstance(job_or_location, dict):
        loc = str(job_or_location.get("location") or "").strip().lower()
        role = str(job_or_location.get("role") or job_or_location.get("title") or "").strip().lower()
        return loc, role
    return str(job_or_location or "").strip().lower(), ""


def is_india_location(job_or_location: Any) -> bool:
    """Returns True when the posting location/title targets India or an Indian tech hub."""
    loc, role = _extract_location_and_role(job_or_location)
    combined = f"{loc} {role}".strip()
    if not combined:
        return False
    return bool(INDIA_LOCATION_REGEX.search(combined))


def is_worldwide_or_apac_remote(job_or_location: Any) -> bool:
    """Returns True for unrestricted Worldwide/APAC remote roles (excluding US/EMEA/Americas-only restrictions)."""
    loc, role = _extract_location_and_role(job_or_location)
    combined = f"{loc} {role}".strip()
    if not combined or not WORLDWIDE_REMOTE_INDICATOR_REGEX.search(combined):
        return False
    if INDIA_LOCATION_REGEX.search(combined):
        return True
    if NON_INDIA_REGION_RESTRICTION_REGEX.search(loc) or NON_INDIA_REGION_RESTRICTION_REGEX.search(role):
        return False
    return True


def is_india_or_worldwide_remote(job_or_location: Any) -> bool:
    """Returns True when a posting is India-based or unrestricted Worldwide/APAC remote."""
    return is_india_location(job_or_location) or is_worldwide_or_apac_remote(job_or_location)


def classify_location_scope(job_or_location: Any) -> str:
    """Classifies a posting as 'india', 'worldwide_remote', or 'other'."""
    if is_india_location(job_or_location):
        return "india"
    if is_worldwide_or_apac_remote(job_or_location):
        return "worldwide_remote"
    return "other"


HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) VegaCareerScanner/2.3",
    "Accept": "application/json, text/plain, */*",
}

RELEVANT_KEYWORDS = [
    "intern", "internship", "fresher", "junior", "graduate", "new grad",
    "devops", "cloud", "python", "sde", "swe", "software engineer", "software developer",
    "automation", "linux", "systems", "associate", "developer", "backend", "full stack",
    "fullstack", "sre", "platform", "entry", "sdet", "qa", "demo engineer", "ai", "llm",
]


def is_role_relevant(title: str, location_or_text: str = "", department: str = "") -> bool:
    """
    Checks whether a posting matches target tech/entry tracks while hard-excluding
    non-tech noise (HR, Talent Acquisition, Internal Audit, Sales, Marketing, Legal,
    Finance, Customer Support, Program/Operations Managers) and senior/management roles.
    """
    t = (title or "").strip()
    if not t:
        return False
    t_lower = t.lower()
    dept_lower = (department or "").strip().lower()
    extra = (location_or_text or "").lower()

    # Hard-exclude non-tech titles immediately (even if they contain "Intern" or "IT")
    if NON_TECH_EXCLUSION_REGEX.search(t):
        return False
    if dept_lower and NON_TECH_EXCLUSION_REGEX.search(dept_lower):
        if not re.search(r"\b(devops|cloud|sre|software\s+engineer|sde|swe|backend|python|developer)\b", t_lower):
            return False

    # Exclude explicit senior / staff / principal / manager / director / vp / architect / lead titles
    is_senior = bool(re.search(
        r"\b(senior|sr\.?|principal|staff|director|vp|vice\s+president|head\s+of|architect|manager|lead)\b",
        t_lower,
    ))
    if is_senior:
        return False

    combined = f"{t_lower} {dept_lower} {extra}"
    return any(k in combined for k in RELEVANT_KEYWORDS)


def strip_html(html_str: str) -> str:
    """Helper to convert HTML job description into plain text."""
    if not html_str:
        return ""
    try:
        soup = BeautifulSoup(html_str, "html.parser")
        return soup.get_text(separator="\n").strip()
    except Exception as exc:
        logger.debug(f"strip_html parser fallback triggered: {exc}")
        return re.sub(r"<[^>]+>", " ", html_str).strip()


def _epoch_ms_to_iso(value: Any) -> Optional[str]:
    """Converts millisecond (or second) epoch timestamps into ISO-8601 UTC strings."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        if not re.fullmatch(r"\d+(\.\d+)?", stripped):
            return stripped
        value = float(stripped)
    try:
        ts = float(value)
        if ts <= 0:
            return None
        if ts > 1e11:
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def _finalize_job(job: Dict[str, Any]) -> Dict[str, Any]:
    """Attaches normalized track, level, and freshness metadata."""
    track = classify_job_track(
        job.get("role", ""),
        department=job.get("department", ""),
        raw_text=job.get("raw_text", ""),
    )
    level = classify_job_level(
        job.get("role", ""),
        employment_type=job.get("employment_type", ""),
        raw_text=job.get("raw_text", ""),
    )
    fresh = compute_freshness(job.get("posted_at"))
    job["track"] = track
    job["level"] = level
    job["freshness"] = fresh["freshness"]
    job["age_days"] = fresh["age_days"]
    job["freshness_label"] = fresh["freshness_label"]
    job["is_stale"] = fresh["is_stale"]
    return job


# ─────────────────────────────────────────────────────────────────────────────
# Greenhouse
# ─────────────────────────────────────────────────────────────────────────────
def _extract_greenhouse_location(rj: Dict[str, Any]) -> str:
    """Extracts location checking location.name, offices, and metadata for India hubs."""
    parts: List[str] = []
    loc_obj = rj.get("location")
    primary = ""
    if isinstance(loc_obj, dict):
        primary = str(loc_obj.get("name") or "").strip()
    elif isinstance(loc_obj, str):
        primary = loc_obj.strip()
    if primary:
        parts.append(primary)

    offices = rj.get("offices") or []
    if isinstance(offices, list):
        for off in offices:
            if isinstance(off, dict):
                off_name = str(off.get("name") or "").strip()
                if off_name and off_name not in parts:
                    parts.append(off_name)
                off_loc = str(off.get("location") or "").strip()
                if off_loc and off_loc not in parts:
                    parts.append(off_loc)

    metadata = rj.get("metadata") or []
    if isinstance(metadata, list):
        for md in metadata:
            if not isinstance(md, dict):
                continue
            md_name = str(md.get("name") or "").lower()
            if any(k in md_name for k in ("location", "office", "city", "country", "region", "hub")):
                val = md.get("value")
                if isinstance(val, list):
                    for v in val:
                        vs = str(v or "").strip()
                        if vs and vs not in parts:
                            parts.append(vs)
                elif val is not None:
                    vs = str(val).strip()
                    if vs and vs not in parts:
                        parts.append(vs)

    if not parts:
        return "Remote / Various"
    # Keep primary prominent; append any India/APAC hub discovered in offices/metadata
    india_hits = [p for p in parts[1:] if INDIA_LOCATION_REGEX.search(p) or WORLDWIDE_REMOTE_INDICATOR_REGEX.search(p)]
    if india_hits and not (INDIA_LOCATION_REGEX.search(parts[0]) or WORLDWIDE_REMOTE_INDICATOR_REGEX.search(parts[0])):
        return f"{parts[0]} ({india_hits[0]})"
    if not INDIA_LOCATION_REGEX.search(parts[0]) and len(parts) > 1 and india_hits:
        return " | ".join(dict.fromkeys([parts[0]] + india_hits[:2]))
    return parts[0]


def parse_greenhouse_payload(data: Dict[str, Any], board_slug: str, company_name: str) -> List[Dict[str, Any]]:
    """Parses raw Greenhouse board JSON into standardized job dicts."""
    jobs: List[Dict[str, Any]] = []
    if not isinstance(data, dict):
        return jobs
    raw_jobs = data.get("jobs", [])
    if not isinstance(raw_jobs, list):
        return jobs

    for rj in raw_jobs:
        if not isinstance(rj, dict):
            continue
        title = (rj.get("title") or "").strip()
        location = _extract_greenhouse_location(rj)
        depts = rj.get("departments") or []
        dept_names = [str(d.get("name", "")).strip() for d in depts if isinstance(d, dict) and d.get("name")]
        department = ", ".join(dept_names)

        if not is_role_relevant(title, location, department=department):
            continue

        apply_url = rj.get("absolute_url") or f"https://boards.greenhouse.io/{board_slug}/jobs/{rj.get('id')}"
        clean_jd = strip_html(rj.get("content", ""))
        posted_at = rj.get("updated_at") or rj.get("first_published") or None

        jobs.append(_finalize_job({
            "source": f"Greenhouse ({company_name})",
            "company": company_name,
            "role": title,
            "location": location,
            "department": department,
            "url": apply_url,
            "posted_at": posted_at,
            "raw_text": clean_jd[:15000],
        }))
    return jobs


def _fetch_json_cached(
    ats_type: str,
    slug: str,
    url: str,
    timeout: float = 7.0,
    force_refresh: bool = False,
) -> Tuple[Optional[Any], bool]:
    """Fetches JSON with 15-min in-memory cache. Returns (payload_or_None, was_cache_hit)."""
    if not force_refresh:
        hit, cached = _cache_get(ats_type, slug)
        if hit:
            return cached, True

    with httpx.Client(headers=HEADERS, timeout=timeout, follow_redirects=True) as client:
        resp = client.get(url)
        if resp.status_code != 200:
            return None, False
        data = resp.json()
        _cache_set(ats_type, slug, data)
        return data, False


def fetch_greenhouse_board(
    board_slug: str,
    company_name: str,
    timeout: float = 7.0,
    force_refresh: bool = False,
) -> List[Dict[str, Any]]:
    """Fetches public postings from Greenhouse: https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true."""
    url = f"https://boards-api.greenhouse.io/v1/boards/{board_slug}/jobs?content=true"
    try:
        data, _hit = _fetch_json_cached("greenhouse", board_slug, url, timeout=timeout, force_refresh=force_refresh)
        if not data:
            return []
        return parse_greenhouse_payload(data, board_slug, company_name)
    except Exception as exc:
        logger.debug(f"Greenhouse fetch error for {company_name}: {exc}")
        return []


# ─────────────────────────────────────────────────────────────────────────────
# Lever
# ─────────────────────────────────────────────────────────────────────────────
def parse_lever_payload(raw_jobs: Any, board_slug: str, company_name: str) -> List[Dict[str, Any]]:
    """Parses raw Lever postings JSON array into standardized job dicts (converting ms timestamps)."""
    jobs: List[Dict[str, Any]] = []
    if not isinstance(raw_jobs, list):
        return jobs

    for rj in raw_jobs:
        if not isinstance(rj, dict):
            continue
        title = (rj.get("text") or "").strip()
        categories = rj.get("categories") if isinstance(rj.get("categories"), dict) else {}
        primary_loc = str(categories.get("location") or "").strip()
        all_locs = categories.get("allLocations") if isinstance(categories.get("allLocations"), list) else []
        location = primary_loc or (str(all_locs[0]) if all_locs else "Remote / Various")
        if all_locs and not INDIA_LOCATION_REGEX.search(location):
            india_alt = [str(l) for l in all_locs if INDIA_LOCATION_REGEX.search(str(l))]
            if india_alt:
                location = f"{location} ({india_alt[0]})"

        department = str(categories.get("department") or categories.get("team") or "").strip()
        commitment = str(categories.get("commitment") or "").strip()

        if not is_role_relevant(title, location, department=department):
            continue

        apply_url = rj.get("hostedUrl") or rj.get("applyUrl") or f"https://jobs.lever.co/{board_slug}"
        description = rj.get("descriptionPlain") or strip_html(rj.get("description", ""))
        posted_at = _epoch_ms_to_iso(rj.get("createdAt"))

        jobs.append(_finalize_job({
            "source": f"Lever ({company_name})",
            "company": company_name,
            "role": title,
            "location": location,
            "department": department,
            "employment_type": commitment,
            "url": apply_url,
            "posted_at": posted_at,
            "raw_text": description[:15000],
        }))
    return jobs


def fetch_lever_postings(
    board_slug: str,
    company_name: str,
    timeout: float = 7.0,
    force_refresh: bool = False,
) -> List[Dict[str, Any]]:
    """Fetches public postings from Lever: https://api.lever.co/v0/postings/{slug}?mode=json."""
    url = f"https://api.lever.co/v0/postings/{board_slug}?mode=json"
    try:
        data, _hit = _fetch_json_cached("lever", board_slug, url, timeout=timeout, force_refresh=force_refresh)
        if not data:
            return []
        return parse_lever_payload(data, board_slug, company_name)
    except Exception as e:
        logger.warning(f"Lever fetch error for {company_name} ({board_slug}): {e}")
        return []


# ─────────────────────────────────────────────────────────────────────────────
# Ashby
# ─────────────────────────────────────────────────────────────────────────────
def parse_ashby_payload(data: Dict[str, Any], board_slug: str, company_name: str) -> List[Dict[str, Any]]:
    """
    Parses raw Ashby JSON response into standardized job objects.
    Skips unlisted postings (isListed is False) and reads publishedAt.
    """
    jobs: List[Dict[str, Any]] = []
    if not isinstance(data, dict):
        return jobs
    raw_jobs = data.get("jobs", [])
    if not isinstance(raw_jobs, list):
        return jobs

    for rj in raw_jobs:
        if not isinstance(rj, dict):
            continue
        # Strictly skip unlisted postings
        if rj.get("isListed") is False:
            continue

        title = (rj.get("title") or "").strip()
        loc = rj.get("location")
        if not loc:
            addr = rj.get("address", {})
            if isinstance(addr, dict):
                loc = addr.get("postalAddress", {}).get("addressLocality")
        if not loc:
            loc = "Remote" if rj.get("isRemote") else "Various"

        # Check secondaryLocations for India hubs
        sec_locs = rj.get("secondaryLocations") or []
        if isinstance(sec_locs, list) and not INDIA_LOCATION_REGEX.search(str(loc)):
            for sl in sec_locs:
                sl_name = sl.get("location", "") if isinstance(sl, dict) else str(sl)
                if sl_name and INDIA_LOCATION_REGEX.search(sl_name):
                    loc = f"{loc} ({sl_name})"
                    break

        department = str(rj.get("department") or rj.get("team") or "").strip()
        if not is_role_relevant(title, str(loc), department=department):
            continue

        apply_url = rj.get("applyUrl") or rj.get("jobUrl") or f"https://jobs.ashbyhq.com/{board_slug}/{rj.get('id', '')}"
        description = rj.get("descriptionPlain") or strip_html(rj.get("descriptionHtml", ""))
        emp_type = str(rj.get("employmentType") or "").strip()
        is_remote = bool(rj.get("isRemote") or (rj.get("workplaceType") or "").lower() == "remote")
        posted_at = rj.get("publishedAt") or None

        jobs.append(_finalize_job({
            "source": f"Ashby ({company_name})",
            "company": company_name,
            "role": title,
            "location": str(loc),
            "department": department,
            "url": apply_url,
            "posted_at": posted_at,
            "raw_text": description[:15000],
            "employment_type": emp_type,
            "is_remote": is_remote,
        }))
    return jobs


def fetch_ashby_board(
    board_slug: str,
    company_name: str,
    timeout: float = 7.0,
    force_refresh: bool = False,
) -> List[Dict[str, Any]]:
    """Fetches public postings from Ashby: https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true."""
    url = f"https://api.ashbyhq.com/posting-api/job-board/{board_slug}?includeCompensation=true"
    try:
        data, _hit = _fetch_json_cached("ashby", board_slug, url, timeout=timeout, force_refresh=force_refresh)
        if not data:
            return []
        return parse_ashby_payload(data, board_slug, company_name)
    except Exception as e:
        logger.warning(f"Ashby fetch error for {company_name} ({board_slug}): {e}")
        return []


# ─────────────────────────────────────────────────────────────────────────────
# SmartRecruiters (NEW — Zero Auth Public JSON API)
# ─────────────────────────────────────────────────────────────────────────────
def _sr_label(obj: Any) -> str:
    if isinstance(obj, dict):
        return str(obj.get("label") or obj.get("name") or obj.get("id") or "").strip()
    return str(obj or "").strip()


def parse_smartrecruiters_payload(data: Dict[str, Any], board_slug: str, company_name: str) -> List[Dict[str, Any]]:
    """
    Parses SmartRecruiters public JSON response:
    GET https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset=0
    Returns [] cleanly when totalFound == 0 (unknown slugs return HTTP 200 with totalFound=0).
    """
    jobs: List[Dict[str, Any]] = []
    if not isinstance(data, dict):
        return jobs
    total_found = data.get("totalFound", 0)
    if not isinstance(total_found, (int, float)) or total_found <= 0:
        return jobs
    content = data.get("content", [])
    if not isinstance(content, list):
        return jobs

    for rj in content:
        if not isinstance(rj, dict):
            continue
        title = (rj.get("name") or rj.get("title") or "").strip()
        if not title:
            continue

        loc_obj = rj.get("location") if isinstance(rj.get("location"), dict) else {}
        city = str(loc_obj.get("city") or "").strip()
        region = str(loc_obj.get("region") or "").strip()
        country_raw = str(loc_obj.get("country") or "").strip()
        country = COUNTRY_CODE_NAMES.get(country_raw.lower(), country_raw.upper() if len(country_raw) == 2 else country_raw)
        is_remote = bool(loc_obj.get("remote", False))

        loc_parts = [p for p in (city, country) if p]
        if not loc_parts and region:
            loc_parts.append(region)
        location = ", ".join(loc_parts) if loc_parts else ("Remote" if is_remote else "Various")
        if is_remote and "remote" not in location.lower():
            location = f"Remote - {location}" if location != "Various" else "Remote"

        department = _sr_label(rj.get("department"))
        exp_level = _sr_label(rj.get("experienceLevel"))
        emp_type = _sr_label(rj.get("typeOfEmployment"))

        if not is_role_relevant(title, location, department=department):
            continue

        posting_id = str(rj.get("id") or "").strip()
        apply_url = (
            f"https://jobs.smartrecruiters.com/{board_slug}/{posting_id}"
            if posting_id
            else f"https://jobs.smartrecruiters.com/{board_slug}"
        )
        released_date = rj.get("releasedDate") or None

        summary_parts = [title]
        if department:
            summary_parts.append(f"Department: {department}")
        if exp_level:
            summary_parts.append(f"Experience Level: {exp_level}")
        if emp_type:
            summary_parts.append(f"Employment Type: {emp_type}")
        if location:
            summary_parts.append(f"Location: {location}")
        snippet = rj.get("jobAd", {}).get("sections", {}).get("jobDescription", {}).get("text", "") if isinstance(rj.get("jobAd"), dict) else ""
        if snippet:
            summary_parts.append(strip_html(snippet))

        jobs.append(_finalize_job({
            "source": f"SmartRecruiters ({company_name})",
            "company": company_name,
            "role": title,
            "location": location,
            "department": department,
            "experience_level": exp_level,
            "employment_type": emp_type,
            "is_remote": is_remote,
            "url": apply_url,
            "posted_at": released_date,
            "raw_text": "\n".join(summary_parts)[:15000],
        }))
    return jobs


def fetch_smartrecruiters_board(
    board_slug: str,
    company_name: str,
    timeout: float = 7.0,
    force_refresh: bool = False,
) -> List[Dict[str, Any]]:
    """Fetches public postings from SmartRecruiters: https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset=0."""
    url = f"https://api.smartrecruiters.com/v1/companies/{board_slug}/postings?limit=100&offset=0"
    try:
        data, _hit = _fetch_json_cached("smartrecruiters", board_slug, url, timeout=timeout, force_refresh=force_refresh)
        if not data:
            return []
        return parse_smartrecruiters_payload(data, board_slug, company_name)
    except Exception as exc:
        logger.debug(f"SmartRecruiters fetch error for {company_name} ({board_slug}): {exc}")
        return []


# ─────────────────────────────────────────────────────────────────────────────
# Workable (NEW — Zero Auth Public JSON API)
# ─────────────────────────────────────────────────────────────────────────────
def parse_workable_payload(data: Dict[str, Any], board_slug: str, company_name: str) -> List[Dict[str, Any]]:
    """
    Parses Workable public widget JSON:
    GET https://apply.workable.com/api/v1/widget/accounts/{slug}
    """
    jobs: List[Dict[str, Any]] = []
    if not isinstance(data, dict):
        return jobs
    raw_jobs = data.get("jobs", [])
    if not isinstance(raw_jobs, list):
        return jobs

    for rj in raw_jobs:
        if not isinstance(rj, dict):
            continue
        title = (rj.get("title") or "").strip()
        if not title:
            continue

        city = str(rj.get("city") or "").strip()
        state = str(rj.get("state") or "").strip()
        country = str(rj.get("country") or "").strip()
        country = COUNTRY_CODE_NAMES.get(country.lower(), country)
        is_remote = bool(rj.get("telecommuting", False))

        loc_parts = [p for p in (city, state, country) if p]
        location = ", ".join(loc_parts) if loc_parts else ("Remote" if is_remote else "Various")
        if is_remote and "remote" not in location.lower():
            location = f"Remote - {location}" if location != "Various" else "Remote"

        department = str(rj.get("department") or "").strip()
        emp_type = str(rj.get("employment_type") or "").strip()

        if not is_role_relevant(title, location, department=department):
            continue

        apply_url = (
            rj.get("application_url")
            or rj.get("url")
            or rj.get("shortlink")
            or f"https://apply.workable.com/{board_slug}/"
        )
        published_on = rj.get("published_on") or None

        summary_parts = [title]
        if department:
            summary_parts.append(f"Department: {department}")
        if emp_type:
            summary_parts.append(f"Employment Type: {emp_type}")
        if location:
            summary_parts.append(f"Location: {location}")
        desc = rj.get("description") or ""
        if desc:
            summary_parts.append(strip_html(desc))

        jobs.append(_finalize_job({
            "source": f"Workable ({company_name})",
            "company": company_name,
            "role": title,
            "location": location,
            "department": department,
            "employment_type": emp_type,
            "is_remote": is_remote,
            "url": apply_url,
            "posted_at": published_on,
            "raw_text": "\n".join(summary_parts)[:15000],
        }))
    return jobs


def fetch_workable_board(
    board_slug: str,
    company_name: str,
    timeout: float = 7.0,
    force_refresh: bool = False,
) -> List[Dict[str, Any]]:
    """Fetches public postings from Workable: https://apply.workable.com/api/v1/widget/accounts/{slug}."""
    url = f"https://apply.workable.com/api/v1/widget/accounts/{board_slug}"
    try:
        data, _hit = _fetch_json_cached("workable", board_slug, url, timeout=timeout, force_refresh=force_refresh)
        if not data:
            return []
        return parse_workable_payload(data, board_slug, company_name)
    except Exception as exc:
        logger.debug(f"Workable fetch error for {company_name} ({board_slug}): {exc}")
        return []


# ─────────────────────────────────────────────────────────────────────────────
# Live Slug Validator (for Manage ATS Watchlist UI)
# ─────────────────────────────────────────────────────────────────────────────
def validate_ats_slug(ats_type: str, board_slug: str, timeout: float = 7.0) -> Dict[str, Any]:
    """Probes a public ATS slug and returns open-job & India-job counts."""
    ats = (ats_type or "").strip().lower()
    slug = (board_slug or "").strip()
    if ats not in SUPPORTED_ATS_TYPES:
        return {"ok": False, "ats_type": ats, "board_slug": slug, "open_jobs": 0, "india_jobs": 0, "error": f"Unsupported ATS type '{ats}'."}
    if not slug or not re.fullmatch(r"[A-Za-z0-9._-]+", slug):
        return {"ok": False, "ats_type": ats, "board_slug": slug, "open_jobs": 0, "india_jobs": 0, "error": "Invalid board slug format."}

    url_map = {
        "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
        "lever": f"https://api.lever.co/v0/postings/{slug}?mode=json",
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
        "smartrecruiters": f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset=0",
        "workable": f"https://apply.workable.com/api/v1/widget/accounts/{slug}",
    }
    try:
        with httpx.Client(headers=HEADERS, timeout=timeout, follow_redirects=True) as client:
            resp = client.get(url_map[ats])
            if resp.status_code != 200:
                return {"ok": False, "ats_type": ats, "board_slug": slug, "open_jobs": 0, "india_jobs": 0, "error": f"HTTP {resp.status_code} from {ats}."}
            data = resp.json()

        open_jobs = 0
        sample_roles: List[str] = []
        india_count = 0

        if ats == "greenhouse" and isinstance(data, dict):
            raw = data.get("jobs", []) if isinstance(data.get("jobs"), list) else []
            open_jobs = len(raw)
            sample_roles = [str(j.get("title", "")) for j in raw[:3] if isinstance(j, dict)]
            india_count = sum(1 for j in raw if isinstance(j, dict) and is_india_or_worldwide_remote({"location": _extract_greenhouse_location(j), "role": j.get("title", "")}))
        elif ats == "lever" and isinstance(data, list):
            open_jobs = len(data)
            sample_roles = [str(j.get("text", "")) for j in data[:3] if isinstance(j, dict)]
            india_count = sum(1 for j in data if isinstance(j, dict) and is_india_or_worldwide_remote({"location": (j.get("categories") or {}).get("location", ""), "role": j.get("text", "")}))
        elif ats == "ashby" and isinstance(data, dict):
            raw = [j for j in (data.get("jobs") or []) if isinstance(j, dict) and j.get("isListed") is not False]
            open_jobs = len(raw)
            sample_roles = [str(j.get("title", "")) for j in raw[:3]]
            india_count = sum(1 for j in raw if is_india_or_worldwide_remote({"location": j.get("location") or "", "role": j.get("title", "")}))
        elif ats == "smartrecruiters" and isinstance(data, dict):
            open_jobs = int(data.get("totalFound", 0) or 0)
            raw = data.get("content", []) if isinstance(data.get("content"), list) else []
            sample_roles = [str(j.get("name", "")) for j in raw[:3] if isinstance(j, dict)]
            india_count = sum(
                1 for j in raw
                if isinstance(j, dict) and is_india_or_worldwide_remote({
                    "location": f"{(j.get('location') or {}).get('city', '')} {COUNTRY_CODE_NAMES.get(str((j.get('location') or {}).get('country', '')).lower(), '')}",
                    "role": j.get("name", ""),
                })
            )
        elif ats == "workable" and isinstance(data, dict):
            raw = data.get("jobs", []) if isinstance(data.get("jobs"), list) else []
            open_jobs = len(raw)
            sample_roles = [str(j.get("title", "")) for j in raw[:3] if isinstance(j, dict)]
            india_count = sum(1 for j in raw if isinstance(j, dict) and is_india_or_worldwide_remote({"location": f"{j.get('city', '')} {j.get('country', '')}", "role": j.get("title", "")}))

        if open_jobs == 0:
            return {"ok": False, "ats_type": ats, "board_slug": slug, "open_jobs": 0, "india_jobs": 0, "error": "Board reachable but has 0 open postings."}

        return {
            "ok": True,
            "ats_type": ats,
            "board_slug": slug,
            "open_jobs": open_jobs,
            "india_jobs": india_count,
            "sample_roles": sample_roles,
        }
    except Exception as exc:
        return {"ok": False, "ats_type": ats, "board_slug": slug, "open_jobs": 0, "india_jobs": 0, "error": str(exc)}


# ─────────────────────────────────────────────────────────────────────────────
# Open Developer Remote Feeds
# ─────────────────────────────────────────────────────────────────────────────
def fetch_remotive_jobs(timeout: float = 7.0) -> List[Dict[str, Any]]:
    """Fetches public remote developer and DevOps roles from Remotive API."""
    url = "https://remotive.com/api/remote-jobs?category=devops-sysadmin&limit=20"
    jobs: List[Dict[str, Any]] = []
    try:
        with httpx.Client(headers=HEADERS, timeout=timeout) as client:
            resp = client.get(url)
            if resp.status_code != 200:
                return []
            data = resp.json()
            for rj in data.get("jobs", []):
                title = rj.get("title", "")
                loc = rj.get("candidate_required_location") or "Remote"
                if is_role_relevant(title, loc):
                    company = rj.get("company_name", "Tech Company")
                    desc = strip_html(rj.get("description", ""))
                    jobs.append(_finalize_job({
                        "source": "Remotive (DevOps)",
                        "company": company,
                        "role": title,
                        "location": loc,
                        "url": rj.get("url", ""),
                        "posted_at": rj.get("publication_date") or None,
                        "raw_text": desc[:15000],
                    }))
    except Exception as e:
        logger.warning(f"Remotive fetch error: {e}")
    return jobs


def fetch_remoteok_jobs(timeout: float = 7.0) -> List[Dict[str, Any]]:
    """Fetches open remote jobs from RemoteOK API."""
    url = "https://remoteok.com/api?tag=devops"
    jobs: List[Dict[str, Any]] = []
    try:
        with httpx.Client(headers=HEADERS, timeout=timeout) as client:
            resp = client.get(url)
            if resp.status_code != 200:
                return []
            data = resp.json()
            if not isinstance(data, list):
                return []
            for rj in data:
                if not isinstance(rj, dict) or not rj.get("position"):
                    continue
                title = rj.get("position", "")
                loc = rj.get("location") or "Remote"
                if is_role_relevant(title, loc):
                    company = rj.get("company", "Tech Company")
                    desc = strip_html(rj.get("description", ""))
                    jobs.append(_finalize_job({
                        "source": "RemoteOK (DevOps)",
                        "company": company,
                        "role": title,
                        "location": loc,
                        "url": rj.get("url") or f"https://remoteok.com/remote-jobs/{rj.get('id', '')}",
                        "posted_at": rj.get("date") or _epoch_ms_to_iso(rj.get("epoch")),
                        "raw_text": desc[:15000],
                    }))
    except Exception as e:
        logger.warning(f"RemoteOK fetch error: {e}")
    return jobs


def parse_arbeitnow_payload(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parses raw Arbeitnow JSON response into standardized job objects."""
    jobs: List[Dict[str, Any]] = []
    if not isinstance(data, dict):
        return jobs
    items = data.get("data", [])
    if not isinstance(items, list):
        return jobs

    for rj in items:
        if not isinstance(rj, dict):
            continue
        title = (rj.get("title") or "").strip()
        if not title:
            continue

        tags = rj.get("tags") or []
        tags_str = " ".join(tags) if isinstance(tags, list) else str(tags)
        loc = rj.get("location") or ("Remote" if rj.get("remote") else "Worldwide")

        check_text = f"{title} {tags_str}"
        if not is_role_relevant(title, check_text):
            continue

        company = rj.get("company_name") or "Tech Company"
        clean_desc = strip_html(rj.get("description", ""))
        is_remote = bool(rj.get("remote", False))
        created_at = rj.get("created_at")

        jobs.append(_finalize_job({
            "source": f"Arbeitnow ({company})",
            "company": company,
            "role": title,
            "location": str(loc),
            "is_remote": is_remote,
            "url": rj.get("url", ""),
            "raw_text": clean_desc[:15000],
            "tags": tags if isinstance(tags, list) else [],
            "created_at": created_at,
            "posted_at": _epoch_ms_to_iso(created_at),
        }))
    return jobs


def fetch_arbeitnow_jobs(timeout: float = 7.0) -> List[Dict[str, Any]]:
    """Fetches open tech/DevOps/remote jobs from Arbeitnow public API (Zero Auth)."""
    url = "https://www.arbeitnow.com/api/job-board-api"
    try:
        with httpx.Client(headers=HEADERS, timeout=timeout) as client:
            resp = client.get(url)
            if resp.status_code != 200:
                logger.warning(f"Arbeitnow returned HTTP {resp.status_code}")
                return []
            return parse_arbeitnow_payload(resp.json())
    except Exception as exc:
        logger.warning(f"Arbeitnow fetch error: {exc}")
        return []


def fetch_adzuna_india_jobs(query: str = "DevOps intern", location: str = "India", timeout: float = 8.0) -> Dict[str, Any]:
    """
    Queries Adzuna API (defaults to India / `in` via ADZUNA_COUNTRY):
    https://api.adzuna.com/v1/api/jobs/{country}/search/1
    Requires ADZUNA_APP_ID and ADZUNA_APP_KEY in .env.
    NEVER auto-called in background; only on manual UI request.
    """
    app_id = os.getenv("ADZUNA_APP_ID", "").strip()
    app_key = os.getenv("ADZUNA_APP_KEY", "").strip()
    country = (os.getenv("ADZUNA_COUNTRY", "in") or "in").strip().lower()
    if not re.fullmatch(r"[a-z]{2}", country):
        country = "in"

    if not app_id or not app_key:
        return {
            "jobs": [],
            "notice": "Adzuna keys not configured. (Add ADZUNA_APP_ID and ADZUNA_APP_KEY to .env for live Adzuna search)",
        }

    url = f"https://api.adzuna.com/v1/api/jobs/{country}/search/1"
    source_label = "Adzuna India" if country == "in" else f"Adzuna ({country.upper()})"
    params = {
        "app_id": app_id,
        "app_key": app_key,
        "results_per_page": 10,
        "what": query,
        "where": location,
        "content-type": "application/json",
    }

    jobs: List[Dict[str, Any]] = []
    try:
        with httpx.Client(headers=HEADERS, timeout=timeout) as client:
            resp = client.get(url, params=params)
            if resp.status_code == 200:
                data = resp.json()
                for item in data.get("results", []):
                    title = item.get("title", "")
                    company_obj = item.get("company", {})
                    company = company_obj.get("display_name", "Unknown Company") if isinstance(company_obj, dict) else str(company_obj)
                    loc_obj = item.get("location", {})
                    loc_name = loc_obj.get("display_name", location) if isinstance(loc_obj, dict) else location
                    apply_url = item.get("redirect_url") or item.get("url", "")
                    description = item.get("description", "")

                    jobs.append(_finalize_job({
                        "source": source_label,
                        "company": company,
                        "role": title,
                        "location": loc_name,
                        "url": apply_url,
                        "posted_at": item.get("created") or None,
                        "raw_text": description[:10000],
                    }))
                return {"jobs": jobs, "notice": f"Found {len(jobs)} jobs via {source_label}."}
            return {"jobs": [], "notice": f"Adzuna returned HTTP {resp.status_code}."}
    except Exception as exc:
        return {"jobs": [], "notice": f"Adzuna fetch error: {exc}"}


# ─────────────────────────────────────────────────────────────────────────────
# Concurrent Orchestrator
# ─────────────────────────────────────────────────────────────────────────────
_scan_lock = threading.Lock()


def is_scan_running() -> bool:
    """Returns True if a feed scan is currently in progress."""
    return _scan_lock.locked()


def _fetch_company_board(comp: Dict[str, Any], force_refresh: bool = False) -> Tuple[str, List[Dict[str, Any]], bool]:
    """Fetches a single watchlist board with strict fault isolation. Returns (company_name, jobs, failed)."""
    c_name = comp.get("company_name", "")
    ats = (comp.get("ats_type") or "").lower()
    slug = comp.get("board_slug", "")
    try:
        if ats == "greenhouse":
            return c_name, fetch_greenhouse_board(slug, c_name, timeout=7.0, force_refresh=force_refresh), False
        if ats == "lever":
            return c_name, fetch_lever_postings(slug, c_name, timeout=7.0, force_refresh=force_refresh), False
        if ats == "ashby":
            return c_name, fetch_ashby_board(slug, c_name, timeout=7.0, force_refresh=force_refresh), False
        if ats == "smartrecruiters":
            return c_name, fetch_smartrecruiters_board(slug, c_name, timeout=7.0, force_refresh=force_refresh), False
        if ats == "workable":
            return c_name, fetch_workable_board(slug, c_name, timeout=7.0, force_refresh=force_refresh), False
        return c_name, [], False
    except Exception as exc:
        logger.warning(f"Error fetching {c_name} ({ats}): {exc}")
        return c_name, [], True


def scan_all_feeds(
    include_adzuna: bool = False,
    force_refresh: bool = False,
    max_workers: int = 8,
) -> Dict[str, Any]:
    """
    Orchestrates concurrent discovery across all enabled watchlist companies
    (Greenhouse, Lever, Ashby, SmartRecruiters, Workable) and open developer feeds
    (Remotive, RemoteOK, Arbeitnow) with strict per-board fault isolation.
    Uses bounded ThreadPoolExecutor(max_workers=8) and non-blocking concurrency lock.
    """
    acquired = _scan_lock.acquire(blocking=False)
    if not acquired:
        return {
            "status": "already_running",
            "jobs": [],
            "total_discovered": 0,
            "source_breakdown": {},
            "notice": "A feed scan is already running in the background.",
        }

    t0 = time.monotonic()
    try:
        from llm.engine import is_offline_or_low_data
        from career.db import get_jobs

        restricted, net_mode = is_offline_or_low_data()
        if restricted:
            cached_jobs = get_jobs(limit=1500)
            return {
                "status": "cached",
                "jobs": cached_jobs,
                "total_discovered": len(cached_jobs),
                "source_breakdown": {"cached_sqlite": len(cached_jobs)},
                "network_mode": net_mode,
                "telemetry": {
                    "boards_scanned": 0,
                    "boards_failed": 0,
                    "india_roles": sum(1 for j in cached_jobs if is_india_or_worldwide_remote(j)),
                    "tech_intern_fresher": sum(
                        1 for j in cached_jobs
                        if j.get("track") != "non_tech" and j.get("level") in ("intern", "fresher_entry")
                    ),
                    "stale_filtered": sum(1 for j in cached_jobs if j.get("freshness") == "STALE"),
                },
                "notice": f"Remote feed scan skipped ({net_mode} active). Serving {len(cached_jobs)} cached jobs from SQLite.",
            }

        watchlist = [c for c in get_watchlist() if c.get("enabled", 1)]
        all_jobs: List[Dict[str, Any]] = []
        stats: Dict[str, int] = {}
        boards_failed = 0

        worker_count = max(1, min(int(max_workers or 8), 8))
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = [executor.submit(_fetch_company_board, comp, force_refresh) for comp in watchlist]
            open_futures = {
                "Remotive": executor.submit(fetch_remotive_jobs),
                "RemoteOK": executor.submit(fetch_remoteok_jobs),
                "Arbeitnow": executor.submit(fetch_arbeitnow_jobs),
            }

            for fut in as_completed(futures):
                try:
                    c_name, found, failed = fut.result()
                    if failed:
                        boards_failed += 1
                    elif found:
                        all_jobs.extend(found)
                        stats[c_name] = len(found)
                except Exception as exc:
                    boards_failed += 1
                    logger.warning(f"Watchlist future error: {exc}")

            for label, fut in open_futures.items():
                try:
                    found = fut.result()
                    if found:
                        all_jobs.extend(found)
                        stats[label] = len(found)
                except Exception as exc:
                    boards_failed += 1
                    logger.warning(f"{label} scan error: {exc}")

        # Optional Adzuna scan (STRICTLY when include_adzuna=True)
        adzuna_notice = ""
        if include_adzuna:
            try:
                adzuna_res = fetch_adzuna_india_jobs("Python DevOps Intern", "India")
                adzuna_jobs = adzuna_res.get("jobs", [])
                if adzuna_jobs:
                    all_jobs.extend(adzuna_jobs)
                    stats["Adzuna India"] = len(adzuna_jobs)
                adzuna_notice = adzuna_res.get("notice", "")
            except Exception as exc:
                logger.warning(f"Adzuna scan error: {exc}")
                adzuna_notice = f"Adzuna error: {exc}"

        india_roles = sum(1 for j in all_jobs if is_india_or_worldwide_remote(j))
        tech_entry = sum(
            1 for j in all_jobs
            if j.get("track") != "non_tech" and j.get("level") in ("intern", "fresher_entry")
        )
        stale_count = sum(1 for j in all_jobs if j.get("freshness") == "STALE")
        duration_ms = int((time.monotonic() - t0) * 1000)

        telemetry = {
            "boards_scanned": len(watchlist) + 3,
            "boards_failed": boards_failed,
            "total_discovered": len(all_jobs),
            "india_roles": india_roles,
            "tech_intern_fresher": tech_entry,
            "stale_filtered": stale_count,
            "duration_ms": duration_ms,
        }
        summary = (
            f"Scanned {len(watchlist)} boards · {india_roles} India/Remote roles · "
            f"{tech_entry} Tech Intern/Fresher · {stale_count} Stale flagged"
        )
        if boards_failed:
            summary += f" · {boards_failed} skipped"
        if adzuna_notice:
            summary += f" · {adzuna_notice}"

        return {
            "status": "ok",
            "jobs": all_jobs,
            "total_discovered": len(all_jobs),
            "source_breakdown": stats,
            "telemetry": telemetry,
            "notice": summary,
        }
    finally:
        _scan_lock.release()
