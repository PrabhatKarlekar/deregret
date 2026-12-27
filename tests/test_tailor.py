"""Tests for fact_guard anti-hallucination, LaTeX escaping, pdflatex build, and pypdf QA."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest
import yaml

from jobagent.match.normalize import normalize_job
from jobagent.models import EvidenceItem, EvidenceMap, ExperienceBank, MasterProfile
from jobagent.tailor.fact_guard import validate_tailored_resume
from jobagent.tailor.resume_builder import build_tailored_packet, latex_escape

FIXTURES = Path(__file__).parent / "fixtures"


def _load_fake_vault():
    profile = MasterProfile.model_validate(
        yaml.safe_load((FIXTURES / "fake_profile.yaml").read_text(encoding="utf-8"))
    )
    bank = ExperienceBank.model_validate(
        yaml.safe_load((FIXTURES / "fake_experience_bank.yaml").read_text(encoding="utf-8"))
    )
    raw_jobs = json.loads((FIXTURES / "sample_jobs.json").read_text(encoding="utf-8"))
    return profile, bank, normalize_job(raw_jobs[0])


def test_latex_escape_is_single_pass_and_safe() -> None:
    escaped = latex_escape(r"100% C++ & Python_3 $5 #1 {a} ~ ^ \end")
    assert r"\%" in escaped
    assert r"\&" in escaped
    assert r"\_" in escaped
    assert r"\$" in escaped
    assert r"\#" in escaped
    assert r"\textbackslash{}" in escaped


def test_fact_guard_blocks_do_not_share_and_hallucinated_metrics() -> None:
    profile, bank, job = _load_fake_vault()
    role = {
        "id": "EXP-001",
        "employer": "Acme Payments India",
        "title": "Software Engineer",
        "start_date": "2023-07",
        "end_date": "present",
        "bullets": [
            "Maintained confidential internal fraud-rule threshold table for bank partner X."
        ],
    }
    bad_confidential = EvidenceMap(
        job_key=job.job_key,
        items=[
            EvidenceItem(
                generated_bullet=role["bullets"][0],
                source_exp_id="EXP-001",
                source_bullet_id="EXP-001-B3",
            )
        ],
    )
    rep1 = validate_tailored_resume(
        profile=profile,
        bank=bank,
        evidence_map=bad_confidential,
        rendered_roles=[role],
        rendered_education=[e.model_dump() for e in profile.education],
    )
    assert not rep1.passed
    assert any("Confidential bullet leaked" in e for e in rep1.errors)

    hallucinated_bullet = "Optimized PostgreSQL indexes reducing latency by 95% (99.99% SLA)."
    bad_metric = EvidenceMap(
        job_key=job.job_key,
        items=[
            EvidenceItem(
                generated_bullet=hallucinated_bullet,
                source_exp_id="EXP-001",
                source_bullet_id="EXP-001-B1",
            )
        ],
    )
    rep2 = validate_tailored_resume(
        profile=profile,
        bank=bank,
        evidence_map=bad_metric,
        rendered_roles=[{**role, "bullets": [hallucinated_bullet]}],
        rendered_education=[e.model_dump() for e in profile.education],
    )
    assert not rep2.passed
    assert any("Unverified numeric/metric" in e for e in rep2.errors)


def test_build_tailored_packet_compiles_real_one_page_pdf(tmp_path: Path) -> None:
    from jobagent.tailor.resume_builder import find_latex_compiler

    try:
        find_latex_compiler()
    except RuntimeError:
        pytest.skip("Optional LaTeX compiler not installed in this environment.")

    profile, bank, job = _load_fake_vault()
    before_profile = hashlib.sha256((FIXTURES / "fake_profile.yaml").read_bytes()).hexdigest()
    before_bank = hashlib.sha256((FIXTURES / "fake_experience_bank.yaml").read_bytes()).hexdigest()

    out_dir = tmp_path / "JOB-TEST"
    artifacts = build_tailored_packet(
        job=job,
        profile=profile,
        bank=bank,
        out_dir=out_dir,
        write_docx=True,
        max_pages=1,
        pdf_backend="latex",
    )
    assert artifacts.pdf_backend == "latex"
    assert artifacts.fact_guard.passed
    assert artifacts.pdf_qa.passed, artifacts.pdf_qa.errors
    assert artifacts.pdf_qa.page_count == 1
    assert artifacts.pdf_path.is_file()
    assert artifacts.tex_path is not None
    assert artifacts.docx_path is not None and artifacts.docx_path.is_file()
    assert artifacts.evidence_map_path.is_file()
    assert "do_not_share" not in artifacts.tex_path.read_text(encoding="utf-8")
    assert "confidential internal fraud-rule" not in artifacts.tex_path.read_text(encoding="utf-8")
    assert "EXP-001-B3" not in artifacts.evidence_map_path.read_text(encoding="utf-8")

    # Confirm source vault files were never modified.
    after_profile = hashlib.sha256((FIXTURES / "fake_profile.yaml").read_bytes()).hexdigest()
    after_bank = hashlib.sha256((FIXTURES / "fake_experience_bank.yaml").read_bytes()).hexdigest()
    assert after_profile == before_profile
    assert after_bank == before_bank


def test_typst_backend_renders_one_page_pdf_with_rupee_and_special_chars(tmp_path: Path) -> None:
    from pypdf import PdfReader

    from jobagent.models import (
        CertificationEntry,
        Confidentiality,
        ExperienceBullet,
        ProjectEntry,
        PublicationEntry,
    )

    profile, bank, job = _load_fake_vault()
    special_bullet = "Saved ₹12,00,000/yr at 100% uptime; C++ & Python_3 $5 #1 {ok} ~ ^ \\end."
    rich_profile = profile.model_copy(
        update={
            "skill_categories": {"Languages": ["Python", "C++", "Rust"]},
            "projects": [
                ProjectEntry(
                    id="P1",
                    name="Rupee Tracker",
                    tech_stack="Python & Typst",
                    date="2026",
                    url="https://example.invalid/demo",
                    bullets=["Processed ₹50,000 test invoices with 99% accuracy."],
                ),
                ProjectEntry(
                    id="P2",
                    name="Hidden Secret Project",
                    confidentiality=Confidentiality.DO_NOT_SHARE,
                    bullets=["Never leak this secret."],
                ),
            ],
            "publications": [
                PublicationEntry(
                    title="Systems Paper", venue="IEEE", year="2025", status="Published"
                )
            ],
            "certifications": [
                CertificationEntry(issuer="Institute", name="Security Basics", date="2026")
            ],
        }
    )
    rich_bank = bank.model_copy(
        update={
            "experiences": [
                bank.experiences[0].model_copy(
                    update={
                        "bullets": [
                            ExperienceBullet(
                                id="EXP-001-SPECIAL",
                                text=special_bullet,
                                skills=["Python", "C++"],
                                evidence="Audit report",
                                metrics_verified=True,
                                confidentiality=Confidentiality.PUBLIC,
                            ),
                            *bank.experiences[0].bullets,
                        ]
                    }
                )
            ]
        }
    )

    t0 = time.perf_counter()
    artifacts = build_tailored_packet(
        job=job,
        profile=rich_profile,
        bank=rich_bank,
        out_dir=tmp_path / "JOB-TYPST",
        write_docx=True,
        max_pages=1,
        pdf_backend="typst",
    )
    elapsed = time.perf_counter() - t0
    assert elapsed < 5.0
    assert artifacts.pdf_backend == "typst"
    assert artifacts.json_path is not None and artifacts.json_path.is_file()
    assert artifacts.typ_path is not None and artifacts.typ_path.is_file()
    assert artifacts.tex_path is None
    assert artifacts.fact_guard.passed
    assert artifacts.pdf_qa.passed, artifacts.pdf_qa.errors
    assert artifacts.pdf_qa.page_count == 1
    assert "typst" in artifacts.diff_report_path.read_text(encoding="utf-8")

    extracted = "\n".join(
        page.extract_text() or "" for page in PdfReader(str(artifacts.pdf_path)).pages
    )
    for token in ("₹12,00,000", "100%", "C++", "Python_3", "$5", "#1", "{ok}", "\\end"):
        assert token in extracted, f"Missing {token!r} in extracted Typst PDF text: {extracted!r}"
    assert "Hidden Secret Project" not in extracted
    assert "confidential internal fraud-rule" not in extracted
    assert "Hidden Secret Project" not in artifacts.json_path.read_text(encoding="utf-8")


def test_docx_includes_projects_publications_certifications_and_categories(tmp_path: Path) -> None:
    from docx import Document

    from jobagent.models import (
        CertificationEntry,
        Confidentiality,
        ProjectEntry,
        PublicationEntry,
    )

    profile, bank, job = _load_fake_vault()
    rich = profile.model_copy(
        update={
            "skill_categories": {"Languages": ["Python", "Rust"]},
            "projects": [
                ProjectEntry(
                    id="P1",
                    name="Open Verifier",
                    tech_stack="Rust",
                    date="2026",
                    bullets=["Verified protocol invariants."],
                ),
                ProjectEntry(
                    id="P2",
                    name="Hidden Secret",
                    confidentiality=Confidentiality.DO_NOT_SHARE,
                    bullets=["Never print this."],
                ),
            ],
            "publications": [
                PublicationEntry(title="Distributed ML Paper", venue="IEEE", year="2025")
            ],
            "certifications": [
                CertificationEntry(issuer="Academy", name="Security Basics", date="2026")
            ],
        }
    )
    artifacts = build_tailored_packet(
        job=job,
        profile=rich,
        bank=bank,
        out_dir=tmp_path / "JOB-DOCX",
        write_docx=True,
        max_pages=1,
    )
    assert artifacts.docx_path is not None
    docx_text = "\n".join(p.text for p in Document(str(artifacts.docx_path)).paragraphs)
    assert "Languages: Python, Rust" in docx_text
    assert "Open Verifier" in docx_text
    assert "Hidden Secret" not in docx_text
    assert "Distributed ML Paper" in docx_text
    assert "Security Basics" in docx_text


def test_fact_guard_bullet_limit_and_punctuation_safe_selection() -> None:
    from jobagent.models import MAX_BULLET_CHARS, Confidentiality, ExperienceBullet
    from jobagent.tailor.resume_builder import select_verified_bullets

    profile, bank, job = _load_fake_vault()
    exact_200 = "b" * MAX_BULLET_CHARS
    too_long_201 = "b" * (MAX_BULLET_CHARS + 1)

    bank_200 = bank.model_copy(
        update={
            "experiences": [
                bank.experiences[0].model_copy(
                    update={
                        "bullets": [
                            ExperienceBullet(
                                id="B-LEN",
                                text=exact_200,
                                evidence="PR",
                                confidentiality=Confidentiality.PUBLIC,
                            )
                        ]
                    }
                )
            ]
        }
    )
    role_ok = {
        "id": bank.experiences[0].id,
        "employer": bank.experiences[0].employer,
        "title": bank.experiences[0].title,
        "start_date": bank.experiences[0].start_date,
        "end_date": bank.experiences[0].end_date,
        "bullets": [exact_200],
    }
    ev_ok = EvidenceMap(
        job_key=job.job_key,
        items=[
            EvidenceItem(
                generated_bullet=exact_200,
                source_exp_id=bank.experiences[0].id,
                source_bullet_id="B-LEN",
            )
        ],
    )
    assert validate_tailored_resume(
        profile=profile,
        bank=bank_200,
        evidence_map=ev_ok,
        rendered_roles=[role_ok],
        rendered_education=[e.model_dump() for e in profile.education],
    ).passed

    ev_bad = EvidenceMap(
        job_key=job.job_key,
        items=[
            EvidenceItem(
                generated_bullet=too_long_201,
                source_exp_id=bank.experiences[0].id,
                source_bullet_id="B-LEN",
            )
        ],
    )
    rep_bad = validate_tailored_resume(
        profile=profile,
        bank=bank_200,
        evidence_map=ev_bad,
        rendered_roles=[{**role_ok, "bullets": [too_long_201]}],
        rendered_education=[e.model_dump() for e in profile.education],
    )
    assert not rep_bad.passed
    assert any(f"exceeds {MAX_BULLET_CHARS} chars" in e for e in rep_bad.errors)

    # Punctuation-safe ranking: "We write Rust." must pick the Rust bullet over generic ones.
    rust_bank = bank.model_copy(
        update={
            "experiences": [
                bank.experiences[0].model_copy(
                    update={
                        "bullets": [
                            ExperienceBullet(
                                id="B-GEN",
                                text="Improved platform reliability across services.",
                                skills=["Java"],
                                evidence="PR 1",
                                confidentiality=Confidentiality.PUBLIC,
                            ),
                            ExperienceBullet(
                                id="B-RUST",
                                text="Implemented packet verifier in Rust.",
                                skills=["Rust"],
                                evidence="PR 2",
                                confidentiality=Confidentiality.PUBLIC,
                            ),
                        ]
                    }
                )
            ]
        }
    )
    rust_job = job.model_copy(update={"title": "Systems Engineer", "jd_text": "We write Rust."})
    roles, ev_map = select_verified_bullets(
        job=rust_job, bank=rust_bank, max_bullets_per_role=1
    )
    assert ev_map.items[0].source_bullet_id == "B-RUST"
    assert "Rust" in roles[0]["bullets"][0]
