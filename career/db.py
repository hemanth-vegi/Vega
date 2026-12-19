"""
SQLite Database Layer for Career Workbench in Vega Career Hub v2.
Provides isolated, atomic persistence for job postings, deduplication,
application statuses, tailored resumes, dismissal flags, freshness/track metadata,
and ATS company watchlists (Greenhouse, Lever, Ashby, SmartRecruiters, Workable).
Database: career_vault/jobs.db
"""

import os
import json
import sqlite3
import hashlib
from typing import Dict, Any, List, Optional, Tuple


def get_db_path() -> str:
    """Returns absolute path to career_vault/jobs.db."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(base_dir)
    vault_dir = os.path.join(project_root, "career_vault")
    os.makedirs(vault_dir, exist_ok=True)
    return os.path.join(vault_dir, "jobs.db")


def get_connection() -> sqlite3.Connection:
    """Creates a connection to jobs.db with row factory enabled and 15s lock timeout."""
    conn = sqlite3.connect(get_db_path(), timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


SUPPORTED_ATS_TYPES: Tuple[str, ...] = (
    "greenhouse",
    "lever",
    "ashby",
    "smartrecruiters",
    "workable",
)

# Verified India Tech & GCC companies across Greenhouse, Lever, Ashby & SmartRecruiters
# (all verified HTTP 200 OK with live postings; unique names from legacy 50 below)
INDIA_HIRING_WATCHLIST_COMPANIES: List[Tuple[str, str, str]] = [
    # Greenhouse (26 verified live boards)
    ("Razorpay", "greenhouse", "razorpaysoftwareprivatelimited"),
    ("Groww", "greenhouse", "groww"),
    ("Slice", "greenhouse", "slice"),
    ("Databricks", "greenhouse", "databricks"),
    ("Zscaler", "greenhouse", "zscaler"),
    ("Rubrik", "greenhouse", "rubrik"),
    ("InMobi", "greenhouse", "inmobi"),
    ("Fivetran", "greenhouse", "fivetran"),
    ("Druva", "greenhouse", "druva"),
    ("Tower Research", "greenhouse", "towerresearchcapital"),
    ("SingleStore", "greenhouse", "singlestore"),
    ("Observe.AI", "greenhouse", "observeai"),
    ("Samsara", "greenhouse", "samsara"),
    ("Brex", "greenhouse", "brex"),
    ("Coinbase", "greenhouse", "coinbase"),
    ("Robinhood", "greenhouse", "robinhood"),
    ("Airbnb", "greenhouse", "airbnb"),
    ("Scale AI", "greenhouse", "scaleai"),
    ("Grafana Labs", "greenhouse", "grafanalabs"),
    ("Tailscale", "greenhouse", "tailscale"),
    ("Dropbox", "greenhouse", "dropbox"),
    ("Fastly", "greenhouse", "fastly"),
    ("LaunchDarkly", "greenhouse", "launchdarkly"),
    ("Discord", "greenhouse", "discord"),
    ("Airtable", "greenhouse", "airtable"),
    ("PlanetScale", "greenhouse", "planetscale"),
    # Lever (6 verified live boards)
    ("Paytm", "lever", "paytm"),
    ("Meesho", "lever", "meesho"),
    ("Hevo Data", "lever", "hevodata"),
    ("Zeta", "lever", "zeta"),
    ("Mindtickle", "lever", "mindtickle"),
    ("CRED", "lever", "cred"),
    # Ashby (4 additional verified live boards; Supabase/Modal/Replit/Linear/Pinecone/PostHog are in base 50)
    ("Plane", "ashby", "plane"),
    ("Composio", "ashby", "composio"),
    ("SigNoz", "ashby", "signoz"),
    ("Drata", "ashby", "drata"),
    # SmartRecruiters (8 verified live boards)
    ("Freshworks", "smartrecruiters", "Freshworks"),
    ("Bosch Group", "smartrecruiters", "BoschGroup"),
    ("Western Digital", "smartrecruiters", "WesternDigital"),
    ("Wabtec", "smartrecruiters", "Wabtec"),
    ("Delivery Hero", "smartrecruiters", "DeliveryHero"),
    ("Experian", "smartrecruiters", "Experian"),
    ("Sutherland", "smartrecruiters", "Sutherland"),
    ("Synechron", "smartrecruiters", "Synechron"),
]

# Default Expanded Watchlist (50 legacy tech/cloud/infra + 44 verified India Tech & GCC = 94 boards)
# Keeping legacy 50 as the prefix preserves backward compatibility with migration tests.
DEFAULT_WATCHLIST_COMPANIES: List[Tuple[str, str, str]] = [
    # Greenhouse (24 companies)
    ("Canonical", "greenhouse", "canonical"),
    ("GitLab", "greenhouse", "gitlab"),
    ("Figma", "greenhouse", "figma"),
    ("Docker", "greenhouse", "docker"),
    ("Stripe", "greenhouse", "stripe"),
    ("Cloudflare", "greenhouse", "cloudflare"),
    ("Elastic", "greenhouse", "elastic"),
    ("MongoDB", "greenhouse", "mongodb"),
    ("Automattic", "greenhouse", "automattic"),
    ("Vercel", "greenhouse", "vercel"),
    ("Datadog", "greenhouse", "datadog"),
    ("Mozilla", "greenhouse", "mozilla"),
    ("HashiCorp", "greenhouse", "hashicorp"),
    ("Confluent", "greenhouse", "confluent"),
    ("Twilio", "greenhouse", "twilio"),
    ("GitHub", "greenhouse", "github"),
    ("Atlassian", "greenhouse", "atlassian"),
    ("Okta", "greenhouse", "okta"),
    ("Snowflake", "greenhouse", "snowflake"),
    ("Dynatrace", "greenhouse", "dynatrace"),
    ("Cockroach Labs", "greenhouse", "cockroachlabs"),
    ("Couchbase", "greenhouse", "couchbase"),
    ("Snyk", "greenhouse", "snyk"),
    ("Reddit", "greenhouse", "reddit"),
    # Lever (13 companies)
    ("Postman", "lever", "postman"),
    ("Supabase", "lever", "supabase"),
    ("Palantir", "lever", "palantir"),
    ("Grafana", "lever", "grafana"),
    ("Zapier", "lever", "zapier"),
    ("Checkr", "lever", "checkr"),
    ("Fullstory", "lever", "fullstory"),
    ("Clever", "lever", "clever"),
    ("Sourcegraph", "lever", "sourcegraph"),
    ("Kinsta", "lever", "kinsta"),
    ("Auth0", "lever", "auth0"),
    ("Hotjar", "lever", "hotjar"),
    ("Buffer", "lever", "buffer"),
    # Ashby (13 companies)
    ("Retool", "ashby", "retool"),
    ("Linear", "ashby", "linear"),
    ("Ramp", "ashby", "ramp"),
    ("Cursor", "ashby", "cursor"),
    ("Vanta", "ashby", "vanta"),
    ("Substack", "ashby", "substack"),
    ("Loom", "ashby", "loom"),
    ("Replit", "ashby", "replit"),
    ("Railway", "ashby", "railway"),
    ("Fly.io", "ashby", "flyio"),
    ("Modal", "ashby", "modal"),
    ("Pinecone", "ashby", "pinecone"),
    ("PostHog", "ashby", "posthog"),
] + INDIA_HIRING_WATCHLIST_COMPANIES


# Optional Career Hub v2 columns migrated idempotently onto existing job_postings tables
_V2_JOB_COLUMNS: List[Tuple[str, str]] = [
    ("posted_at", "TEXT"),
    ("freshness", "TEXT DEFAULT 'UNKNOWN_AGE'"),
    ("age_days", "INTEGER"),
    ("track", "TEXT DEFAULT ''"),
    ("level", "TEXT DEFAULT ''"),
    ("department", "TEXT DEFAULT ''"),
    ("employment_type", "TEXT DEFAULT ''"),
    ("trust_label", "TEXT DEFAULT ''"),
    ("dismissed", "INTEGER DEFAULT 0"),
]


def _ensure_v2_columns(cur: sqlite3.Cursor) -> None:
    cur.execute("PRAGMA table_info(job_postings)")
    existing_cols = {row[1] for row in cur.fetchall()}
    for col_name, col_def in _V2_JOB_COLUMNS:
        if col_name not in existing_cols:
            try:
                cur.execute(f"ALTER TABLE job_postings ADD COLUMN {col_name} {col_def}")
            except Exception:
                pass


def seed_default_watchlist(cur: Optional[sqlite3.Cursor] = None) -> int:
    """Idempotently seeds DEFAULT_WATCHLIST_COMPANIES (including India-hiring boards) into watchlist_companies."""
    own_conn = None
    if cur is None:
        own_conn = get_connection()
        cur = own_conn.cursor()
    inserted = 0
    try:
        for c_name, ats, slug in DEFAULT_WATCHLIST_COMPANIES:
            try:
                cur.execute(
                    "INSERT OR IGNORE INTO watchlist_companies (company_name, ats_type, board_slug, enabled) VALUES (?, ?, ?, 1)",
                    (c_name, ats, slug),
                )
                if cur.rowcount and cur.rowcount > 0:
                    inserted += cur.rowcount
            except Exception:
                pass
        if own_conn is not None:
            own_conn.commit()
    finally:
        if own_conn is not None:
            own_conn.close()
    return inserted


def init_db():
    """Initializes tables, idempotently migrates v2 columns, and seeds watchlist."""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS job_postings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT,
                company TEXT,
                role TEXT,
                location TEXT,
                url TEXT UNIQUE,
                raw_text TEXT,
                scam_risk TEXT,
                scam_score INTEGER DEFAULT 0,
                scam_flags_json TEXT,
                match_score INTEGER DEFAULT 0,
                matched_skills_json TEXT,
                missing_skills_json TEXT,
                status TEXT DEFAULT 'New',
                tailored_pdf_path TEXT,
                cover_note TEXT,
                interview_prep_json TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
        """)
        _ensure_v2_columns(cur)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS watchlist_companies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_name TEXT UNIQUE,
                ats_type TEXT,
                board_slug TEXT,
                enabled INTEGER DEFAULT 1
            );
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS gmail_synced_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT UNIQUE,
                thread_id TEXT,
                subject TEXT,
                sender TEXT,
                received_at DATETIME,
                message_type TEXT,
                action_taken TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS career_settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
        """)

        # Seed default career settings
        cur.execute("INSERT OR IGNORE INTO career_settings (key, value) VALUES ('gmail_label', 'Vega-Career')")
        cur.execute("INSERT OR IGNORE INTO career_settings (key, value) VALUES ('calendar_sync_enabled', '0')")

        # Indexes for fast lookup
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON job_postings(status);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_scam_risk ON job_postings(scam_risk);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_company ON job_postings(company);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_track ON job_postings(track);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_dismissed ON job_postings(dismissed);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_gmail_msg_id ON gmail_synced_messages(message_id);")

        # Idempotently seed expanded watchlist (existing DBs cleanly receive newly verified India-hiring boards)
        seed_default_watchlist(cur)

        conn.commit()
    finally:
        conn.close()


def normalize_job_url(url: str, company: str, role: str) -> str:
    """Normalizes URL or builds deterministic fallback hash identifier for deduplication."""
    clean_url = (url or "").strip()
    if clean_url and (clean_url.startswith("http://") or clean_url.startswith("https://")):
        return clean_url.split("?")[0].rstrip("/")
    c = (company or "unknown").strip().lower()
    r = (role or "intern").strip().lower()
    h = hashlib.sha256(f"{c}::{r}".encode("utf-8")).hexdigest()[:12]
    return f"synthetic://{c}/{r}/{h}"


def _enrich_job_dict(d: Dict[str, Any]) -> Dict[str, Any]:
    """Deserializes JSON columns and fills v2 metadata dynamically for legacy rows."""
    for src_key, dst_key in (
        ("scam_flags_json", "scam_flags"),
        ("matched_skills_json", "matched_skills"),
        ("missing_skills_json", "missing_skills"),
        ("interview_prep_json", "interview_prep"),
    ):
        try:
            d[dst_key] = json.loads(d.get(src_key) or "[]")
        except Exception:
            d[dst_key] = []

    d["dismissed"] = int(d.get("dismissed") or 0)

    # Ensure v2 trust, freshness, track & level are populated even for pre-v2 DB rows
    try:
        from career.scam_shield import compute_freshness, is_official_ats_url

        is_ats = is_official_ats_url(d.get("url", ""))
        d["ats_verified"] = is_ats
        if not d.get("trust_label"):
            if d.get("scam_risk") == "HIGH_RISK":
                d["trust_label"] = "QUARANTINED"
            elif is_ats and d.get("scam_risk") != "VERIFY_MANUALLY":
                d["trust_label"] = "ATS_VERIFIED"
            elif d.get("scam_risk") == "VERIFY_MANUALLY":
                d["trust_label"] = "VERIFY"
            else:
                d["trust_label"] = "SAFE"

        posted_ref = d.get("posted_at") or d.get("created_at")
        # Only compute from posted_at (unknown posted_at stays UNKNOWN_AGE rather than faking scan time)
        f_info = compute_freshness(d.get("posted_at"))
        if not d.get("freshness") or d.get("freshness") == "UNKNOWN_AGE":
            d["freshness"] = f_info["freshness"]
            d["age_days"] = f_info["age_days"]
        d["freshness_label"] = (
            f_info["freshness_label"]
            if d.get("posted_at")
            else ("Age Unknown" if d.get("freshness") == "UNKNOWN_AGE" else d.get("freshness", "Age Unknown"))
        )
        d["is_stale"] = d.get("freshness") == "STALE"
        d["posted_at"] = d.get("posted_at") or (str(posted_ref) if posted_ref and d.get("posted_at") else None)
    except Exception:
        d.setdefault("ats_verified", False)
        d.setdefault("trust_label", "SAFE")
        d.setdefault("freshness", "UNKNOWN_AGE")
        d.setdefault("freshness_label", "Age Unknown")
        d.setdefault("is_stale", False)

    try:
        from career.matcher import classify_job_metadata

        if not d.get("track") or not d.get("level"):
            track, level = classify_job_metadata(d)
            d["track"] = d.get("track") or track
            d["level"] = d.get("level") or level
    except Exception:
        d.setdefault("track", "other_tech")
        d.setdefault("level", "mid")

    return d


def save_job(job: Dict[str, Any]) -> int:
    """
    Saves or updates a job posting with deduplication.
    Preserves user-set status and dismissed state on re-scans.
    Returns the integer id of the posting.
    """
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        url = normalize_job_url(job.get("url", ""), job.get("company", ""), job.get("role", ""))
        scam_flags = job.get("scam_flags") or []
        matched_skills = job.get("matched_skills") or []
        missing_skills = job.get("missing_skills") or []
        interview_prep = job.get("interview_prep") or []

        scam_flags_json = json.dumps(scam_flags, ensure_ascii=False) if isinstance(scam_flags, list) else str(scam_flags)
        matched_json = json.dumps(matched_skills, ensure_ascii=False) if isinstance(matched_skills, list) else str(matched_skills)
        missing_json = json.dumps(missing_skills, ensure_ascii=False) if isinstance(missing_skills, list) else str(missing_skills)
        interview_json = json.dumps(interview_prep, ensure_ascii=False) if isinstance(interview_prep, list) else str(interview_prep)

        posted_at = job.get("posted_at") or None
        freshness = job.get("freshness") or None
        age_days = job.get("age_days")
        track = job.get("track") or None
        level = job.get("level") or None
        department = job.get("department") or None
        employment_type = job.get("employment_type") or None
        trust_label = job.get("trust_label") or None

        cur.execute("SELECT id, status, tailored_pdf_path, cover_note, dismissed FROM job_postings WHERE url = ?", (url,))
        existing = cur.fetchone()

        if existing:
            job_id = existing["id"]
            # Preserve existing user-set status and dismissed state unless incoming explicitly updates it
            status = job.get("status") or existing["status"]
            if existing["status"] in ("Saved", "Tailored", "Applied", "Online Assessment", "Interview", "Offer", "Rejected"):
                status = existing["status"]
            pdf_path = job.get("tailored_pdf_path") or existing["tailored_pdf_path"]
            cover = job.get("cover_note") or existing["cover_note"]
            dismissed = int(job["dismissed"]) if "dismissed" in job and job["dismissed"] is not None else int(existing["dismissed"] or 0)

            cur.execute("""
                UPDATE job_postings SET
                    source = COALESCE(?, source),
                    company = COALESCE(?, company),
                    role = COALESCE(?, role),
                    location = COALESCE(?, location),
                    raw_text = COALESCE(?, raw_text),
                    scam_risk = COALESCE(?, scam_risk),
                    scam_score = COALESCE(?, scam_score),
                    scam_flags_json = COALESCE(?, scam_flags_json),
                    match_score = COALESCE(?, match_score),
                    matched_skills_json = COALESCE(?, matched_skills_json),
                    missing_skills_json = COALESCE(?, missing_skills_json),
                    status = ?,
                    tailored_pdf_path = ?,
                    cover_note = ?,
                    interview_prep_json = COALESCE(?, interview_prep_json),
                    posted_at = COALESCE(?, posted_at),
                    freshness = COALESCE(?, freshness),
                    age_days = COALESCE(?, age_days),
                    track = COALESCE(?, track),
                    level = COALESCE(?, level),
                    department = COALESCE(?, department),
                    employment_type = COALESCE(?, employment_type),
                    trust_label = COALESCE(?, trust_label),
                    dismissed = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
            """, (
                job.get("source"),
                job.get("company"),
                job.get("role"),
                job.get("location"),
                job.get("raw_text"),
                job.get("scam_risk"),
                job.get("scam_score"),
                scam_flags_json,
                job.get("match_score"),
                matched_json,
                missing_json,
                status,
                pdf_path,
                cover,
                interview_json,
                posted_at,
                freshness,
                age_days,
                track,
                level,
                department,
                employment_type,
                trust_label,
                dismissed,
                job_id,
            ))
            conn.commit()
            return job_id
        else:
            status = job.get("status", "New")
            dismissed = int(job.get("dismissed") or 0)
            cur.execute("""
                INSERT INTO job_postings (
                    source, company, role, location, url, raw_text,
                    scam_risk, scam_score, scam_flags_json,
                    match_score, matched_skills_json, missing_skills_json,
                    status, tailored_pdf_path, cover_note, interview_prep_json,
                    posted_at, freshness, age_days, track, level,
                    department, employment_type, trust_label, dismissed
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                job.get("source", "Manual"),
                job.get("company", "Unknown"),
                job.get("role", "Opportunity"),
                job.get("location", "India / Remote"),
                url,
                job.get("raw_text", ""),
                job.get("scam_risk", "LOW_RISK"),
                job.get("scam_score", 0),
                scam_flags_json,
                job.get("match_score", 0),
                matched_json,
                missing_json,
                status,
                job.get("tailored_pdf_path", ""),
                job.get("cover_note", ""),
                interview_json,
                posted_at,
                freshness or "UNKNOWN_AGE",
                age_days,
                track or "",
                level or "",
                department or "",
                employment_type or "",
                trust_label or "",
                dismissed,
            ))
            conn.commit()
            return cur.lastrowid
    finally:
        conn.close()


def get_job(job_id: int) -> Optional[Dict[str, Any]]:
    """Fetches a single job posting by ID."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM job_postings WHERE id = ?", (job_id,))
        row = cur.fetchone()
        if not row:
            return None
        return _enrich_job_dict(dict(row))
    finally:
        conn.close()


def list_jobs(
    status: Optional[str] = None,
    scam_risk: Optional[str] = None,
    include_dismissed: bool = False,
    limit: int = 1500,
) -> List[Dict[str, Any]]:
    """Returns list of job postings filtered by status, scam risk, and dismissed state."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        query = "SELECT * FROM job_postings WHERE 1=1"
        params: List[Any] = []
        if not include_dismissed:
            query += " AND COALESCE(dismissed, 0) = 0"
        if status:
            query += " AND status = ?"
            params.append(status)
        if scam_risk:
            query += " AND scam_risk = ?"
            params.append(scam_risk)
        query += " ORDER BY match_score DESC, updated_at DESC LIMIT ?"
        params.append(limit)

        cur.execute(query, params)
        rows = cur.fetchall()
        return [_enrich_job_dict(dict(r)) for r in rows]
    finally:
        conn.close()


get_jobs = list_jobs


def dismiss_job(job_id: int, dismissed: bool = True) -> bool:
    """Marks a posting dismissed (hidden) so it doesn't keep reappearing on refresh/scans."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE job_postings SET dismissed = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (1 if dismissed else 0, job_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def update_job_status(job_id: int, status: str, notes: Optional[str] = None, pdf_path: Optional[str] = None) -> bool:
    """Updates status, optional notes, and optional tailored PDF path."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        query = "UPDATE job_postings SET status = ?, updated_at = CURRENT_TIMESTAMP"
        params: List[Any] = [status]
        if notes is not None:
            query += ", cover_note = ?"
            params.append(notes)
        if pdf_path is not None:
            query += ", tailored_pdf_path = ?"
            params.append(pdf_path)
        query += " WHERE id = ?"
        params.append(job_id)

        cur.execute(query, params)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def delete_job(job_id: int) -> bool:
    """Deletes a job posting by ID."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM job_postings WHERE id = ?", (job_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def get_watchlist() -> List[Dict[str, Any]]:
    """Returns watchlist companies."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM watchlist_companies ORDER BY company_name ASC")
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def add_watchlist_company(company_name: str, ats_type: str, board_slug: str) -> int:
    """Adds or updates a company in the ATS watchlist (greenhouse/lever/ashby/smartrecruiters/workable)."""
    init_db()
    ats_clean = (ats_type or "greenhouse").strip().lower()
    if ats_clean not in SUPPORTED_ATS_TYPES:
        raise ValueError(f"Unsupported ATS type '{ats_clean}'. Choose from: {', '.join(SUPPORTED_ATS_TYPES)}")
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO watchlist_companies (company_name, ats_type, board_slug, enabled)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(company_name) DO UPDATE SET
                ats_type = excluded.ats_type,
                board_slug = excluded.board_slug,
                enabled = 1
        """, (company_name.strip(), ats_clean, board_slug.strip()))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def remove_watchlist_company(company_name: str = "", company_id: Optional[int] = None) -> bool:
    """Removes a company from the ATS watchlist by id or company_name."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        if company_id is not None:
            cur.execute("DELETE FROM watchlist_companies WHERE id = ?", (int(company_id),))
        elif company_name and company_name.strip():
            cur.execute("DELETE FROM watchlist_companies WHERE LOWER(company_name) = ?", (company_name.strip().lower(),))
        else:
            return False
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def get_career_metrics() -> Dict[str, int]:
    """Returns application counts by status."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT status, COUNT(*) as cnt FROM job_postings WHERE COALESCE(dismissed, 0) = 0 GROUP BY status")
        metrics = {
            "Total": 0,
            "New": 0,
            "Saved": 0,
            "Tailored": 0,
            "Applied": 0,
            "Interview": 0,
            "Rejected": 0,
            "Ignored_Scam": 0,
        }
        total = 0
        for row in cur.fetchall():
            s = row["status"]
            cnt = row["cnt"]
            metrics[s] = cnt
            total += cnt
        metrics["Total"] = total
        return metrics
    finally:
        conn.close()


def is_gmail_message_synced(message_id: str) -> bool:
    """Checks whether a Gmail message_id has already been processed."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM gmail_synced_messages WHERE message_id = ?", (message_id,))
        return cur.fetchone() is not None
    finally:
        conn.close()


def record_gmail_synced_message(
    message_id: str,
    thread_id: str = "",
    subject: str = "",
    sender: str = "",
    received_at: str = "",
    message_type: str = "other",
    action_taken: str = "",
) -> bool:
    """Records a processed Gmail message to prevent redundant processing."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("""
            INSERT OR REPLACE INTO gmail_synced_messages (
                message_id, thread_id, subject, sender, received_at, message_type, action_taken
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            message_id, thread_id, subject, sender, received_at, message_type, action_taken
        ))
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()


def get_career_setting(key: str, default: str = "") -> str:
    """Retrieves a configuration value from career_settings."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT value FROM career_settings WHERE key = ?", (key,))
        row = cur.fetchone()
        return row["value"] if row else default
    finally:
        conn.close()


def set_career_setting(key: str, value: str) -> bool:
    """Saves or updates a key-value setting in career_settings."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO career_settings (key, value, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP
        """, (key, value))
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()


def get_network_mode() -> str:
    """Returns persistent network mode: 'auto' (default), 'low_data', or 'offline_only'."""
    return get_career_setting("network_mode", "auto")


def set_network_mode(mode: str) -> bool:
    """Persists network mode if valid ('auto', 'low_data', 'offline_only')."""
    valid = ("auto", "low_data", "offline_only")
    clean_mode = str(mode).strip().lower()
    if clean_mode not in valid:
        clean_mode = "auto"
    return set_career_setting("network_mode", clean_mode)


def find_job_by_company(company: str) -> Optional[Dict[str, Any]]:
    """Finds an existing tracked job posting matching the given company name."""
    if not company or not company.strip():
        return None
    comp_clean = company.strip().lower()
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM job_postings WHERE LOWER(company) = ? ORDER BY id DESC LIMIT 1", (comp_clean,))
        row = cur.fetchone()
        if row:
            return dict(row)
        cur.execute("SELECT * FROM job_postings WHERE LOWER(company) LIKE ? ORDER BY id DESC LIMIT 1", (f"%{comp_clean}%",))
        row = cur.fetchone()
        if row:
            return dict(row)
        return None
    finally:
        conn.close()


def get_gmail_sync_stats() -> Dict[str, Any]:
    """Retrieves sync statistics and configuration status."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) as cnt FROM gmail_synced_messages")
        total_synced = cur.fetchone()["cnt"]

        label = get_career_setting("gmail_label", "Vega-Career")
        calendar_enabled = get_career_setting("calendar_sync_enabled", "0") == "1"
        last_sync = get_career_setting("last_gmail_sync", "")
        last_status = get_career_setting("last_sync_status", "Never synced")

        return {
            "total_synced": total_synced,
            "label": label,
            "calendar_sync_enabled": calendar_enabled,
            "last_sync": last_sync,
            "last_status": last_status,
        }
    finally:
        conn.close()
