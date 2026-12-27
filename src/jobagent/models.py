"""Strict Pydantic v2 domain contracts shared across all pipeline stages."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

MAX_BULLET_CHARS = 200


class StrictModel(BaseModel):
    """Base schema rejecting unknown fields so drift fails fast."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class JobSource(StrEnum):
    HIRINGCAFE_MCP = "hiringcafe_mcp"
    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    ASHBY = "ashby"
    SMARTRECRUITERS = "smartrecruiters"
    WORKDAY = "workday"
    AMAZON_JOBS = "amazon_jobs"
    REMOTIVE = "remotive"
    ARBEITNOW = "arbeitnow"
    JOBSPY = "jobspy"
    MANUAL = "manual"


class AtsType(StrEnum):
    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    ASHBY = "ashby"
    SMARTRECRUITERS = "smartrecruiters"
    WORKDAY = "workday"
    CUSTOM = "custom"
    LINKEDIN = "linkedin"
    NAUKRI = "naukri"
    UNKNOWN = "unknown"


class ApplicationStatus(StrEnum):
    DISCOVERED = "DISCOVERED"
    FILTERED_OUT = "FILTERED_OUT"
    ELIGIBILITY_UNKNOWN = "ELIGIBILITY_UNKNOWN"
    REVIEW_QUEUE = "REVIEW_QUEUE"
    SHORTLISTED = "SHORTLISTED"
    PREPARED = "PREPARED"
    NEEDS_USER = "NEEDS_USER"
    SUBMITTED_PENDING = "SUBMITTED_PENDING"
    APPLIED = "APPLIED"
    OA = "OA"
    SCREEN = "SCREEN"
    INTERVIEW = "INTERVIEW"
    OFFER = "OFFER"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"
    STALE = "STALE"


class Confidentiality(StrEnum):
    PUBLIC = "public"
    ANONYMIZED = "anonymized"
    DO_NOT_SHARE = "do_not_share"


class JobPosting(StrictModel):
    """Normalized job posting from any permitted discovery source or manual import."""

    job_key: str = Field(min_length=1)
    soft_dup_hash: str = Field(min_length=16)
    source: JobSource
    source_url: HttpUrl | None = None
    canonical_apply_url: HttpUrl
    ats_type: AtsType = AtsType.UNKNOWN
    ats_req_id: str | None = None
    company: str = Field(min_length=1)
    title: str = Field(min_length=1)
    location: str = "unknown"
    work_mode: Literal["remote", "hybrid", "onsite", "unknown"] = "unknown"
    employment_type: Literal["full-time", "contract", "internship", "unknown"] = "unknown"
    seniority: str = "unknown"
    salary_min: float | None = Field(default=None, ge=0)
    salary_max: float | None = Field(default=None, ge=0)
    currency: str | None = None
    jd_text: str = Field(min_length=1)
    posted_at: datetime | None = None
    first_seen_at: datetime | None = None
    last_verified_at: datetime | None = None

    @model_validator(mode="after")
    def _check_salary_range(self) -> JobPosting:
        if (
            self.salary_min is not None
            and self.salary_max is not None
            and self.salary_max < self.salary_min
        ):
            raise ValueError("salary_max cannot be less than salary_min")
        return self


class CandidateIdentity(StrictModel):
    full_name: str = Field(min_length=1)
    email: str = Field(min_length=3)
    phone: str = Field(min_length=3)
    address_line_1: str = ""
    city: str = Field(min_length=1)
    state: str = ""
    postal_code: str = ""
    permanent_postal_code: str = ""
    country: str = Field(min_length=1)
    linkedin_url: str = ""
    github_url: str = ""
    portfolio_url: str = ""
    scholar_url: str = ""
    orcid_url: str = ""


class SensitiveConfirmations(StrictModel):
    citizenship: str = "USER_MUST_CONFIRM"
    authorized_countries: list[str] = Field(default_factory=list)
    requires_sponsorship_abroad: bool | Literal["USER_MUST_CONFIRM"] = "USER_MUST_CONFIRM"
    export_control_or_clearance: str = "USER_MUST_CONFIRM"
    relocation_willingness: str = "USER_MUST_CONFIRM"
    notice_period_days: int | Literal["USER_MUST_CONFIRM"] = "USER_MUST_CONFIRM"
    earliest_start_date: str = "USER_MUST_CONFIRM"
    current_ctc_inr: int | None = Field(default=None, ge=0)
    expected_ctc_inr: int | None = Field(default=None, ge=0)


class SkillsVerified(StrictModel):
    advanced: list[str] = Field(default_factory=list)
    intermediate: list[str] = Field(default_factory=list)
    familiar: list[str] = Field(default_factory=list)


class EducationEntry(StrictModel):
    degree: str = Field(min_length=1)
    institution: str = Field(min_length=1)
    graduation_year: str = Field(min_length=4)


class ProjectEntry(StrictModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    tech_stack: str = ""
    date: str = ""
    url: str = ""
    bullets: list[str] = Field(default_factory=list)
    confidentiality: Confidentiality = Confidentiality.PUBLIC


class PublicationEntry(StrictModel):
    title: str = Field(min_length=1)
    venue: str = ""
    year: str = ""
    status: str = ""


class CertificationEntry(StrictModel):
    issuer: str = Field(min_length=1)
    name: str = Field(min_length=1)
    date: str = ""


class MasterProfile(StrictModel):
    identity: CandidateIdentity
    sensitive_confirmations: SensitiveConfirmations
    skills_verified: SkillsVerified
    skill_categories: dict[str, list[str]] = Field(default_factory=dict)
    education: list[EducationEntry] = Field(default_factory=list)
    projects: list[ProjectEntry] = Field(default_factory=list)
    publications: list[PublicationEntry] = Field(default_factory=list)
    certifications: list[CertificationEntry] = Field(default_factory=list)


class ExperienceBullet(StrictModel):
    id: str = Field(min_length=1)
    focus: list[str] = Field(default_factory=list)
    text: str = Field(min_length=1, max_length=MAX_BULLET_CHARS)
    skills: list[str] = Field(default_factory=list)
    evidence: str = Field(min_length=1)
    metrics_verified: bool = False
    confidentiality: Confidentiality


class ExperienceEntry(StrictModel):
    id: str = Field(min_length=1)
    employer: str = Field(min_length=1)
    title: str = Field(min_length=1)
    start_date: str = Field(min_length=4)
    end_date: str = Field(min_length=4)
    location: str = Field(min_length=1)
    tools: list[str] = Field(default_factory=list)
    immutable_facts: list[str] = Field(default_factory=list)
    bullets: list[ExperienceBullet] = Field(default_factory=list)


class ExperienceBank(StrictModel):
    experiences: list[ExperienceEntry] = Field(default_factory=list)


class GateResults(StrictModel):
    passed: bool
    unknown_eligibility: bool = False
    failed_gates: list[str] = Field(default_factory=list)
    unknown_gates: list[str] = Field(default_factory=list)


class DimensionScores(StrictModel):
    """Weighted 100-point rubric matching Master Runbook Section 8.3."""

    core_skills: int = Field(ge=0, le=30)
    responsibilities: int = Field(ge=0, le=25)
    seniority_depth: int = Field(ge=0, le=15)
    domain_industry: int = Field(ge=0, le=10)
    education_certs: int = Field(ge=0, le=10)
    location_mode: int = Field(ge=0, le=5)
    compensation: int = Field(ge=0, le=5)

    @property
    def total(self) -> int:
        return (
            self.core_skills
            + self.responsibilities
            + self.seniority_depth
            + self.domain_industry
            + self.education_certs
            + self.location_mode
            + self.compensation
        )


class MatchResult(StrictModel):
    fit_score: int = Field(ge=0, le=100)
    dimension_scores: DimensionScores
    skills_matched: list[str] = Field(default_factory=list)
    skills_missing: list[str] = Field(default_factory=list)
    experience_gap_flag: bool = False
    experience_gap_reason: str = ""
    evidence_reasons: list[str] = Field(default_factory=list)
    dealbreakers: list[str] = Field(default_factory=list)
    tailoring_strategy: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_total(self) -> MatchResult:
        if self.fit_score != self.dimension_scores.total:
            raise ValueError(
                f"fit_score ({self.fit_score}) must equal sum of dimension_scores "
                f"({self.dimension_scores.total})"
            )
        return self


class EvidenceItem(StrictModel):
    generated_bullet: str = Field(min_length=1)
    source_exp_id: str = Field(min_length=1)
    source_bullet_id: str = Field(min_length=1)
    changes_made: str = ""


class EvidenceMap(StrictModel):
    job_key: str = Field(min_length=1)
    items: list[EvidenceItem] = Field(default_factory=list)


class AnswerBankEntry(StrictModel):
    question_normalized: str = Field(min_length=1)
    approved_answer: str = Field(min_length=1)
    scope: Literal["global", "platform", "company"] = "global"
    category: Literal[
        "logistics",
        "behavioral",
        "technical",
        "sensitive_always_ask",
    ]
    date_approved: str = Field(min_length=4)
    verified_by_user: bool = False


class UserCorrection(StrictModel):
    scope: Literal["resume_style", "skill_claim", "screening_answer", "filter_rule"]
    rule_text: str = Field(min_length=1)
    verified_by_user: bool = True
    active: bool = True


_PLACEHOLDER_MARKER = "replace_me"


def find_placeholder_fields(
    profile: MasterProfile,
    bank: ExperienceBank | None = None,
) -> list[str]:
    """Return dotted field names that still contain unpopulated REPLACE_ME placeholders."""
    flagged: list[str] = []
    ident = profile.identity
    for field_name in (
        "full_name",
        "email",
        "phone",
        "address_line_1",
        "city",
        "state",
        "country",
        "linkedin_url",
        "github_url",
        "portfolio_url",
        "scholar_url",
        "orcid_url",
    ):
        value = str(getattr(ident, field_name, ""))
        if _PLACEHOLDER_MARKER in value.lower():
            flagged.append(f"identity.{field_name}")

    if bank is not None:
        for exp in bank.experiences:
            for field_name in ("employer", "title", "location"):
                if _PLACEHOLDER_MARKER in str(getattr(exp, field_name, "")).lower():
                    flagged.append(f"experience.{exp.id}.{field_name}")
            for bullet in exp.bullets:
                if _PLACEHOLDER_MARKER in bullet.text.lower():
                    flagged.append(f"experience.{exp.id}.{bullet.id}.text")
    return flagged


def assert_no_placeholders(
    profile: MasterProfile,
    bank: ExperienceBank | None = None,
) -> None:
    """Raise ValueError if any identity/experience field still contains REPLACE_ME."""
    flagged = find_placeholder_fields(profile, bank)
    if flagged:
        raise ValueError(
            "Unpopulated REPLACE_ME placeholder(s) found in master vault: "
            + ", ".join(flagged)
            + ". Edit $JOBAGENT_HOME/master/ before running prepare/fill."
        )
