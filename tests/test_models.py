"""Tests for Pydantic domain contracts and synthetic fixtures."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from jobagent.models import (
    MAX_BULLET_CHARS,
    ApplicationStatus,
    Confidentiality,
    DimensionScores,
    ExperienceBank,
    ExperienceBullet,
    JobPosting,
    MasterProfile,
    MatchResult,
    assert_no_placeholders,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_fake_profile_and_experience_bank_validate() -> None:
    profile = MasterProfile.model_validate(
        yaml.safe_load((FIXTURES / "fake_profile.yaml").read_text(encoding="utf-8"))
    )
    bank = ExperienceBank.model_validate(
        yaml.safe_load((FIXTURES / "fake_experience_bank.yaml").read_text(encoding="utf-8"))
    )
    assert profile.identity.city == "Pune"
    assert any(
        bullet.confidentiality == Confidentiality.DO_NOT_SHARE
        for exp in bank.experiences
        for bullet in exp.bullets
    )


def test_sample_jobs_fixture_loads_and_preserves_distinct_reqs() -> None:
    raw_jobs = json.loads((FIXTURES / "sample_jobs.json").read_text(encoding="utf-8"))
    assert len(raw_jobs) == 10
    parsed = [
        JobPosting(
            job_key=f"{item['canonical_apply_url']}#{item.get('ats_req_id', '')}",
            soft_dup_hash="0" * 16,
            **{k: v for k, v in item.items() if k != "case"},
        )
        for item in raw_jobs
    ]
    assert parsed[0].canonical_apply_url == parsed[1].canonical_apply_url
    assert parsed[0].ats_req_id != parsed[2].ats_req_id
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" in parsed[7].jd_text


def test_match_result_rejects_mismatched_total_score() -> None:
    dims = DimensionScores(
        core_skills=25,
        responsibilities=20,
        seniority_depth=12,
        domain_industry=8,
        education_certs=9,
        location_mode=5,
        compensation=4,
    )
    assert dims.total == 83
    ok = MatchResult(fit_score=83, dimension_scores=dims)
    assert ok.fit_score == 83

    with pytest.raises(ValidationError):
        MatchResult(fit_score=95, dimension_scores=dims)


def test_salary_range_validation_and_extra_field_rejection() -> None:
    with pytest.raises(ValidationError):
        JobPosting(
            job_key="https://example.com/1",
            soft_dup_hash="a" * 16,
            source="manual",
            canonical_apply_url="https://example.com/1",
            company="Acme",
            title="Eng",
            jd_text="Desc",
            salary_min=200,
            salary_max=100,
        )

    with pytest.raises(ValidationError):
        DimensionScores(
            core_skills=10,
            responsibilities=10,
            seniority_depth=10,
            domain_industry=5,
            education_certs=5,
            location_mode=5,
            compensation=5,
            unexpected_field=99,  # type: ignore[call-arg]
        )


def test_application_status_separates_pending_from_applied() -> None:
    assert ApplicationStatus.SUBMITTED_PENDING != ApplicationStatus.APPLIED


def test_bullet_max_length_matches_constant_and_placeholder_guard() -> None:
    assert MAX_BULLET_CHARS == 200
    ok_bullet = ExperienceBullet(
        id="B1",
        text="a" * MAX_BULLET_CHARS,
        evidence="PR #1",
        confidentiality=Confidentiality.PUBLIC,
    )
    assert len(ok_bullet.text) == MAX_BULLET_CHARS

    with pytest.raises(ValidationError):
        ExperienceBullet(
            id="B2",
            text="a" * (MAX_BULLET_CHARS + 1),
            evidence="PR #2",
            confidentiality=Confidentiality.PUBLIC,
        )

    profile = MasterProfile.model_validate(
        yaml.safe_load((FIXTURES / "fake_profile.yaml").read_text(encoding="utf-8"))
    )
    assert_no_placeholders(profile)

    placeholder_profile = profile.model_copy(
        update={
            "identity": profile.identity.model_copy(
                update={"linkedin_url": "https://linkedin.com/in/replace_me"}
            )
        }
    )
    with pytest.raises(ValueError, match=r"identity\.linkedin_url"):
        assert_no_placeholders(placeholder_profile)
