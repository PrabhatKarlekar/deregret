"""Deterministic pass/fail hard eligibility gates (never blended into fit score)."""

from __future__ import annotations

import re
from collections.abc import Iterable

from pydantic import Field

from jobagent.models import GateResults, JobPosting, StrictModel


class HardGatesConfig(StrictModel):
    allowed_locations: list[str] = Field(default_factory=list)
    allowed_work_modes: list[str] = Field(default_factory=list)
    allowed_employment_types: list[str] = Field(default_factory=list)
    excluded_seniority_keywords: list[str] = Field(default_factory=list)
    dealbreaker_phrases: list[str] = Field(default_factory=list)
    blacklisted_companies: list[str] = Field(default_factory=list)
    min_salary_inr: int | None = Field(default=None, ge=0)
    max_required_years_exp: int | None = Field(default=None, ge=0, le=30)
    exclude_intern_roles: bool = False
    exclude_remote_roles: bool = False
    engineering_only: bool = False
    allow_unknown_visa_fallback: bool = True


class Preferences(StrictModel):
    daily_application_cap: int = Field(default=20, ge=1, le=50)
    domain_delay_seconds: tuple[float, float] = (4.0, 9.0)
    auto_prepare_min_score: int = Field(default=80, ge=0, le=100)
    human_review_min_score: int = Field(default=65, ge=0, le=100)
    embed_similarity_min: float = Field(default=0.60, ge=0.0, le=1.0)
    target_titles: list[str] = Field(default_factory=list)
    hard_gates: HardGatesConfig = Field(default_factory=HardGatesConfig)


_VISA_AMBIGUITY_RE = re.compile(r"\b(visa|sponsorship|relocation|work permit)\b", re.IGNORECASE)
_REMOTE_WORD_RE = re.compile(r"\bremote\b", re.IGNORECASE)
_HYBRID_OR_ONSITE_RE = re.compile(r"\b(hybrid|onsite|on-site)\b", re.IGNORECASE)
_GLOBAL_REMOTE_SCOPE_RE = re.compile(r"\b(global|worldwide|anywhere)\b", re.IGNORECASE)
_INTERN_TITLE_RE = re.compile(r"\b(intern|internship|co-op)\b", re.IGNORECASE)
_ENG_TITLE_RE = re.compile(
    r"\b(engineer|engineering|developer|sde|swe|sre|sdet|architect|scientist|researcher"
    r"|devops|mlops|devsecops|secops|devrel|cybersecurity|cryptograph\w*|firmware|kernel\w*"
    r"|backend|back[- ]end|frontend|front[- ]end|full[- ]?stack|blockchain|distributed"
    r"|embedded|compiler|sysadmin|programmer|forward\s+deployed|agent\s+(?:product\s+)?builder"
    r"|test\s+lead|qa\s+lead|quality\s+analyst|quality\s+assurance)\b",
    re.IGNORECASE,
)
_NON_ENG_TITLE_RE = re.compile(
    r"\b(talent\s+acquisition|recruiter|hrbp|human\s+resources|collections?\s+manager"
    r"|credit\s+risk|risk\s+management|financial\s+analyst|accounts\s+receivable"
    r"|accounts\s+payable|internal\s+audit|procurement|field\s+sales|insurance\s+sales"
    r"|sales\s+lead|account\s+executive|business\s+development|gtm\s+lead"
    r"|campaign\s+management|growth\s+management|field\s+facilitator"
    r"|product\s+management|product\s+manager|product\s+trainer"
    r"|creative\s+content|motion\s+designer|graphic\s+designer|copywriter"
    r"|team\s+leader[- ]lrm|cst\s*[-\u2013]|data\s+analyst[- ]*\s*finance"
    r"|data\s+operations\s+manager|customer\s+experience\s+engineering)\b",
    re.IGNORECASE,
)
_MGMT_YOE_TAIL_RE = re.compile(
    r"^\s*(?:of\s+)?(?:(?:engineering|software|technical)\s+)?"
    r"(?:team\s+management|people\s+management|managing\s+(?:a\s+|an\s+|engineering\s+)?"
    r"(?:team|teams|engineers?|developers?|people)|direct\s+reports|mentoring)\b",
    re.IGNORECASE,
)
# Matches explicit minimum years in titles (e.g. "7+ Years", "8-12 yrs") or JD requirement phrases.
_YOE_RANGE_RE = re.compile(
    r"\b(\d{1,2})\s*(?:-|\u2013|to)\s*\d{1,2}\s*\+?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_YOE_PLUS_RE = re.compile(
    r"(?:minimum(?:\s+of)?|at\s+least|requires?)?\s*\b(\d{1,2})\s*\+\s*(?:years?|yrs?)\b"
    r"|(?:minimum(?:\s+of)?|at\s+least)\s+(\d{1,2})\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)


def extract_min_years_required(title: str, jd_text: str) -> int | None:
    """Return conservative minimum required YoE stated in title or JD requirements."""
    # Title takes precedence (e.g., "Software Engineer (4-9 years)" -> 4, "SRE 7+ Years" -> 7).
    m_range = _YOE_RANGE_RE.search(title)
    if m_range:
        return int(m_range.group(1))
    m_plus = _YOE_PLUS_RE.search(title)
    if m_plus:
        return int(m_plus.group(1) or m_plus.group(2))
    # Fallback: explicit "minimum/at least X years" or "X+ years" in JD requirements.
    # Exclude narrow team-management sub-bullets (e.g. "3+ years team management" alongside
    # "7+ years engineering experience") whenever non-management YoE statements are present.
    general_candidates: list[int] = []
    mgmt_candidates: list[int] = []
    for regex in (_YOE_RANGE_RE, _YOE_PLUS_RE):
        for m in regex.finditer(jd_text):
            val = int(m.group(1) or (m.group(2) if m.lastindex and m.lastindex >= 2 else 0))
            if val <= 0 or val > 20:
                continue
            tail = jd_text[m.end() : m.end() + 70]
            if _MGMT_YOE_TAIL_RE.search(tail):
                mgmt_candidates.append(val)
            else:
                general_candidates.append(val)
    if general_candidates:
        return min(general_candidates)
    return min(mgmt_candidates) if mgmt_candidates else None


def is_engineering_title(title: str) -> bool:
    """Conservative filter keeping technical IC/engineering titles and dropping GTM/HR/Ops noise."""
    t = title.strip()
    if not t:
        return False
    if _NON_ENG_TITLE_RE.search(t):
        return False
    return bool(_ENG_TITLE_RE.search(t))
_CITY_ALIASES: dict[str, tuple[str, ...]] = {
    "bengaluru": ("bangalore",),
    "bangalore": ("bengaluru",),
    "gurugram": ("gurgaon",),
    "gurgaon": ("gurugram",),
    "mumbai": ("bombay",),
    "bombay": ("mumbai",),
    "kolkata": ("calcutta",),
    "calcutta": ("kolkata",),
    "chennai": ("madras",),
    "madras": ("chennai",),
}


def _location_matches(job: JobPosting, allowed_locations: list[str]) -> bool:
    loc_lower = job.location.lower().strip()
    is_remote = job.work_mode == "remote" or bool(_REMOTE_WORD_RE.search(loc_lower))
    stripped_scope = re.sub(r"[\s,\-/()]+", " ", _REMOTE_WORD_RE.sub("", loc_lower)).strip()
    is_unqualified_remote = is_remote and (
        stripped_scope in {"", "unknown"} or bool(_GLOBAL_REMOTE_SCOPE_RE.fullmatch(stripped_scope))
    )
    for allowed in allowed_locations:
        loc_pref = allowed.lower().strip()
        if not loc_pref:
            continue
        if loc_pref.startswith("remote"):
            suffix = loc_pref.replace("remote", "", 1).strip(" -/,")
            if is_remote and (
                (not suffix and is_unqualified_remote)
                or (suffix and bool(re.search(rf"\b{re.escape(suffix)}\b", loc_lower)))
            ):
                return True
            continue
        candidates = (loc_pref, *_CITY_ALIASES.get(loc_pref, ()))
        # Word-boundary match prevents "india" from matching "Indiana, USA".
        if any(re.search(rf"\b{re.escape(c)}\b", loc_lower) for c in candidates):
            return True
    return False


def evaluate_hard_gates(
    job: JobPosting,
    prefs: Preferences,
    *,
    applied_job_keys: Iterable[str] = (),
) -> GateResults:
    """Evaluate hard pass/fail eligibility gates without guessing ambiguous items."""
    gates = prefs.hard_gates
    failed: list[str] = []
    unknown: list[str] = []

    if job.job_key in set(applied_job_keys):
        failed.append("already_applied")

    blacklisted = {c.lower().strip() for c in gates.blacklisted_companies}
    if job.company.lower().strip() in blacklisted:
        failed.append(f"blacklisted_company:{job.company}")

    for kw in gates.excluded_seniority_keywords:
        pattern = re.compile(rf"\b{re.escape(kw.strip())}\b", re.IGNORECASE)
        if pattern.search(job.title):
            failed.append(f"excluded_seniority:{kw}")

    if gates.exclude_intern_roles and _INTERN_TITLE_RE.search(job.title):
        failed.append("excluded_intern_role")

    if gates.engineering_only and not is_engineering_title(job.title):
        failed.append("non_engineering_title")

    if gates.exclude_remote_roles and (
        job.work_mode == "remote"
        or (
            _REMOTE_WORD_RE.search(job.location)
            and not _HYBRID_OR_ONSITE_RE.search(job.location)
        )
    ):
        failed.append("excluded_remote_role")

    if gates.max_required_years_exp is not None:
        min_yoe = extract_min_years_required(job.title, job.jd_text)
        if min_yoe is not None and min_yoe > gates.max_required_years_exp:
            failed.append(f"yoe_above_cap:{min_yoe}>{gates.max_required_years_exp}")

    jd_lower = job.jd_text.lower()
    for phrase in gates.dealbreaker_phrases:
        if phrase.lower().strip() in jd_lower:
            failed.append(f"dealbreaker:{phrase}")

    if gates.allowed_work_modes and job.work_mode != "unknown":
        allowed_modes = {m.lower() for m in gates.allowed_work_modes}
        if job.work_mode.lower() not in allowed_modes:
            failed.append(f"work_mode:{job.work_mode}")

    if gates.allowed_employment_types and job.employment_type != "unknown":
        allowed_types = {t.lower() for t in gates.allowed_employment_types}
        if job.employment_type.lower() not in allowed_types:
            failed.append(f"employment_type:{job.employment_type}")

    if (
        gates.min_salary_inr is not None
        and job.currency
        and job.currency.upper() == "INR"
        and job.salary_max is not None
        and job.salary_max < gates.min_salary_inr
    ):
        failed.append(f"salary_below_floor:{int(job.salary_max)}<{gates.min_salary_inr}")

    if gates.allowed_locations:
        loc_ok = _location_matches(job, gates.allowed_locations)
        if not loc_ok:
            if gates.allow_unknown_visa_fallback and _VISA_AMBIGUITY_RE.search(
                f"{job.location} {job.jd_text}"
            ):
                unknown.append(f"ambiguous_location_or_visa:{job.location}")
            else:
                failed.append(f"location_disallowed:{job.location}")
        elif _VISA_AMBIGUITY_RE.search(job.location):
            unknown.append(f"ambiguous_location_or_visa:{job.location}")

    return GateResults(
        passed=not failed and not unknown,
        unknown_eligibility=bool(unknown) and not failed,
        failed_gates=failed,
        unknown_gates=unknown,
    )
