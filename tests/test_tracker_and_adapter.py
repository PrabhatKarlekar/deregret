"""Tests for tracker ledger safety, corrections, funnel report, and Greenhouse mapping."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from jobagent.apply.greenhouse_adapter import (
    map_greenhouse_values,
    pick_fallback_option,
    verify_localhost_cdp,
    write_review_checklist,
)
from jobagent.db import connect_db, initialize_db
from jobagent.match.normalize import normalize_job
from jobagent.models import ApplicationStatus, MasterProfile
from jobagent.pipeline import fetch_review_queue, upsert_jobs
from jobagent.tracker import (
    build_funnel_report,
    list_active_corrections,
    record_application_status,
    save_user_correction,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_tracker_enforces_evidence_for_applied_and_builds_report(tmp_path: Path) -> None:
    db_path = tmp_path / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    try:
        job = normalize_job(
            {
                "source": "greenhouse",
                "company": "Acme",
                "title": "Systems Engineer",
                "location": "Pune, India",
                "canonical_apply_url": "https://boards.greenhouse.io/acme/jobs/123",
                "jd_text": "C, Rust, Linux.",
            }
        )
        upsert_jobs(conn, [job])

        # Attempting APPLIED without confirmation evidence must downgrade to SUBMITTED_PENDING.
        jid, effective = record_application_status(
            conn,
            job_ref="1",
            status=ApplicationStatus.APPLIED,
            evidence="",
        )
        assert jid == 1
        assert effective == ApplicationStatus.SUBMITTED_PENDING

        # With explicit evidence, APPLIED succeeds.
        _, effective2 = record_application_status(
            conn,
            job_ref="1",
            status=ApplicationStatus.APPLIED,
            evidence="Confirmation #GH-9988",
            follow_up_date="2027-01-02",
        )
        assert effective2 == ApplicationStatus.APPLIED

        cid = save_user_correction(
            conn,
            scope="resume_style",
            rule_text="Keep bullet metrics verbatim.",
        )
        assert cid == 1
        assert len(list_active_corrections(conn)) == 1

        rep = build_funnel_report(conn)
        assert rep.total_jobs == 1
        assert rep.by_status["APPLIED"] == 1
        assert rep.by_source["greenhouse"] == 1
        assert rep.top_companies_actionable == [("Acme", 1)]

        # Default review queue excludes ELIGIBILITY_UNKNOWN unless opted in.
        with conn:
            conn.execute("UPDATE jobs SET status = 'ELIGIBILITY_UNKNOWN' WHERE id = 1")
        assert fetch_review_queue(conn) == []
        assert len(fetch_review_queue(conn, include_unknown=True)) == 1
    finally:
        conn.close()


def test_greenhouse_adapter_guards_cdp_host_and_writes_checklist(tmp_path: Path) -> None:
    assert verify_localhost_cdp("http://127.0.0.1:9222/") == "http://127.0.0.1:9222"
    with pytest.raises(RuntimeError, match="non-loopback"):
        verify_localhost_cdp("http://0.0.0.0:9222")

    profile = MasterProfile.model_validate(
        yaml.safe_load((FIXTURES / "fake_profile.yaml").read_text(encoding="utf-8"))
    )
    vals = map_greenhouse_values(profile)
    assert vals["first_name"] == "Asha"
    assert vals["last_name"] == "Testuser"
    assert vals["email"] == "asha.test@example.invalid"

    job = normalize_job(
        {
            "source": "greenhouse",
            "company": "Acme",
            "title": "Rust Engineer",
            "location": "Pune, India",
            "canonical_apply_url": "https://boards.greenhouse.io/acme/jobs/123",
            "jd_text": "Rust.",
        }
    )
    checklist = write_review_checklist(
        tmp_path,
        job=job,
        filled_fields=["First Name", "Email"],
        flagged_fields=["Expected CTC"],
        resume_uploaded=True,
        screenshot_path=tmp_path / "screenshots" / "final_review.png",
    )
    content = checklist.read_text(encoding="utf-8")
    assert "Expected CTC" in content
    assert "Submit** manually" in content
    assert pick_fallback_option(["Harvard", "MIT", "Other"]) == "Other"
    assert pick_fallback_option(["Option A", "Not Applicable"]) == "Not Applicable"
    assert pick_fallback_option(["Option A", "Option B"]) is None
