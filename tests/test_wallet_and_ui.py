"""Offline tests for Candidate Wallet v1.0, outcome funnel conversion, and local Review UI."""

from __future__ import annotations

import hashlib
import json
import stat
import threading
from pathlib import Path

import httpx
import pytest
import yaml

from jobagent.db import connect_db, initialize_db
from jobagent.learning.qa_retriever import retrieve_verified_answer, upsert_qa_entry
from jobagent.match.normalize import normalize_job
from jobagent.models import (
    ApplicationStatus,
    Confidentiality,
    ExperienceBank,
    MasterProfile,
    ProjectEntry,
)
from jobagent.pipeline import upsert_jobs
from jobagent.review_ui import create_review_server, validate_loopback_host
from jobagent.tracker import build_funnel_report, record_application_status
from jobagent.wallet import (
    compute_file_sha256,
    export_candidate_wallet,
    write_wallet_json,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_candidate_wallet_v1_excludes_secrets_and_blocks_repo_export(tmp_path: Path) -> None:
    profile = MasterProfile.model_validate(
        yaml.safe_load((FIXTURES / "fake_profile.yaml").read_text(encoding="utf-8"))
    ).model_copy(
        update={
            "projects": [
                ProjectEntry(id="P1", name="Public Tool", bullets=["Built parser."]),
                ProjectEntry(
                    id="P2",
                    name="Secret Project",
                    confidentiality=Confidentiality.DO_NOT_SHARE,
                    bullets=["Internal only."],
                ),
            ]
        }
    )
    bank = ExperienceBank.model_validate(
        yaml.safe_load((FIXTURES / "fake_experience_bank.yaml").read_text(encoding="utf-8"))
    )

    sample_doc = tmp_path / "cert.pdf"
    sample_doc.write_bytes(b"synthetic cert bytes")
    assert compute_file_sha256(sample_doc) == hashlib.sha256(b"synthetic cert bytes").hexdigest()

    db_path = tmp_path / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    try:
        upsert_qa_entry(
            conn, question="Primary language?", approved_answer="Python", verified_by_user=True
        )
        upsert_qa_entry(
            conn, question="Draft Q?", approved_answer="Unverified draft", verified_by_user=False
        )
        wallet = export_candidate_wallet(profile, bank, conn)
    finally:
        conn.close()

    assert wallet.schema_version == "1.0"
    assert wallet.experiences[0].evidence_refs
    dumped = json.dumps(wallet.model_dump(mode="json"))
    assert "Secret Project" not in dumped
    assert "confidential internal fraud-rule" not in dumped
    assert "Unverified draft" not in dumped
    assert "Python" in dumped

    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    with pytest.raises(ValueError, match="code repo"):
        write_wallet_json(fake_repo / "wallet.json", wallet, forbidden_root=fake_repo)

    out_path = tmp_path / "vault" / "wallet_v1.json"
    saved = write_wallet_json(out_path, wallet, forbidden_root=fake_repo)
    assert saved.is_file()
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600


def test_outcome_funnel_counts_and_conversion_rates(tmp_path: Path) -> None:
    db_path = tmp_path / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    try:
        empty_rep = build_funnel_report(conn)
        assert empty_rep.outcome_funnel["APPLIED_TOTAL"] == 0
        assert empty_rep.conversion_rates["oa_rate"] == 0.0

        jobs = [
            normalize_job(
                {
                    "source": "greenhouse",
                    "company": f"Co{i}",
                    "title": f"Engineer {i}",
                    "location": "Pune, India",
                    "canonical_apply_url": f"https://boards.greenhouse.io/co{i}/jobs/{i}",
                    "jd_text": "Python and Linux.",
                }
            )
            for i in range(1, 5)
        ]
        upsert_jobs(conn, jobs)
        record_application_status(
            conn, job_ref="1", status=ApplicationStatus.APPLIED, evidence="Conf #1"
        )
        record_application_status(conn, job_ref="2", status=ApplicationStatus.OA)
        record_application_status(conn, job_ref="3", status=ApplicationStatus.SCREEN)
        record_application_status(conn, job_ref="4", status=ApplicationStatus.INTERVIEW)

        rep = build_funnel_report(conn)
        assert rep.outcome_funnel["APPLIED_TOTAL"] == 4
        assert rep.outcome_funnel["OA"] == 1
        assert rep.outcome_funnel["SCREEN"] == 1
        assert rep.outcome_funnel["INTERVIEW"] == 1
        assert rep.conversion_rates["oa_rate"] == 75.0
        assert rep.conversion_rates["screen_rate"] == 50.0
        assert rep.conversion_rates["interview_rate"] == 25.0
        assert rep.conversion_rates["offer_rate"] == 0.0
    finally:
        conn.close()


def test_review_ui_loopback_csrf_xss_and_path_containment(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="non-loopback"):
        validate_loopback_host("0.0.0.0")  # noqa: S104 — asserts rejection

    db_path = tmp_path / "tracker.db"
    apps_dir = tmp_path / "applications"
    pkt_dir = apps_dir / "JOB-0001_acme"
    pkt_dir.mkdir(parents=True, mode=0o700)
    pdf = pkt_dir / "resume_tailored.pdf"
    pdf.write_bytes(b"%PDF-1.4 ok")
    diff = pkt_dir / "diff_report.md"
    diff.write_text("# Safe diff\n", encoding="utf-8")

    initialize_db(db_path)
    conn = connect_db(db_path)
    try:
        xss_job = normalize_job(
            {
                "source": "greenhouse",
                "company": "Acme <script>alert(1)</script>",
                "title": "Backend Engineer",
                "location": "Pune, India",
                "canonical_apply_url": "https://boards.greenhouse.io/acme/jobs/1",
                "jd_text": "Python.",
            }
        )
        upsert_jobs(conn, [xss_job])
        with conn:
            conn.execute(
                """
                INSERT INTO resume_versions (
                    job_id, pdf_path, evidence_map_path, fact_guard_passed, pdf_qa_passed
                ) VALUES (1, ?, ?, 1, 1)
                """,
                (str(pdf), str(pkt_dir / "evidence_map.json")),
            )
            conn.execute("UPDATE jobs SET status = 'PREPARED' WHERE id = 1")
    finally:
        conn.close()

    server, state = create_review_server(
        db_path=db_path, apps_dir=apps_dir, host="127.0.0.1", port=0
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        # 1. Dashboard escapes XSS payload.
        dash = httpx.get(f"{base}/").text
        assert "<script>alert(1)</script>" not in dash
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in dash

        # 2. Job detail & allowlisted artifact work; traversal / unknown kind return 404.
        detail = httpx.get(f"{base}/job/1").text
        assert "Tailored PDF" in detail
        assert "# Safe diff" in httpx.get(f"{base}/artifact/1/diff").text
        assert httpx.get(f"{base}/artifact/1/../../etc/passwd").status_code == 404
        assert httpx.get(f"{base}/artifact/1/unknown").status_code == 404

        # 3. POST without CSRF token rejected (403).
        bad_resp = httpx.post(
            f"{base}/api/track",
            json={"job_id": "1", "status": "APPLIED", "evidence": ""},
        )
        assert bad_resp.status_code == 403

        # 4. Valid CSRF POST enforces evidence downgrade (APPLIED -> SUBMITTED_PENDING).
        track_resp = httpx.post(
            f"{base}/api/track",
            json={"job_id": "1", "status": "APPLIED", "evidence": ""},
            headers={"X-CSRF-Token": state.csrf_token},
        )
        assert track_resp.status_code == 200
        assert track_resp.json()["status"] == "SUBMITTED_PENDING"

        # 5. Valid CSRF POST /api/qa stores verified entry in SQLite qa_bank.
        qa_resp = httpx.post(
            f"{base}/api/qa",
            json={
                "question": "Years of Python?",
                "answer": "2+ years production Python.",
                "category": "technical",
            },
            headers={"X-CSRF-Token": state.csrf_token},
        )
        assert qa_resp.status_code == 200
        assert qa_resp.json()["verified"] is True

        conn = connect_db(db_path)
        try:
            hit = retrieve_verified_answer(conn, "Years of Python")
            assert hit is not None and "production Python" in hit.approved_answer
        finally:
            conn.close()
    finally:
        server.shutdown()
        server.server_close()
