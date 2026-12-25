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
    loc_lower = job.location.lower()
    is_remote = job.work_mode == "remote" or bool(_REMOTE_WORD_RE.search(loc_lower))
    for allowed in allowed_locations:
        loc_pref = allowed.lower().strip()
        if not loc_pref:
            continue
        candidates = (loc_pref, *_CITY_ALIASES.get(loc_pref, ()))
        # Word-boundary match prevents "india" from matching "Indiana, USA".
        if any(re.search(rf"\b{re.escape(c)}\b", loc_lower) for c in candidates):
            return True
        if (
            loc_pref.startswith("remote")
            and is_remote
            and (
                loc_pref == "remote"
                or re.search(r"\bindia\b", loc_lower)
                or loc_lower in {"remote", "unknown"}
            )
        ):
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
            if _VISA_AMBIGUITY_RE.search(f"{job.location} {job.jd_text}"):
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
