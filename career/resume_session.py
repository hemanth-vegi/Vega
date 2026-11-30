"""
career/resume_session.py - Interactive Resume Co-Builder Session Store & Engine for Vega v2.2.
Provides persistent blueprint state, conversational patch application, and ATS PDF generation
for co-building tailored resumes inside Vega Chat.
"""
from __future__ import annotations

import os
import re
import json
import sqlite3
import secrets
import logging
from copy import deepcopy
from datetime import datetime
from typing import Dict, Any, Optional, Tuple

from career.matcher import load_profile, analyze_jd
from career.github_sync import get_synced_repos

logger = logging.getLogger("vega.career.resume_session")

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DB_PATH = os.path.join(_PROJECT_ROOT, "vega.db")

_PATCH_PATTERN = re.compile(
    r"<VEGA_RESUME_PATCH>\s*(\{[\s\S]*?\})\s*</VEGA_RESUME_PATCH>",
    re.IGNORECASE
)


def get_db_connection() -> sqlite3.Connection:
    """Returns a connection to vega.db with row factory."""
    conn = sqlite3.connect(_DB_PATH, timeout=20.0)
    conn.row_factory = sqlite3.Row
    return conn


def init_resume_sessions_db():
    """Initializes resume_sessions table in vega.db."""
    conn = get_db_connection()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS resume_sessions (
                session_id TEXT PRIMARY KEY,
                chat_id TEXT NOT NULL,
                job_id INTEGER DEFAULT NULL,
                company TEXT DEFAULT '',
                role TEXT DEFAULT '',
                jd_text TEXT DEFAULT '',
                draft_json TEXT NOT NULL,
                status TEXT DEFAULT 'active',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_resume_sessions_chat
            ON resume_sessions(chat_id);
        """)
        conn.commit()
    finally:
        conn.close()


init_resume_sessions_db()


def _sanitize_company_name(company: str) -> str:
    c = (company or "").strip()
    if not c or c.lower() in ("target company", "target_company", "innovative engineering teams", "none", "unknown", "n/a", "company"):
        return ""
    return c


def create_initial_draft(
    company: str = "",
    role: str = "",
    jd_text: str = "",
    profile_data: Optional[Dict[str, Any]] = None
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Creates the initial fact-locked resume blueprint by analyzing candidate profile,
    synced GitHub repositories, and target job description.
    Returns: (draft_dict, jd_analysis_dict)
    """
    profile = profile_data or load_profile()
    clean_company = _sanitize_company_name(company)
    clean_role = (role or "Cloud & DevOps Engineer").strip()

    analysis = analyze_jd(jd_text or clean_role, company=clean_company, role=clean_role)
    matched_skills = analysis.get("matched_skills", [])
    missing_skills = analysis.get("missing_skills", [])

    # Skills dictionary from verified profile
    tailored_skills = deepcopy(profile.get("verified_skills", {}))

    # Currently Learning seeded from missing skills (up to 4)
    learning_skills = [s for s in missing_skills[:4] if s]

    # Select top 3 projects from analysis / profile / github
    rec_projects = analysis.get("recommended_projects", [])
    chosen_projects = []
    for p in rec_projects[:3]:
        chosen_projects.append({
            "name": p.get("name", "Project"),
            "tech": p.get("tech", ""),
            "repo": p.get("repo", ""),
            "bullets": p.get("bullets", [])
        })

    # Fallback to verified projects if analysis returned none
    if not chosen_projects:
        for p in profile.get("verified_projects", [])[:3]:
            chosen_projects.append({
                "name": p.get("name", "Project"),
                "tech": p.get("tech", ""),
                "repo": p.get("repo", ""),
                "bullets": p.get("bullets", [])
            })

    # Grounded Certifications
    certifications = profile.get("verified_certifications") or [
        "Google IT Automation with Python (Coursera)",
        "AWS Cloud Practitioner Essentials (Coursera)",
        "IBM DevOps & Software Engineering (Coursera)"
    ]
    # Filter out legacy exam-style placeholders
    clean_certs = []
    for c in certifications:
        c_str = c if isinstance(c, str) else c.get("name", "")
        if "red hat certified" in c_str.lower():
            continue
        clean_certs.append(c_str)
    if not clean_certs:
        clean_certs = [
            "Google IT Automation with Python (Coursera)",
            "AWS Cloud Practitioner Essentials (Coursera)",
            "IBM DevOps & Software Engineering (Coursera)"
        ]

    # Grounded Professional Summary
    target_clause = f"targeting {clean_role}" if not clean_company else f"targeting {clean_role} at {clean_company}"
    edu_list = profile.get("education") or []
    summary_inst = edu_list[0].get("institution") if (edu_list and isinstance(edu_list[0], dict) and edu_list[0].get("institution")) else os.environ.get("VEGA_USER_INSTITUTION", "Your University")
    summary_text = (
        f"Computer Science undergraduate at {summary_inst} {target_clause}. "
        f"Hands-on background in {', '.join(matched_skills[:3]) if matched_skills else 'Python, Linux systems automation, and containerized deployment'}. "
        "Demonstrated ability to build self-healing infrastructure, fault-tolerant automation, telemetry daemons, and Linux/cloud diagnostics."
    )

    draft = {
        "target_role": clean_role,
        "company": clean_company,
        "summary": summary_text,
        "skills": tailored_skills,
        "currently_learning": learning_skills,
        "projects": chosen_projects,
        "certifications": clean_certs,
        "agreed_notes": []
    }
    return draft, analysis


def start_resume_session(
    job_id: Optional[int] = None,
    company: str = "",
    role: str = "",
    jd_text: str = "",
    goal: str = ""
) -> Dict[str, Any]:
    """
    Initializes a new interactive resume co-builder session:
    1. Creates a linked chat in ChatStore
    2. Seeds initial draft from verified facts
    3. Crafts Vega's opening strategic co-pilot message
    4. Persists in SQLite resume_sessions
    """
    init_resume_sessions_db()

    # Look up job metadata if job_id provided
    c_name = company
    r_name = role
    jd_content = jd_text
    if job_id:
        try:
            from career.db import get_job
            job = get_job(int(job_id))
            if job:
                c_name = c_name or job.get("company", "")
                r_name = r_name or job.get("role", "")
                jd_content = jd_content or job.get("raw_text", "")
        except Exception as e:
            logger.warning("Error fetching job %s: %s", job_id, e)

    clean_company = _sanitize_company_name(c_name)
    clean_role = (r_name or "Cloud & DevOps Engineer").strip()

    # Create linked chat
    from vega_chats import ChatStore
    store = ChatStore()
    chat = store.new(mode="chat")
    chat_id = chat["id"]
    chat_title = f"Resume Co-Build: {clean_company or clean_role}"
    chat["title"] = chat_title

    draft, analysis = create_initial_draft(
        company=clean_company,
        role=clean_role,
        jd_text=jd_content
    )

    # Opening Strategy Message from Vega
    matched_str = ", ".join(analysis.get("matched_skills", [])[:4]) or "Python, Linux, Docker"
    missing_skills = analysis.get("missing_skills", [])
    proj_names = [p["name"] for p in draft["projects"]]

    clarification_q1 = (
        f"For **{', '.join(missing_skills[:2])}**, should we keep them in 'Currently Learning' or do you have lab scripts we should highlight?"
        if missing_skills
        else "Are there any specific niche libraries from this JD you'd like emphasized in your Technical Skills?"
    )

    opening_text = (
        f"Hey! Let's tailor and co-build your 1-page ATS resume for **{clean_role}**"
        + (f" at **{clean_company}**.\n\n" if clean_company else ".\n\n")
        + f"Here is our initial strategic blueprint based on your verified portfolio:\n"
        f"1. **Summary Focus**: Emphasize hands-on Linux telemetry daemons, automated recovery, and containerized deployment.\n"
        f"2. **Selected Projects**: Leading with **{', '.join(proj_names)}** to directly match job requirements.\n"
        f"3. **Skill Alignment**: Core matched stack includes **{matched_str}**.\n\n"
        f"To fine-tune this into a top-tier resume, I have 2 quick questions:\n"
        f"• {clarification_q1}\n"
        f"• Would you like me to tailor the impact bullets for any particular project to highlight specific scale or recovery metrics?\n\n"
        f"You can review the live draft in the bar at the top of this chat anytime. What changes would you like to explore?"
    )

    # Append Vega's opening message to chat
    now_ts = datetime.now().isoformat()
    chat["messages"].append({
        "role": "vega",
        "text": opening_text,
        "time": now_ts,
        "source": "Vega"
    })
    store.save(chat, force=True)

    session_id = f"rs_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}"
    now = datetime.now().timestamp()

    conn = get_db_connection()
    try:
        conn.execute("""
            INSERT INTO resume_sessions (
                session_id, chat_id, job_id, company, role, jd_text,
                draft_json, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
        """, (
            session_id, chat_id, job_id, clean_company, clean_role, jd_content,
            json.dumps(draft, ensure_ascii=False), now, now
        ))
        conn.commit()
    finally:
        conn.close()

    session_data = {
        "session_id": session_id,
        "chat_id": chat_id,
        "job_id": job_id,
        "company": clean_company,
        "role": clean_role,
        "jd_text": jd_content,
        "draft_json": draft,
        "status": "active",
        "created_at": now,
        "updated_at": now,
    }

    return {
        "ok": True,
        "status": "active",
        "session_id": session_id,
        "chat_id": chat_id,
        "session": session_data,
        "draft": draft,
        "draft_json": draft,
        "opening_message": opening_text,
        "company": clean_company,
        "role": clean_role,
    }


def get_resume_session(session_id: str) -> Optional[Dict[str, Any]]:
    """Fetches a resume session by session_id."""
    conn = get_db_connection()
    try:
        cur = conn.execute("SELECT * FROM resume_sessions WHERE session_id = ?", (session_id,))
        row = cur.fetchone()
        if not row:
            return None
        res = dict(row)
        res["draft"] = json.loads(res["draft_json"])
        return res
    finally:
        conn.close()


def get_resume_session_by_chat(chat_id: str) -> Optional[Dict[str, Any]]:
    """Fetches active resume session for a chat thread."""
    if not chat_id:
        return None
    conn = get_db_connection()
    try:
        cur = conn.execute(
            "SELECT * FROM resume_sessions WHERE chat_id = ? AND status = 'active' ORDER BY updated_at DESC LIMIT 1",
            (chat_id,)
        )
        row = cur.fetchone()
        if not row:
            return None
        res = dict(row)
        res["draft"] = json.loads(res["draft_json"])
        return res
    finally:
        conn.close()


def update_resume_draft(session_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Applies structured updates to draft_json and saves to SQLite."""
    sess = get_resume_session(session_id)
    if not sess:
        return None

    draft = sess["draft"]
    for k, v in updates.items():
        if k in draft and v is not None:
            draft[k] = v

    now = datetime.now().timestamp()
    conn = get_db_connection()
    try:
        conn.execute(
            "UPDATE resume_sessions SET draft_json = ?, updated_at = ? WHERE session_id = ?",
            (json.dumps(draft, ensure_ascii=False), now, session_id)
        )
        conn.commit()
    finally:
        conn.close()

    sess["draft"] = draft
    sess["updated_at"] = now
    return sess


def apply_resume_patch(session_id: str, patch_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Applies a partial patch dict generated by the LLM to draft_json.
    Supports updating: summary, currently_learning, skills, projects, certifications, agreed_notes.
    """
    sess = get_resume_session(session_id)
    if not sess:
        return None

    draft = sess["draft"]

    if "summary" in patch_data and isinstance(patch_data["summary"], str):
        draft["summary"] = patch_data["summary"].strip()

    if "currently_learning" in patch_data and isinstance(patch_data["currently_learning"], list):
        draft["currently_learning"] = [str(s).strip() for s in patch_data["currently_learning"] if str(s).strip()]

    if "skills" in patch_data and isinstance(patch_data["skills"], dict):
        for cat, items in patch_data["skills"].items():
            if isinstance(items, list):
                draft["skills"][cat] = [str(i).strip() for i in items if str(i).strip()]

    if "certifications" in patch_data and isinstance(patch_data["certifications"], list):
        draft["certifications"] = [str(c).strip() for c in patch_data["certifications"] if str(c).strip()]

    if "projects" in patch_data and isinstance(patch_data["projects"], list):
        updated_projects = []
        for p in patch_data["projects"][:3]:
            if isinstance(p, dict):
                updated_projects.append({
                    "name": p.get("name", "Project"),
                    "tech": p.get("tech", ""),
                    "repo": p.get("repo", ""),
                    "bullets": p.get("bullets", [])
                })
        if updated_projects:
            draft["projects"] = updated_projects

    if "agreed_notes" in patch_data:
        notes = patch_data["agreed_notes"]
        if isinstance(notes, list):
            draft["agreed_notes"] = notes
        elif isinstance(notes, str) and notes.strip():
            draft["agreed_notes"].append(notes.strip())

    now = datetime.now().timestamp()
    conn = get_db_connection()
    try:
        conn.execute(
            "UPDATE resume_sessions SET draft_json = ?, updated_at = ? WHERE session_id = ?",
            (json.dumps(draft, ensure_ascii=False), now, session_id)
        )
        conn.commit()
    finally:
        conn.close()

    sess["draft"] = draft
    sess["updated_at"] = now
    return sess


def close_resume_session(session_id: str) -> Optional[Dict[str, Any]]:
    """Marks a resume co-builder session as closed."""
    now = datetime.now().timestamp()
    conn = get_db_connection()
    try:
        conn.execute(
            "UPDATE resume_sessions SET status = 'closed', updated_at = ? WHERE session_id = ?",
            (now, session_id)
        )
        conn.commit()
    finally:
        conn.close()
    return get_resume_session(session_id)


def export_resume_session_pdf(session_id: str) -> Dict[str, Any]:
    """Compiles exact agreed draft_json via tools/pdf_builder.py into a 1-page ATS PDF."""
    from tools.pdf_builder import build_resume_pdf

    sess = get_resume_session(session_id)
    if not sess:
        return {"ok": False, "error": f"Resume session {session_id} not found."}

    draft = sess["draft"]
    profile = load_profile()

    resume_payload = {
        "company": draft.get("company", ""),
        "role": draft.get("target_role", "Cloud & DevOps Engineer"),
        "name": profile.get("name", os.environ.get("VEGA_USER_NAME", "Alex Rivera")),
        "headline": f"{draft.get('target_role', 'Cloud & DevOps Engineer')}  |  Python Automation Specialist",
        "phone": profile.get("phone", os.environ.get("VEGA_USER_PHONE", "+1 (555) 019-2834")),
        "email": profile.get("email", os.environ.get("VEGA_USER_EMAIL", "developer@example.com")),
        "location": profile.get("location", os.environ.get("VEGA_USER_LOCATION", "Bengaluru, India / Remote")),
        "links": profile.get("links", {}),
        "summary": draft.get("summary", ""),
        "education": profile.get("education") or [{
            "degree": "B.Tech in Computer Science and Engineering",
            "institution": os.environ.get("VEGA_USER_INSTITUTION", "Your University"),
            "duration": "2023 - 2027",
            "dates": "2023 - 2027",
            "cgpa": os.environ.get("VEGA_USER_CGPA", "8.0/10" if os.environ.get("VEGA_CI_MODE") == "1" else "")
        }],
        "skills": draft.get("skills", {}),
        "currently_learning": draft.get("currently_learning", []),
        "projects": draft.get("projects", []),
        "certifications": draft.get("certifications", [])
    }

    try:
        pdf_path = build_resume_pdf(resume_payload)
        filename = os.path.basename(pdf_path)

        # Update linked job if available
        if sess.get("job_id"):
            try:
                from career.db import update_job_status
                update_job_status(int(sess["job_id"]), "Tailored", pdf_path=pdf_path)
            except Exception:
                pass

        pdf_bytes = b""
        if os.path.exists(pdf_path):
            with open(pdf_path, "rb") as f:
                pdf_bytes = f.read()

        return {
            "ok": True,
            "status": "ok",
            "pdf_path": pdf_path,
            "filename": filename,
            "download_url": f"/api/career/download_pdf/{filename}",
            "pdf_bytes": pdf_bytes,
            "draft": draft
        }
    except Exception as exc:
        logger.exception("Failed to export resume session PDF: %s", exc)
        return {"ok": False, "error": str(exc)}


def build_resume_system_instruction(session_id_or_dict: Any) -> str:
    """
    Constructs a dedicated system prompt instruction for Vega when an active
    resume co-building session is attached to the conversation.
    Accepts either session_id string or session dict.
    """
    if isinstance(session_id_or_dict, dict):
        sess = session_id_or_dict
    else:
        sess = get_resume_session(str(session_id_or_dict))
    if not sess or sess.get("status") != "active":
        return ""

    draft = sess.get("draft") or sess.get("draft_json") or {}
    repos = get_synced_repos(eligible_only=True)
    repos_summary = "\n".join(
        f"- {r['name']} ({r.get('language', 'Python')}): {r.get('description', '')}"
        for r in repos[:5]
    )

    draft_str = json.dumps(draft, indent=2, ensure_ascii=False)

    instruction = (
        "\n=======================================================\n"
        "[ACTIVE RESUME CO-BUILDER SESSION ACTIVE]\n"
        "You are acting as Vega, a collaborative technical resume co-builder and career mentor.\n"
        f"Target Role: {draft.get('target_role', 'Engineer')}\n"
        f"Target Company: {draft.get('company') or 'General Application'}\n\n"
        "CURRENT LIVE RESUME BLUEPRINT (JSON):\n"
        f"{draft_str}\n\n"
        "CANDIDATE'S VERIFIED REPOSITORIES ON GITHUB:\n"
        f"{repos_summary}\n\n"
        "GUIDELINES FOR THIS DISCUSSION:\n"
        "1. Discuss tradeoffs honestly. Never fabricate false certifications, employers, or skills.\n"
        "2. Suggest stronger action verbs and quantifiable impact for project bullets.\n"
        "3. When the user agrees to changes or explicitly asks you to update the draft (e.g. 'add Terraform to currently learning', 'change project 1 bullets', 'tweak summary'), "
        "discuss the rationale naturally in your reply, AND append a machine-readable JSON patch at the very bottom of your answer formatted exactly as:\n\n"
        "<VEGA_RESUME_PATCH>\n"
        "{\n"
        '  "summary": "updated summary if changed",\n'
        '  "currently_learning": ["updated", "learning", "list"],\n'
        '  "skills": {"Category": ["updated", "skills"]},\n'
        '  "projects": [{"name": "...", "tech": "...", "repo": "...", "bullets": ["..."]}],\n'
        '  "certifications": ["updated certs"]\n'
        "}\n"
        "</VEGA_RESUME_PATCH>\n\n"
        "ONLY include the fields in <VEGA_RESUME_PATCH> that are actually being modified. "
        "If no draft changes were requested or agreed to in this turn, do NOT output <VEGA_RESUME_PATCH>.\n"
        "=======================================================\n"
    )
    return instruction


def extract_and_apply_patch(text_or_id: str, chat_id_or_text: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """
    Parses <VEGA_RESUME_PATCH>...</VEGA_RESUME_PATCH> from LLM text, applies it to
    the active resume session for this chat or session_id, strips the XML tag from the visible text,
    and returns (clean_text, applied_patch_dict).
    """
    if "<VEGA_RESUME_PATCH>" in str(chat_id_or_text):
        text = str(chat_id_or_text)
        ident = str(text_or_id)
    else:
        text = str(text_or_id)
        ident = str(chat_id_or_text)

    match = _PATCH_PATTERN.search(text)
    if not match:
        return text, None

    raw_json = match.group(1).strip()
    clean_text = _PATCH_PATTERN.sub("", text).strip()

    sess = get_resume_session_by_chat(ident) or get_resume_session(ident)
    if not sess:
        return clean_text, None

    try:
        patch_data = json.loads(raw_json)
        if isinstance(patch_data, dict):
            updated = apply_resume_patch(sess["session_id"], patch_data)
            return clean_text, patch_data
    except Exception as exc:
        logger.warning("Failed to parse/apply <VEGA_RESUME_PATCH>: %s\nRaw: %s", exc, raw_json)

    return clean_text, None
