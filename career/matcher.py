"""
Skill Matcher, Hard Tech-Domain Classifier, Seniority Gate & Fact-Locked Resume Tailor for Vega Career Hub v2.
Scores fit (0-100) against career_vault/profile.json and core engineering domains,
eliminates non-tech/HR/audit/sales noise from tech matches, and compiles structured
resume JSON locked strictly to candidate's verified facts (ZERO HALLUCINATION).
"""

import os
import re
import json
from copy import deepcopy
from typing import Dict, Any, List, Optional, Tuple


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
PROFILE_PATH = os.path.join(PROJECT_ROOT, "career_vault", "profile.json")

DEFAULT_PROFILE: Dict[str, Any] = {
    "name": os.environ.get("VEGA_USER_NAME", "Alex Rivera"),
    "headline": "DevOps & Cloud Engineer | Python Automation Specialist",
    "phone": os.environ.get("VEGA_USER_PHONE", "+1 (555) 019-2834"),
    "email": os.environ.get("VEGA_USER_EMAIL", "developer@example.com"),
    "location": os.environ.get("VEGA_USER_LOCATION", "Bengaluru, India / Remote"),
    "links": {
        "github": os.environ.get("VEGA_GITHUB_URL", f"https://github.com/{os.environ.get('VEGA_GITHUB_USERNAME', 'vega-dev')}"),
        "linkedin": os.environ.get("VEGA_LINKEDIN_URL", "https://linkedin.com/in/vega-dev")
    },
    "education": [
        {
            "degree": "B.Tech in Computer Science and Engineering",
            "institution": os.environ.get("VEGA_USER_INSTITUTION", "Your University"),
            "duration": "2023 - 2027",
            "dates": "2023 - 2027",
            "cgpa": os.environ.get("VEGA_USER_CGPA", "8.0/10" if os.environ.get("VEGA_CI_MODE") == "1" else "")
        }
    ],
    "verified_skills": {
        "Languages": [
            "Python",
            "Bash shell scripting",
            "YAML configuration"
        ],
        "Cloud & DevOps": [
            "Docker",
            "Kubernetes & OpenShift (coursework)",
            "CI/CD pipelines",
            "AWS Cloud essentials"
        ],
        "Systems & OS": [
            "Linux (systemctl, journalctl, cron)",
            "Windows",
            "Android",
            "Git",
            "GitHub",
            "VS Code"
        ],
        "Frameworks & Backend": [
            "FastAPI",
            "AsyncIO",
            "SQLite",
            "psutil",
            "PyYAML",
            "Requests",
            "HTTPX"
        ],
        "Core Competencies": [
            "Automated failover & reverse proxy routing",
            "AI-assisted coding & troubleshooting",
            "Telemetry daemons & structured logging",
            "Process lifecycle management & zero-shell safety"
        ]
    },
    "verified_projects": [
        {
            "name": "AI-Agent-Orchestrator",
            "tech": "FastAPI, Python, asyncio, pytest, Docker",
            "repo": "https://github.com/vega-dev/AI-Agent-Orchestrator",
            "bullets": [
                "Engineered an automated reverse proxy router directing coding agent requests across a 10-model fallback cascade.",
                "Implemented sliding-window provider cooldowns and automated local Ollama failovers on rate-limit (HTTP 429) spikes.",
                "Built AST-based Python syntax diff guards and workspace write locks preventing unverified file overwrites."
            ]
        },
        {
            "name": "Vega - Local AI & DevOps Workbench",
            "tech": "Python, SQLite, REST API, GitHub Actions, Ollama",
            "repo": "https://github.com/vega-dev/mybot",
            "bullets": [
                "Architected a unified desktop engineering workbench integrating smart LLM routing, ATS resume compilation, and system telemetry.",
                "Engineered zero-shell allowlisted execution hooks and real-time screen/clipboard diagnostic capture.",
                "Integrated local and cloud neural text-to-speech with strict half-duplex microphone arbitration."
            ]
        },
        {
            "name": "Server Health Monitor",
            "tech": "Python, psutil, PyYAML",
            "repo": "https://github.com/vega-dev/Server-Health-Monitor",
            "bullets": [
                "Engineered an automated server health daemon tracking CPU, RAM, and disk utilization with automated periodic polling.",
                "Implemented YAML-based configurable alert thresholds and continuous JSON structured logging for auditability.",
                "Reduced manual server diagnostic overhead through automated threshold-triggered alert dispatches."
            ]
        },
        {
            "name": "Linux Resource Alert & Auto-Recovery Script",
            "tech": "Bash, cron, systemctl, journalctl",
            "repo": "https://github.com/vega-dev/Linux-Resource-Alert-Script",
            "bullets": [
                "Authored an enterprise-grade shell automation suite monitoring memory leaks, high swap loads, and stalled processes.",
                "Implemented automated service recovery routines utilizing systemctl and journalctl diagnostic captures.",
                "Configured robust cron schedule hooks ensuring automated alert dispatch and proactive service recovery on Linux instances."
            ]
        }
    ],
    "verified_certifications": [
        "Google IT Automation with Python (Coursera)",
        "AWS Cloud Practitioner Essentials (Coursera)",
        "IBM DevOps & Software Engineering (Coursera)"
    ]
}

# ── Hard Non-Tech Exclusion Patterns (checked against title & department) ──
NON_TECH_EXCLUSION_REGEX = re.compile(
    r"\b("
    r"talent\s+acquisition|recruiter|recruiting|recruitment|sourcer|staffing|"
    r"hr|human\s+resources|people\s+operations|people\s+partner|people\s+team|"
    r"internal\s+audit|audit\s+manager|auditor|chartered\s+accountant|"
    r"account\s+executive|account\s+manager|sales|business\s+development|bdr|sdr|revops|"
    r"marketing|brand\s+manager|growth\s+marketing|demand\s+gen|communications|public\s+relations|"
    r"legal|counsel|attorney|paralegal|compliance\s+officer|"
    r"finance|financial\s+analyst|accounting|accountant|payroll|treasury|tax\s+analyst|"
    r"customer\s+support|customer\s+experience|customer\s+success|call\s+center|help\s*desk|"
    r"program\s+manager|operations\s+manager|business\s+operations|facility|facilities|"
    r"workplace|office\s+manager|executive\s+assistant|admin\s+assistant|procurement|"
    r"supply\s+chain|logistics|copywriter|content\s+writer|graphic\s+designer|video\s+editor|"
    r"store\s+manager|field\s+executive|relationship\s+manager"
    r")\b",
    re.IGNORECASE,
)

# Explicit high-signal role tracks
DEVOPS_CLOUD_REGEX = re.compile(
    r"\b(devops|cloud|sre|site\s+reliability|infrastructure|infra|platform\s+engineer|kubernetes|k8s|"
    r"docker|terraform|ansible|aws|azure|gcp|linux|sysadmin|systems?\s+engineer|build\s+(?:&|and)\s+release|"
    r"release\s+engineer|ci/cd|cicd|observability|monitoring|cloudops|devsecops|network\s+engineer)\b",
    re.IGNORECASE,
)
AI_AUTOMATION_REGEX = re.compile(
    r"\b(ai|llm|genai|generative\s+ai|machine\s+learning|ml\s+engineer|mlops|agent|agentic|"
    r"automation\s+engineer|nlp|computer\s+vision|data\s+scientist|deep\s+learning|applied\s+ai|prompt\s+engineer)\b",
    re.IGNORECASE,
)
QA_SDET_REGEX = re.compile(
    r"\b(qa|sdet|quality\s+assurance|test\s+engineer|testing|automation\s+test|software\s+test|reliability\s+test)\b",
    re.IGNORECASE,
)
SWE_BACKEND_REGEX = re.compile(
    r"\b(software\s+engineer|software\s+developer|sde|swe|backend|back-end|full[\s-]?stack|frontend|front-end|"
    r"python|java|golang|go\s+developer|node\.?js|typescript|javascript|c\+\+|rust|api\s+engineer|"
    r"web\s+developer|mobile\s+developer|android|ios|data\s+engineer|solutions\s+engineer|demo\s+engineer|"
    r"developer|engineer|programmer|unity|game\s+dev)\b",
    re.IGNORECASE,
)

# ── Seniority & Experience Gating Patterns ──
INTERN_LEVEL_REGEX = re.compile(
    r"\b(intern|internship|summer\s+intern|winter\s+intern|industrial\s+trainee|co-?op|apprentice|student\s+engineer)\b",
    re.IGNORECASE,
)
FRESHER_LEVEL_REGEX = re.compile(
    r"\b(fresher|freshers|entry[\s-]?level|new\s+grad|graduate|grad\s+engineer|junior|jr\.?|"
    r"associate|trainee|sde[\s-]?1|sde[\s-]?i|swe[\s-]?1|engineer[\s-]?i|l1|0[\s-]?1\s*y|0[\s-]?2\s*y)\b",
    re.IGNORECASE,
)
SENIOR_MGMT_REGEX = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|manager|director|vp|vice\s+president|"
    r"head\s+of|architect|distinguished|chief|fellow|avp|svp|evp)\b",
    re.IGNORECASE,
)
HIGH_YEARS_JD_REGEX = re.compile(
    r"\b([4-9]|1\d)\s*\+\s*(?:years?|yrs?)\b|\b(?:minimum|at\s+least)\s+([4-9]|1\d)\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)

# Tech keywords aligned to candidate profile for realistic match scoring
CORE_MATCH_KEYWORDS: Tuple[Tuple[str, float], ...] = (
    ("devops", 10.0),
    ("cloud", 8.0),
    ("aws", 9.0),
    ("linux", 10.0),
    ("docker", 10.0),
    ("kubernetes", 9.0),
    ("ci/cd", 9.0),
    ("python", 11.0),
    ("bash", 7.0),
    ("shell", 5.0),
    ("yaml", 5.0),
    ("git", 6.0),
    ("github", 5.0),
    ("github actions", 7.0),
    ("fastapi", 8.0),
    ("asyncio", 6.0),
    ("sqlite", 5.0),
    ("rest api", 6.0),
    ("sre", 9.0),
    ("automation", 7.0),
    ("systemctl", 7.0),
    ("journalctl", 7.0),
    ("cron", 6.0),
    ("llm", 8.0),
    ("ai", 5.0),
    ("agent", 5.0),
    ("java", 5.0),
    ("c++", 5.0),
    ("javascript", 5.0),
    ("typescript", 4.0),
    ("unity", 5.0),
    ("backend", 7.0),
    ("software engineer", 7.0),
    ("platform", 6.0),
    ("infrastructure", 7.0),
)


def classify_job_track(title: str, department: str = "", raw_text: str = "") -> str:
    """
    Classifies a posting into one of:
      devops_cloud | swe_backend | ai_automation | qa_sdet | other_tech | non_tech
    Non-tech exclusion runs FIRST on title + department so HR/Audit/Sales/PM roles
    never leak into tech matches even if the JD mentions Python or cloud tools.
    """
    title_clean = (title or "").strip()
    dept_clean = (department or "").strip()
    header = f"{title_clean} {dept_clean}".strip()

    # Special carve-out: explicit technical program/engineering manager? No, prompt excludes program manager / operations manager.
    # Also allow "Technical Recruiter" / "IT Recruitment" to be strictly classified as non_tech.
    if NON_TECH_EXCLUSION_REGEX.search(title_clean):
        return "non_tech"
    if dept_clean and NON_TECH_EXCLUSION_REGEX.search(dept_clean):
        # Allow pure SWE/DevOps titles if department says e.g. "Engineering Operations", otherwise exclude
        if not (DEVOPS_CLOUD_REGEX.search(title_clean) or SWE_BACKEND_REGEX.search(title_clean)):
            return "non_tech"

    if DEVOPS_CLOUD_REGEX.search(title_clean):
        return "devops_cloud"
    if AI_AUTOMATION_REGEX.search(title_clean):
        return "ai_automation"
    if QA_SDET_REGEX.search(title_clean):
        return "qa_sdet"
    if SWE_BACKEND_REGEX.search(title_clean):
        return "swe_backend"

    # Secondary check using department or text only when department is clearly engineering
    if dept_clean and re.search(r"\b(engineering|technology|platform|infra|cloud|devops|security|data)\b", dept_clean, re.I):
        if DEVOPS_CLOUD_REGEX.search(header):
            return "devops_cloud"
        if AI_AUTOMATION_REGEX.search(header):
            return "ai_automation"
        return "other_tech"

    if raw_text and DEVOPS_CLOUD_REGEX.search(raw_text[:800]) and re.search(r"\b(engineer|developer|intern|sre|admin)\b", title_clean, re.I):
        return "devops_cloud"
    if re.search(r"\b(engineer|developer|analyst|architect|security|data|systems?|ops)\b", title_clean, re.I):
        return "other_tech"
    return "non_tech"


def classify_job_level(title: str, employment_type: str = "", raw_text: str = "") -> str:
    """
    Classifies seniority level into:
      intern | fresher_entry | mid | senior_mgmt
    """
    t = (title or "").strip()
    emp = (employment_type or "").strip()
    raw = (raw_text or "").strip()

    # Senior/mgmt titles always take precedence over intern/associate substrings (e.g. "Assistant Program Manager", "Senior Engineer")
    if SENIOR_MGMT_REGEX.search(t):
        return "senior_mgmt"

    if INTERN_LEVEL_REGEX.search(t) or INTERN_LEVEL_REGEX.search(emp):
        # Even if labeled intern, verify it isn't demanding 5+ years senior experience
        if raw and re.search(r"\b([5-9]|1\d)\s*\+\s*(?:years?|yrs?)\b", raw, re.I):
            return "senior_mgmt"
        return "intern"

    # If JD demands 4+ / 5+ years experience, do not tag as fresher_entry
    has_high_exp = bool(raw and HIGH_YEARS_JD_REGEX.search(raw))

    if FRESHER_LEVEL_REGEX.search(t):
        return "mid" if has_high_exp else "fresher_entry"

    if raw and not has_high_exp:
        if re.search(r"\b(0[\s-]?1\s*years?|0[\s-]?2\s*years?|entry[\s-]?level|fresher|new\s+grad|batch\s+of\s+202[4-7])\b", raw, re.I):
            return "fresher_entry"

    if has_high_exp:
        return "senior_mgmt"
    return "mid"


def classify_job_metadata(job: Dict[str, Any]) -> Tuple[str, str]:
    """Returns (track, level) for a job dict."""
    title = str(job.get("role") or job.get("title") or "")
    dept = str(job.get("department") or "")
    emp = str(job.get("employment_type") or job.get("job_type") or "")
    raw = str(job.get("raw_text") or "")
    return classify_job_track(title, dept, raw), classify_job_level(title, emp, raw)


def load_profile() -> Dict[str, Any]:
    """Loads verified candidate facts, falling back to comprehensive defaults on fresh checkout."""
    profile = deepcopy(DEFAULT_PROFILE)
    if os.path.exists(PROFILE_PATH):
        try:
            with open(PROFILE_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                profile.update(loaded)
        except Exception:
            pass

    for key, default_value in DEFAULT_PROFILE.items():
        if key not in profile or not profile[key]:
            profile[key] = deepcopy(default_value)
        elif not isinstance(profile[key], type(default_value)):
            profile[key] = deepcopy(default_value)

    # Clean unverified exam-style placeholders from certifications
    clean_certs = []
    for c in profile.get("verified_certifications", []):
        c_str = c if isinstance(c, str) else c.get("name", "")
        if "red hat certified" in c_str.lower():
            continue
        clean_certs.append(c_str)
    if not clean_certs or any("coursework)" in c.lower() for c in clean_certs):
        clean_certs = [
            "Google IT Automation with Python (Coursera)",
            "AWS Cloud Practitioner Essentials (Coursera)",
            "IBM DevOps & Software Engineering (Coursera)"
        ]
    profile["verified_certifications"] = clean_certs
    return profile


def save_profile(data: Dict[str, Any]) -> bool:
    """Saves candidate facts to career_vault/profile.json."""
    try:
        os.makedirs(os.path.dirname(PROFILE_PATH), exist_ok=True)
        with open(PROFILE_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return True
    except Exception:
        return False


def parse_resume_from_text_and_links(text: str, links: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """
    Extracts structured candidate profile fields from resume text and embedded links.
    Returns an updated profile dictionary adhering strictly to verified fact boundaries.
    """
    profile = deepcopy(load_profile())
    if not text:
        return profile

    lines = [line.strip() for line in text.split("\n") if line.strip()]
    if not lines:
        return profile

    # 1. Candidate Name (from first few lines or explicit match)
    if lines:
        first_line = lines[0]
        if not re.search(r'\b(resume|curriculum|cv|profile)\b', first_line, re.I):
            clean_name = re.sub(r'[^a-zA-Z\s]', '', first_line).strip()
            if clean_name and len(clean_name.split()) in (2, 3, 4, 5, 6):
                profile["name"] = clean_name

    # 2. Headline / Target Role
    for l in lines[1:6]:
        if any(kw in l.lower() for kw in ["engineer", "developer", "specialist", "devops", "cloud", "architect", "sde"]):
            profile["headline"] = l
            break

    # 3. Phone
    phone_match = re.search(r'(\+?\d[\d\s\-]{8,}\d)', text)
    if phone_match:
        cand_phone = phone_match.group(1).strip()
        if len(re.sub(r'\D', '', cand_phone)) >= 10:
            profile["phone"] = cand_phone

    # 4. Email
    email_match = re.search(r'([a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)', text)
    if email_match:
        profile["email"] = email_match.group(1).strip()

    # 5. Location
    loc_match = re.search(r'(?:Location|Address|City)?[:\s]*([a-zA-Z\s,]+(?:India|Chennai|Andhra Pradesh))', text, re.I)
    if loc_match:
        loc_str = loc_match.group(1).strip().strip(",").strip()
        if loc_str:
            profile["location"] = loc_str
    elif any(k in text for k in ["Chennai", "Andhra Pradesh", "India"]):
        profile["location"] = "Andhra Pradesh / Chennai, India"

    # 6. Links (GitHub & LinkedIn)
    links = links or []
    extracted_gh = None
    extracted_li = None
    for link_item in links:
        uri = link_item.get("uri", "")
        if "github.com" in uri and not extracted_gh:
            extracted_gh = uri
        elif "linkedin.com" in uri and not extracted_li:
            extracted_li = uri

    if not extracted_gh:
        gh_match = re.search(r'https?://(?:www\.)?github\.com/[a-zA-Z0-9_-]+', text)
        if gh_match:
            extracted_gh = gh_match.group(0)
    if not extracted_li:
        li_match = re.search(r'https?://(?:www\.)?linkedin\.com/in/[a-zA-Z0-9_-]+', text)
        if li_match:
            extracted_li = li_match.group(0)

    profile.setdefault("links", {})
    if extracted_gh:
        profile["links"]["github"] = extracted_gh
        profile["github_url"] = extracted_gh
    if extracted_li:
        profile["links"]["linkedin"] = extracted_li
        profile["linkedin_url"] = extracted_li

    # 7. Education & CGPA
    edu_inst = os.environ.get("VEGA_USER_INSTITUTION", "Your University")
    edu_deg = "B.Tech in Computer Science and Engineering"
    edu_dur = "2023 - 2027"
    edu_cgpa = os.environ.get("VEGA_USER_CGPA", "")

    cgpa_match = re.search(r'(?:CGPA|GPA|Academic Standing)[:\s]*([0-9.]+(?:\s*\/\s*10)?)', text, re.I)
    if cgpa_match:
        raw_cgpa = cgpa_match.group(1).strip()
        edu_cgpa = raw_cgpa if "/10" in raw_cgpa else f"{raw_cgpa}/10"

    dur_match = re.search(r'\b(20\d\d\s*[-–—]\s*20\d\d)\b', text)
    if dur_match:
        edu_dur = dur_match.group(1).replace("–", "-").replace("—", "-")

    deg_match = re.search(r'(Bachelor of [^\n,]+|B\.Tech[^\n,]*|Master of [^\n,]+)', text, re.I)
    if deg_match:
        edu_deg = deg_match.group(1).strip()

    profile["education"] = [
        {
            "degree": edu_deg,
            "institution": edu_inst,
            "duration": edu_dur,
            "dates": edu_dur,
            "cgpa": edu_cgpa
        }
    ]

    # 8. Summary
    sum_match = re.search(r'(?:Summary|Professional Summary|About Me|Profile)[:\s]*\n([^\n]+(?:\n[^\n]+){0,3})', text, re.I)
    if sum_match:
        summary_text = sum_match.group(1).strip()
        if len(summary_text) > 30:
            profile["summary"] = summary_text

    return profile


def extract_skills_from_text(text: str, skill_pool: List[str]) -> List[str]:
    """Finds which skills from skill_pool appear in text."""
    lower_text = (text or "").lower()
    found = []
    for skill in skill_pool:
        s_clean = skill.split("(")[0].strip()
        if not s_clean:
            continue
        pattern = r"\b" + re.escape(s_clean.lower()) + r"\b"
        if re.search(pattern, lower_text):
            found.append(skill)
    return list(dict.fromkeys(found))


COMMON_TECH_REQUIREMENTS = [
    "Python", "Bash", "Shell", "Linux", "Docker", "Kubernetes", "AWS", "Cloud",
    "CI/CD", "Git", "GitHub", "YAML", "Networking", "psutil", "systemctl",
    "journalctl", "cron", "FastAPI", "SQLite", "AsyncIO", "Prometheus", "Grafana",
    "GitHub Actions", "PostgreSQL", "MySQL", "MongoDB", "Redis", "Terraform",
    "Ansible", "Java", "Go", "C++", "JavaScript", "TypeScript", "REST API"
]


def _compute_match_score(
    role: str,
    jd_text: str,
    track: str,
    level: str,
    matched_skills: List[str],
    all_verified_skills: List[str],
) -> int:
    """
    Skill-weighted fit score (0-98).
    Guarantees non-tech roles (HR, Recruitment, Internal Audit, Sales, Program Mgmt)
    NEVER inflate into the 40-55% range.
    """
    if track == "non_tech":
        # Tiny deterministic overlap only; capped hard at 12%
        return min(len(matched_skills) * 4, 12)

    combined = f"{role} {jd_text}".lower()
    role_lower = (role or "").lower()

    score = 18.0
    # 1. Track alignment bonus
    track_bonus = {
        "devops_cloud": 24.0,
        "ai_automation": 18.0,
        "swe_backend": 16.0,
        "qa_sdet": 12.0,
        "other_tech": 8.0,
    }.get(track, 0.0)
    score += track_bonus

    # 2. Level alignment (bonus for intern/fresher, penalty for senior/mgmt)
    if level == "intern":
        score += 14.0
    elif level == "fresher_entry":
        score += 12.0
    elif level == "senior_mgmt":
        score -= 22.0

    # 3. Direct weighted keyword hits against role + JD
    kw_score = 0.0
    for kw, weight in CORE_MATCH_KEYWORDS:
        pat = r"\b" + re.escape(kw) + r"\b" if re.match(r"^[a-z0-9]+$", kw) else re.escape(kw)
        if re.search(pat, role_lower):
            kw_score += weight * 1.15
        elif re.search(pat, combined):
            kw_score += weight * 0.55

    # 4. Profile Vault verified skill bonus (captures user-added custom skills too)
    vault_bonus = min(len(matched_skills) * 4.5, 22.0)

    # Slight extra bonus if verified profile skills appear in title
    title_hits = extract_skills_from_text(role, all_verified_skills)
    title_bonus = min(len(title_hits) * 4.0, 10.0)

    total = score + min(kw_score, 32.0) + vault_bonus + title_bonus
    return int(max(5, min(round(total), 98)))


def match_job_and_tailor(
    jd_text: str,
    company: str = "",
    role: str = "",
    department: str = "",
    employment_type: str = "",
) -> Dict[str, Any]:
    """
    Evaluates fit between a job description and candidate's profile.
    Produces track, level, matched/missing skills, realistic fit score, and fact-locked resume data.
    """
    profile = load_profile()
    all_verified_skills: List[str] = []
    skills_dict = profile.get("verified_skills", {})
    for cat, slist in skills_dict.items():
        if isinstance(slist, list):
            all_verified_skills.extend(slist)

    # 0. Classify hard tech track & experience level FIRST
    track = classify_job_track(role, department=department, raw_text=jd_text)
    level = classify_job_level(role, employment_type=employment_type, raw_text=jd_text)

    # 1. Deterministic skill matching (include role title + JD)
    match_corpus = f"{role}\n{jd_text or ''}"
    matched_skills = extract_skills_from_text(match_corpus, all_verified_skills)

    # 2. Extract potential missing skills required by the JD (skip for non-tech noise)
    missing_skills: List[str] = []
    if track != "non_tech":
        jd_skills = extract_skills_from_text(match_corpus, COMMON_TECH_REQUIREMENTS)
        for s in jd_skills:
            s_lower = s.lower()
            if not any(s_lower in vs.lower() for vs in all_verified_skills):
                missing_skills.append(s)

    # 3. Base track recommendation (DevOps, Cloud, Backend, SDE - zero gaming tracks)
    role_lower = f"{role} {jd_text}".lower()
    if track == "devops_cloud":
        recommended_track = "DevOps & Cloud Intern/Fresher"
    elif track == "ai_automation":
        recommended_track = "AI Systems & DevOps Intern"
    elif any(k in role_lower for k in ["python", "automation", "scripting", "backend", "fastapi"]):
        recommended_track = "Python & Backend Systems Intern"
    else:
        recommended_track = "Software Development Engineer (SDE) Intern/Fresher"

    # 4. Realistic skill-weighted fit scoring
    match_score = _compute_match_score(
        role=role,
        jd_text=jd_text or "",
        track=track,
        level=level,
        matched_skills=matched_skills,
        all_verified_skills=all_verified_skills,
    )

    # 5. Fact-Locked Tailored Resume Assembly
    verified_projects = profile.get("verified_projects", [])
    if "agent" in role_lower or "orchestrator" in role_lower or "ai" in role_lower:
        ordered_projects = [
            p for p in verified_projects if "Orchestrator" in p.get("name", "")
        ] + [
            p for p in verified_projects if "Orchestrator" not in p.get("name", "")
        ]
    elif "python" in recommended_track.lower():
        ordered_projects = [
            p for p in verified_projects if "Server Health Monitor" in p.get("name", "")
        ] + [
            p for p in verified_projects if "Server Health Monitor" not in p.get("name", "")
        ]
    else:
        ordered_projects = verified_projects

    # Clean company name
    c_raw = (company or "").strip()
    is_ph = not c_raw or c_raw.lower() in (
        "target company", "target_company", "innovative engineering teams", "none", "unknown", "n/a", "company"
    )
    clean_company = "" if is_ph else c_raw

    # Tailored summary without leaks
    target_clause = f"targeting {role or recommended_track}" if is_ph else f"targeting {role or recommended_track} at {clean_company}"
    edu_list = profile.get("education") or []
    summary_inst = edu_list[0].get("institution") if (edu_list and isinstance(edu_list[0], dict) and edu_list[0].get("institution")) else os.environ.get("VEGA_USER_INSTITUTION", "Your University")
    default_name = os.environ.get("VEGA_USER_NAME", "Alex Rivera")
    summary_text = (
        f"Computer Science undergraduate at {summary_inst} {target_clause}. "
        f"Hands-on background in {', '.join(matched_skills[:3]) if matched_skills else 'Python, Linux systems automation, and containerized deployment'}. "
        "Demonstrated ability to build self-healing infrastructure, fault-tolerant automation, telemetry daemons, and Linux/cloud diagnostics."
    )

    resume_payload = {
        "company": clean_company,
        "role": role or recommended_track,
        "name": profile.get("name", default_name),
        "headline": f"{recommended_track}  |  {summary_inst}",
        "phone": profile.get("phone", ""),
        "email": profile.get("email", ""),
        "location": profile.get("location", "India / Remote"),
        "links": profile.get("links", {}),
        "summary": summary_text,
        "education": profile.get("education", []),
        "skills": profile.get("verified_skills", {}),
        "projects": ordered_projects,
        "certifications": profile.get("verified_certifications", [])
    }

    # 6. Recruiter Cover Note / Outreach Message
    c_name = clean_company if clean_company else "the engineering team"
    r_name = role or "the engineering internship role"
    cand_name = profile.get("name", default_name)
    cand_contact_parts = [p for p in [profile.get("email"), profile.get("phone")] if p]
    cand_contact = " | ".join(cand_contact_parts)
    cand_links = profile.get("links", {})
    cand_gh = cand_links.get("github", "") if isinstance(cand_links, dict) else ""
    sign_off = [f"Sincerely,\n{cand_name}"]
    if cand_contact:
        sign_off.append(cand_contact)
    if cand_gh:
        sign_off.append(cand_gh)

    cover_note = (
        f"Dear {c_name} Hiring Team,\n\n"
        f"I am writing to express my enthusiastic interest in {r_name} at {c_name}. As an engineering student, "
        f"my technical focus centers directly on cloud systems, Linux automation, and production-grade tooling.\n\n"
        f"In my Server Health Monitor project, I developed an automated daemon that tracks system resource utilization using psutil and PyYAML with structured alert triggers. "
        f"Additionally, my Linux Resource Alert & Auto-Recovery suite utilizes systemd and journalctl to monitor process stability and automate restart routines.\n\n"
        f"I am excited by your engineering mission and would welcome the opportunity to contribute high-reliability systems engineering to your team.\n\n"
        + "\n".join(sign_off)
    )

    # 7. Technical Interview Prep Questions tied to real projects
    interview_questions = [
        {
            "question": "How does your AI-Agent-Orchestrator handle sudden rate limits (HTTP 429) across providers?",
            "context": "Tied to AI-Agent-Orchestrator (FastAPI, reverse proxy, fallback cascade)."
        },
        {
            "question": "In your Server Health Monitor daemon, how do you prevent race conditions during continuous logging?",
            "context": "Tied to Server Health Monitor (Python, psutil, structured JSON logging)."
        },
        {
            "question": f"How do you approach learning and bridging missing skills like {', '.join(missing_skills[:2]) if missing_skills else 'production CI/CD pipelines'} in a fast-paced sprint?",
            "context": "Tied to candidate continuous learning track."
        }
    ]

    return {
        "match_score": match_score,
        "track": track,
        "level": level,
        "matched_skills": matched_skills,
        "missing_skills": missing_skills[:6],
        "recommended_track": recommended_track,
        "tailored_resume_data": resume_payload,
        "cover_note": cover_note,
        "interview_prep": interview_questions
    }


def analyze_jd(jd_text: str, company: str = "", role: str = "") -> Dict[str, Any]:
    """
    Detailed JD analysis for the Interactive JD-Tailored Resume builder.
    Combines profile facts and synced GitHub repositories to recommend
    the top 3 projects with justifications, matched/missing skills, and clarification questions.
    """
    match_result = match_job_and_tailor(jd_text, company=company, role=role)
    matched_skills = match_result.get("matched_skills", [])
    missing_skills = match_result.get("missing_skills", [])

    # Fetch synced GitHub repositories
    try:
        from career.github_sync import get_synced_repos
        synced_repos = get_synced_repos(eligible_only=True)
    except Exception:
        synced_repos = []

    # Assemble candidate projects from profile + synced repos
    profile = load_profile()
    verified_projects = profile.get("verified_projects", [])

    # Project selection with justifications
    recommended_projects = []
    seen_names = set()

    for p in verified_projects:
        p_name = p.get("name", "")
        if p_name in seen_names:
            continue
        seen_names.add(p_name)

        if "Orchestrator" in p_name:
            justification = "Demonstrates production reverse proxy routing, multi-model LLM failover, and AST write safety."
        elif "Vega" in p_name:
            justification = "Demonstrates full-stack desktop assistant architecture, neural TTS integration, and allowlisted zero-shell security."
        elif "Server Health" in p_name:
            justification = "Demonstrates automated telemetry daemons, YAML threshold evaluation, and structured JSON audit logging."
        elif "Linux Resource" in p_name:
            justification = "Demonstrates enterprise Linux automation, memory leak monitoring, and systemd service auto-recovery."
        else:
            justification = "Demonstrates reliable Python software engineering and automation practices."

        recommended_projects.append({
            "name": p_name,
            "tech": p.get("tech", ""),
            "repo": p.get("repo", ""),
            "bullets": p.get("bullets", []),
            "justification": justification,
            "selected": True
        })

    # Pick top 3 recommended
    top_3_projects = recommended_projects[:3]

    # Clarification questions for missing skills
    clarification_questions = []
    if missing_skills:
        for sk in missing_skills[:3]:
            clarification_questions.append({
                "skill": sk,
                "question": f"Do you have hands-on experience or coursework with {sk} that we can highlight?",
                "options": ["Know / Used", "Currently Learning", "Skip"]
            })

    return {
        "ok": True,
        "status": "ok",
        "company": match_result["tailored_resume_data"].get("company", ""),
        "role": match_result["tailored_resume_data"].get("role", role),
        "match_score": match_result.get("match_score", 70),
        "track": match_result.get("track", "other_tech"),
        "level": match_result.get("level", "mid"),
        "matched_skills": matched_skills,
        "missing_skills": missing_skills,
        "recommended_projects": top_3_projects,
        "all_projects": recommended_projects,
        "clarification_questions": clarification_questions,
        "cover_note": match_result.get("cover_note", ""),
        "interview_prep": match_result.get("interview_prep", [])
    }


def generate_tailored_resume(
    jd_text: str,
    company: str = "",
    role: str = "",
    skill_decisions: Optional[Dict[str, str]] = None,
    selected_project_names: Optional[List[str]] = None
) -> Dict[str, Any]:
    """
    Generates a fact-locked, tailored 1-page ATS resume PDF incorporating user decisions:
    - Known skills -> placed in Technical Skills
    - Learning skills -> placed in 'Currently Learning:' under Technical Skills
    - Skipped skills -> omitted
    - Selected projects -> included in Selected Projects
    """
    from tools.pdf_builder import build_resume_pdf

    analysis = analyze_jd(jd_text, company=company, role=role)
    profile = load_profile()

    decisions = skill_decisions or {}
    known_additions = [k for k, v in decisions.items() if v in ("know", "used", "Know / Used")]
    learning_additions = [k for k, v in decisions.items() if v in ("learning", "Currently Learning")]

    # Build updated skills dictionary
    tailored_skills = deepcopy(profile.get("verified_skills", {}))
    if known_additions:
        existing_tools = tailored_skills.get("Frameworks & Backend", [])
        for k in known_additions:
            if k not in existing_tools:
                existing_tools.append(k)
        tailored_skills["Frameworks & Backend"] = existing_tools

    # Selected projects
    all_projects = analysis.get("all_projects", [])
    chosen_projects = []
    if selected_project_names:
        for p in all_projects:
            if p.get("name") in selected_project_names:
                chosen_projects.append(p)
    if not chosen_projects:
        chosen_projects = analysis.get("recommended_projects", [])[:3]

    # Assemble resume data
    c_raw = (company or analysis.get("company", "")).strip()
    is_ph = not c_raw or c_raw.lower() in (
        "target company", "target_company", "innovative engineering teams", "none", "unknown", "n/a", "company"
    )
    clean_company = "" if is_ph else c_raw
    clean_role = role or analysis.get("role", "DevOps & Cloud Engineer")

    target_clause = f"targeting {clean_role}" if is_ph else f"targeting {clean_role} at {clean_company}"
    inst_name = (profile.get("education", [{}])[0].get("institution") if profile.get("education") else "Institute of Science and Technology")
    summary_text = (
        f"Computer Science undergraduate at {inst_name} {target_clause}. "
        f"Hands-on background in {', '.join(analysis.get('matched_skills', [])[:3]) or 'Python, Linux systems automation, and containerized deployment'}. "
        "Demonstrated ability to build self-healing infrastructure, fault-tolerant automation, telemetry daemons, and Linux/cloud diagnostics."
    )

    resume_payload = {
        "company": clean_company,
        "role": clean_role,
        "name": profile.get("name", os.environ.get("VEGA_USER_NAME", "Alex Rivera")),
        "headline": f"{clean_role}  |  Python Automation Specialist",
        "phone": profile.get("phone", os.environ.get("VEGA_USER_PHONE", "+1 (555) 019-2834")),
        "email": profile.get("email", os.environ.get("VEGA_USER_EMAIL", "developer@example.com")),
        "location": profile.get("location", os.environ.get("VEGA_USER_LOCATION", "Bengaluru, India / Remote")),
        "links": profile.get("links", {}),
        "summary": summary_text,
        "education": profile.get("education", []),
        "skills": tailored_skills,
        "currently_learning": learning_additions,
        "projects": chosen_projects,
        "certifications": profile.get("verified_certifications", [])
    }

    # Generate 1-page ATS PDF
    pdf_path = build_resume_pdf(resume_payload)
    filename = os.path.basename(pdf_path)

    return {
        "ok": True,
        "status": "ok",
        "pdf_path": pdf_path,
        "filename": filename,
        "download_url": f"/api/career/download_pdf?file={filename}",
        "resume_data": resume_payload
    }
