"""Manual job posting import (compliance-safe default for LinkedIn, Naukri, and referrals)."""

from __future__ import annotations

from jobagent.match.normalize import normalize_job
from jobagent.models import JobPosting, JobSource


def build_manual_job(
    *,
    url: str,
    company: str,
    title: str,
    jd_text: str,
    location: str = "unknown",
    work_mode: str = "unknown",
    employment_type: str = "unknown",
    ats_req_id: str | None = None,
) -> JobPosting:
    """Create a validated JobPosting from user-supplied URL and job description text."""
    return normalize_job(
        {
            "source": JobSource.MANUAL.value,
            "source_url": url,
            "canonical_apply_url": url,
            "ats_req_id": ats_req_id,
            "company": company,
            "title": title,
            "location": location,
            "work_mode": work_mode,
            "employment_type": employment_type,
            "jd_text": jd_text,
        }
    )
