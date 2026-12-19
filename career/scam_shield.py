"""
Three-Signal Trust, Freshness & Scam Shield for Vega Career Hub v2.
ALWAYS separates:
  1. Trust / Scam Detection  -> LOW_RISK (ATS_VERIFIED / SAFE), VERIFY_MANUALLY, HIGH_RISK (strictly real scams)
  2. Freshness / Ghost Age   -> FRESH (<=7d), ACTIVE (8-35d), AGING (36-45d), STALE (>45d, Possible Ghost), UNKNOWN_AGE
  3. Role Relevance / Fit    -> handled by career.matcher (track, level, match_score)

Direct official public ATS postings (Greenhouse, Lever, Ashby, SmartRecruiters, Workable)
are NEVER placed in Fake / Quarantined merely for omitted salary, terse JDs, or senior/non-tech roles.
"""

from datetime import datetime, timezone
import json
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from llm.engine import generate_for_task

OFFICIAL_ATS_DOMAINS: Tuple[str, ...] = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "smartrecruiters.com",
    "workable.com",
)

FRESH_MAX_DAYS = 7
ACTIVE_MAX_DAYS = 35
STALE_MIN_DAYS = 46  # > 45 days => STALE (Possible Ghost)

DETERMINISTIC_SCAM_PATTERNS = [
    # 1. Upfront Fee Traps & Security Deposits
    (
        r"\b(registration\s+fee|training\s+fee|security\s+deposit|processing\s+charge|refundable\s+amount|pay\s+(?:rs\.?|inr|\$)\s*\d+|placement\s+fee|paid\s+internship\s+fee|unpaid.*fee)\b",
        "Mandatory upfront fee, training charge, or security deposit required.",
        65,
        True,
    ),
    # 2. WhatsApp / Telegram Direct Hiring Traps
    (
        r"\b(contact\s+(?:us\s+)?on\s+whatsapp|whatsapp\s+only|wa\.me/|send\s+(?:resume|cv)\s+to\s+whatsapp|telegram\s+task|t\.me/|join\s+telegram|contact\s+hr\s+on\s+telegram|telegram\s+only)\b",
        "Informal WhatsApp/Telegram-only hiring channel with no official corporate contact.",
        45,
        True,
    ),
    # 3. URL Shorteners in Application Links
    (
        r"\b(bit\.ly|tinyurl\.com|t\.co|is\.gd|rb\.gy|cutt\.ly|shorturl\.at)/[a-zA-Z0-9_-]+",
        "Suspicious URL shortener hiding the actual destination domain.",
        30,
        False,
    ),
    # 4. Free Webmail Posing as Enterprise Recruiters
    (
        r"([a-zA-Z0-9_.-]+@(gmail|yahoo|outlook|hotmail)\.com)",
        "Free webmail address used instead of a verified corporate domain.",
        25,
        False,
    ),
    # 5. Guaranteed Daily Income / Task-based / MLM Scams
    (
        r"\b(earn\s+(?:rs\.?|inr|\$)\s*\d+\s*(?:daily|per\s+day)|like\s+and\s+subscribe\s+task|youtube\s+video\s+rating|part[\s-]?time\s+data\s+entry\s+without\s+experience|multi[\s-]?level\s+marketing|mlm\s+opportunity|recruit\s+friends\s+to\s+earn)\b",
        "Unrealistic daily task-based or MLM earning pitch typical of fraud rings.",
        55,
        True,
    ),
]

ENTERPRISE_NAMES = [
    "infosys", "tcs", "tata consultancy", "wipro", "google", "microsoft",
    "amazon", "cognizant", "accenture", "ibm", "hcl", "meta", "apple",
]

SEVERE_SCAM_KEYWORDS = (
    "fee", "deposit", "whatsapp", "telegram", "mlm", "daily task", "click/review",
    "fraud", "pay rs", "pay inr", "crypto task", "money", "shortener", "impersonat",
)


def is_official_ats_url(url: str) -> bool:
    """Returns True strictly when the URL hostname matches a verified official ATS domain."""
    raw = (url or "").strip()
    if not raw or not raw.lower().startswith(("http://", "https://")):
        return False
    try:
        host = (urlparse(raw).hostname or "").lower().strip(".")
    except Exception:
        return False
    if not host:
        return False
    return any(host == domain or host.endswith("." + domain) for domain in OFFICIAL_ATS_DOMAINS)


def parse_posted_datetime(value: Any) -> Optional[datetime]:
    """Parses ISO-8601 strings, epoch seconds, or epoch milliseconds into timezone-aware UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        try:
            ts = float(value)
            if ts <= 0:
                return None
            # Millisecond epoch timestamps (e.g., Lever createdAt)
            if ts > 1e11:
                ts = ts / 1000.0
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None

    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return parse_posted_datetime(float(text))

    try:
        norm = text.replace("Z", "+00:00")
        dt = datetime.fromisoformat(norm)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def compute_freshness(posted_at: Any, now: Optional[datetime] = None) -> Dict[str, Any]:
    """
    Computes posting freshness independently from scam trust.
      - <= 7 days   -> FRESH
      - 8..35 days  -> ACTIVE
      - 36..45 days -> AGING
      - > 45 days   -> STALE (Possible Ghost)
      - unknown     -> UNKNOWN_AGE (never quarantined)
    """
    dt = parse_posted_datetime(posted_at)
    if dt is None:
        return {
            "freshness": "UNKNOWN_AGE",
            "age_days": None,
            "freshness_label": "Age Unknown",
            "is_stale": False,
        }

    ref_now = now if now is not None else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    age_days = max(0, int((ref_now - dt).total_seconds() // 86400))
    if age_days <= FRESH_MAX_DAYS:
        return {
            "freshness": "FRESH",
            "age_days": age_days,
            "freshness_label": f"New ({age_days}d)" if age_days > 0 else "New (today)",
            "is_stale": False,
        }
    if age_days <= ACTIVE_MAX_DAYS:
        return {
            "freshness": "ACTIVE",
            "age_days": age_days,
            "freshness_label": f"Active ({age_days}d)",
            "is_stale": False,
        }
    if age_days < STALE_MIN_DAYS:
        return {
            "freshness": "AGING",
            "age_days": age_days,
            "freshness_label": f"Aging ({age_days}d)",
            "is_stale": False,
        }
    return {
        "freshness": "STALE",
        "age_days": age_days,
        "freshness_label": f"Possible Ghost ({age_days}d)",
        "is_stale": True,
    }


def run_deterministic_rules(text: str, url: str = "") -> Tuple[int, List[str]]:
    """
    Executes fast regex rules across text and URL.
    Returns (scam_score, red_flags).
    """
    combined = f"{url}\n{text}".lower()
    red_flags: List[str] = []
    score = 0

    for pattern, description, weight, _is_severe in DETERMINISTIC_SCAM_PATTERNS:
        match = re.search(pattern, combined, re.IGNORECASE)
        if not match:
            continue

        if "@" in pattern:
            matched_email = match.group(1)
            claims_enterprise = any(ent in combined for ent in ENTERPRISE_NAMES)
            if claims_enterprise:
                red_flags.append(
                    f"Enterprise scam: Free email ({matched_email}) claiming to represent major enterprise."
                )
                score += 55
            else:
                red_flags.append(
                    f"Free webmail contact: {matched_email} (prefer verified corporate domains)."
                )
                score += 25
        else:
            matched_str = match.group(0)
            red_flags.append(f"{description} (matched: '{matched_str}')")
            score += weight

    return min(score, 100), red_flags


def _has_real_scam_flag(flags: List[str]) -> bool:
    for f in flags or []:
        fl = str(f).lower()
        if any(kw in fl for kw in SEVERE_SCAM_KEYWORDS):
            return True
    return False


def run_llm_credibility_audit(text: str, company: str, role: str) -> Dict[str, Any]:
    """
    Second-stage LLM evaluation.
    Strictly focused on fraud/scam signals (NOT omitted salary, seniority, or non-tech titles).
    """
    prompt = f"""
You are a job-scam integrity auditor protecting college students and freshers from fraud.
Check ONLY for real scam/fraud indicators. Do NOT flag legitimate roles as scams just because
salary is omitted, the description is short, the role is senior, or it is non-technical.

Company: {company}
Role: {role}
Job Description Text:
\"\"\"
{text[:4000]}
\"\"\"

Fraud Criteria ONLY:
1. Upfront charges, paid training traps, registration/placement fees, equipment deposits.
2. WhatsApp/Telegram-only hiring tasks, crypto tasks, review-farm or MLM schemes.
3. Mismatched shady domains or free webmail impersonating a major enterprise.

Output strict JSON only with this schema:
{{
  "scam_score": <int 0-100>,
  "risk_level": "<LOW_RISK | VERIFY_MANUALLY | HIGH_RISK>",
  "red_flags": ["<evidence quote or concise fraud flag>"],
  "verification_tip": "<one practical sentence on how to verify this role>"
}}
"""
    try:
        res = generate_for_task(
            prompt=prompt,
            task_type="scam_shield",
            temperature=0.1,
        )
        if res.get("status") == "success" and res.get("content"):
            raw_content = res.get("content", "").strip()
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_content, flags=re.MULTILINE).strip()
            data = json.loads(cleaned)
            score = int(data.get("scam_score", 0))
            risk = data.get("risk_level", "LOW_RISK")
            flags = data.get("red_flags", [])
            tip = data.get("verification_tip", "Verify directly on the company's official career portal.")
            return {
                "scam_score": min(max(score, 0), 100),
                "risk_level": risk,
                "red_flags": flags if isinstance(flags, list) else [str(flags)],
                "verification_tip": tip,
                "provider": res.get("provider"),
                "model": res.get("model"),
            }
    except Exception:
        pass

    return {
        "scam_score": 0,
        "risk_level": "LOW_RISK",
        "red_flags": [],
        "verification_tip": "Verify this role directly on the company's official career portal.",
    }


def audit_job_listing(
    text: str,
    company: str = "",
    role: str = "",
    url: str = "",
    posted_at: Any = None,
    use_llm: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Three-Signal Scam Shield & Freshness pipeline.
    - Stage 1 (Deterministic) ALWAYS runs first.
    - Official public ATS postings (Greenhouse, Lever, Ashby, SmartRecruiters, Workable)
      with zero deterministic scam flags are marked LOW_RISK + trust_label='ATS_VERIFIED'
      immediately (never quarantined for missing salary or senior/non-tech titles, and
      saves LLM tokens during bulk ATS scans).
    - Non-ATS or suspicious postings run Stage 2 LLM credibility audit (unless use_llm=False).
    """
    clean_text = (text or "").strip()
    is_ats = is_official_ats_url(url)
    freshness_info = compute_freshness(posted_at)
    rule_score, rule_flags = run_deterministic_rules(clean_text, url)

    # 1. Explicit deterministic fraud => always quarantine (even if somehow on an ATS URL)
    if rule_score >= 60 or (
        any(kw in f.lower() for f in rule_flags for kw in ("upfront fee", "deposit", "whatsapp", "telegram", "mlm", "enterprise scam"))
    ):
        return {
            "risk_level": "HIGH_RISK",
            "trust_label": "QUARANTINED",
            "ats_verified": is_ats,
            "scam_score": min(max(rule_score, 65) + 15, 100),
            "red_flags": rule_flags,
            "verification_tip": "DO NOT PROCEED. This listing contains explicit scam patterns (fees/unverified channels).",
            "audited_by": "Stage 1 (Deterministic Rules)",
            **freshness_info,
        }

    # 2. Direct official public ATS posting with clean deterministic check => ATS_VERIFIED
    if is_ats and rule_score == 0:
        return {
            "risk_level": "LOW_RISK",
            "trust_label": "ATS_VERIFIED",
            "ats_verified": True,
            "scam_score": 0,
            "red_flags": [],
            "verification_tip": "Verified directly from the company's official public ATS feed.",
            "audited_by": "Stage 1 (Official ATS Verified)",
            **freshness_info,
        }

    # 3. Non-ATS (or minor deterministic warning on ATS): optional Stage 2 LLM check
    should_call_llm = (use_llm is True) or (use_llm is None and not is_ats)
    llm_result = (
        run_llm_credibility_audit(clean_text, company, role)
        if should_call_llm
        else {
            "scam_score": 0,
            "risk_level": "LOW_RISK",
            "red_flags": [],
            "verification_tip": "Verify directly on the company's official career portal.",
        }
    )

    combined_flags = list(dict.fromkeys(rule_flags + (llm_result.get("red_flags") or [])))
    final_score = max(rule_score, int(llm_result.get("scam_score", 0) or 0))
    has_real_fraud = _has_real_scam_flag(combined_flags)

    # Never quarantine an official ATS posting without concrete scam indicators
    if is_ats and not has_real_fraud:
        risk_level = "VERIFY_MANUALLY" if rule_flags else "LOW_RISK"
        trust_label = "ATS_VERIFIED" if risk_level == "LOW_RISK" else "VERIFY"
    elif final_score >= 70 or (llm_result.get("risk_level") == "HIGH_RISK" and has_real_fraud) or _has_real_scam_flag(rule_flags):
        risk_level = "HIGH_RISK"
        trust_label = "QUARANTINED"
    elif final_score >= 20 or len(combined_flags) > 0 or llm_result.get("risk_level") == "VERIFY_MANUALLY":
        risk_level = "VERIFY_MANUALLY"
        trust_label = "VERIFY"
    else:
        risk_level = "LOW_RISK"
        trust_label = "ATS_VERIFIED" if is_ats else "SAFE"

    audited_brain = llm_result.get("model") or ("Stage 1 Only" if not should_call_llm else "Gemini 3.8 Flash")
    return {
        "risk_level": risk_level,
        "trust_label": trust_label,
        "ats_verified": is_ats,
        "scam_score": final_score,
        "red_flags": combined_flags,
        "verification_tip": llm_result.get("verification_tip") or "Verify directly on the company's official career portal.",
        "audited_by": f"Stage 1 & Stage 2 (Rules + {audited_brain})",
        **freshness_info,
    }
