"""Offline tests for learning/ (qa_retriever, correction_store, recipe_cache) and wiring."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
import yaml

from jobagent.apply.field_router import FieldRouter, RuleTier
from jobagent.db import connect_db, initialize_db
from jobagent.learning import (
    format_corrections_for_prompt,
    load_correction_bundle,
    load_domain_recipe,
    normalize_recipe_domain,
    record_verified_selector,
    retrieve_verified_answer,
    sync_answer_bank_json,
    upsert_qa_entry,
)
from jobagent.match.hard_gates import Preferences
from jobagent.match.normalize import normalize_job
from jobagent.models import ExperienceBank, MasterProfile
from jobagent.pipeline import prepare_job_packet, rank_discovered_jobs, upsert_jobs
from jobagent.tracker import save_user_correction

FIXTURES = Path(__file__).parent / "fixtures"


def _fake_embed(text: str) -> list[float]:
    low = text.lower()
    if "distributed" in low or "microservices" in low:
        return [0.99, 0.14, 0.0]
    if "kubernetes" in low:
        return [0.0, 1.0, 0.0]
    if "government" in low:
        return [0.0, 0.0, 1.0]
    return [0.5, 0.5, 0.0]


def test_qa_retriever_exact_semantic_and_safety_boundaries(tmp_path: Path) -> None:
    db_path = tmp_path / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    try:
        # Sync answer_bank.json (skips unverified entry).
        bank_json = tmp_path / "answer_bank.json"
        bank_json.write_text(
            json.dumps(
                [
                    {
                        "question_normalized": "Describe a distributed system you built?",
                        "approved_answer": "Built idempotent webhook retry pipeline in Python.",
                        "scope": "global",
                        "category": "technical",
                        "verified_by_user": True,
                    },
                    {
                        "question_normalized": "AI draft question",
                        "approved_answer": "Never reuse unverified drafts.",
                        "scope": "global",
                        "category": "technical",
                        "verified_by_user": False,
                    },
                ]
            ),
            encoding="utf-8",
        )
        assert sync_answer_bank_json(conn, bank_json, embed_fn=_fake_embed) == 1

        # Exact normalized lookup works offline with no embed_fn.
        exact = retrieve_verified_answer(conn, "Describe a distributed system you built*")
        assert exact is not None and exact.similarity == 1.0

        # Semantic lookup matches reworded technical screening question >= 0.88.
        sem = retrieve_verified_answer(
            conn,
            "Tell us about distributed microservices architecture",
            embed_fn=_fake_embed,
            min_similarity=0.88,
        )
        assert sem is not None and sem.similarity >= 0.88
        assert "webhook" in sem.approved_answer

        # Low-similarity question misses cleanly.
        assert (
            retrieve_verified_answer(
                conn,
                "Years of Kubernetes cluster ops",
                embed_fn=_fake_embed,
                min_similarity=0.88,
            )
            is None
        )

        # Unverified row never returned even on exact match.
        upsert_qa_entry(
            conn,
            question="Draft only",
            approved_answer="Should not appear",
            embed_fn=_fake_embed,
            verified_by_user=False,
        )
        assert retrieve_verified_answer(conn, "Draft only", embed_fn=_fake_embed) is None

        # sensitive_always_ask NEVER matches fuzzily via embeddings.
        upsert_qa_entry(
            conn,
            question="Have you ever worked for a government agency",
            approved_answer="No",
            embed_fn=_fake_embed,
            category="sensitive_always_ask",
            verified_by_user=True,
        )
        assert (
            retrieve_verified_answer(
                conn,
                "Any close family ties to a government entity?",
                embed_fn=_fake_embed,
                min_similarity=0.50,
            )
            is None
        )
        # Exact match for sensitive_always_ask still works.
        sens_exact = retrieve_verified_answer(
            conn,
            "Have you ever worked for a government agency?",
            embed_fn=None,
        )
        assert sens_exact is not None and sens_exact.approved_answer == "No"
    finally:
        conn.close()


def test_field_router_tier5_uses_qa_retriever_only_below_tier4(tmp_path: Path) -> None:
    db_path = tmp_path / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    calls: list[str] = []
    try:
        upsert_qa_entry(
            conn,
            question="Describe a distributed system you built",
            approved_answer="Built event-driven workers.",
            embed_fn=_fake_embed,
            category="technical",
            verified_by_user=True,
        )

        def _retriever(q: str) -> str | None:
            calls.append(q)
            hit = retrieve_verified_answer(conn, q, embed_fn=_fake_embed, min_similarity=0.88)
            return hit.approved_answer if hit else None

        router = FieldRouter(qa_retriever=_retriever)

        # Tier 1-4 MUST NOT call semantic retriever.
        d1 = router.route("Do you need visa sponsorship?")
        d4 = router.route("Date of Birth*")
        assert d1.action == "NEEDS_USER" and d4.action == "NEEDS_USER"
        assert calls == []

        # Tier 5 evaluative question DOES invoke semantic retriever.
        d5 = router.route("Share a distributed microservices example you designed*")
        assert d5.rule_tier == RuleTier.EVALUATIVE_SCREENING
        assert d5.action == "AUTO_FILL"
        assert d5.intent == "screening_semantic"
        assert d5.selected_value == "Built event-driven workers."
        assert len(calls) == 1
    finally:
        conn.close()


def test_recipe_cache_atomic_0600_and_blocks_traversal(tmp_path: Path) -> None:
    recipes_dir = tmp_path / "recipes"
    for bad in ("../etc/passwd", "a/b.com", "evil..domain.com", ""):
        with pytest.raises(ValueError, match=r"Unsafe|invalid"):
            normalize_recipe_domain(bad)

    rec1 = record_verified_selector(
        recipes_dir,
        "https://Acme.WD5.MyWorkdayJobs.com/en-US/careers",
        field_key="next_btn",
        selector="[data-automation-id='pageFooterNextButton']",
        ats_type="workday",
    )
    assert rec1.domain == "acme.wd5.myworkdayjobs.com"
    assert rec1.verified_count == 1
    rec2 = record_verified_selector(
        recipes_dir,
        "acme.wd5.myworkdayjobs.com",
        field_key="first_name",
        selector="input[data-automation-id='legalNameSection_firstName']",
    )
    assert rec2.verified_count == 2
    assert len(rec2.selectors) == 2

    loaded = load_domain_recipe(recipes_dir, "acme.wd5.myworkdayjobs.com")
    assert loaded is not None and loaded.ats_type == "workday"
    recipe_file = recipes_dir / "acme.wd5.myworkdayjobs.com.json"
    assert stat.S_IMODE(recipe_file.stat().st_mode) == 0o600


def test_corrections_flow_into_ranking_prompt_and_diff_report(tmp_path: Path) -> None:
    profile = MasterProfile.model_validate(
        yaml.safe_load((FIXTURES / "fake_profile.yaml").read_text(encoding="utf-8"))
    )
    bank = ExperienceBank.model_validate(
        yaml.safe_load((FIXTURES / "fake_experience_bank.yaml").read_text(encoding="utf-8"))
    )
    prefs = Preferences.model_validate(
        yaml.safe_load((FIXTURES / "fake_preferences.yaml").read_text(encoding="utf-8"))
    )
    job = normalize_job(json.loads((FIXTURES / "sample_jobs.json").read_text(encoding="utf-8"))[0])

    db_path = tmp_path / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    seen_prompts: list[str] = []
    try:
        upsert_jobs(conn, [job])
        save_user_correction(conn, scope="skill_claim", rule_text="Do not claim Go mastery.")
        save_user_correction(conn, scope="resume_style", rule_text="Prefer metric-first bullets.")
        inactive_id = save_user_correction(
            conn, scope="resume_style", rule_text="Inactive old rule."
        )
        with conn:
            conn.execute("UPDATE user_corrections SET active = 0 WHERE id = ?", (inactive_id,))

        bundle = load_correction_bundle(conn)
        prompt_block = format_corrections_for_prompt(bundle, scopes=("skill_claim",))
        assert "Do not claim Go mastery." in prompt_block
        assert "Inactive old rule." not in prompt_block

        def _capture_llm(sys_p: str, usr_p: str, schema: dict) -> str:
            seen_prompts.append(usr_p)
            return json.dumps(
                {
                    "fit_score": 82,
                    "dimension_scores": {
                        "core_skills": 25,
                        "responsibilities": 20,
                        "seniority_depth": 12,
                        "domain_industry": 8,
                        "education_certs": 9,
                        "location_mode": 5,
                        "compensation": 3,
                    },
                    "skills_matched": ["Python"],
                    "skills_missing": [],
                    "experience_gap_flag": False,
                    "experience_gap_reason": "",
                    "evidence_reasons": ["Strong fit."],
                    "dealbreakers": [],
                    "tailoring_strategy": ["EXP-001-B1"],
                }
            )

        rank_discovered_jobs(
            conn,
            prefs=prefs,
            profile=profile,
            bank=bank,
            embed_fn=lambda text: [1.0, 0.0],
            chat_fn=_capture_llm,
            limit=5,
        )
        assert len(seen_prompts) == 1
        assert "<verified_user_corrections>" in seen_prompts[0]
        assert "Do not claim Go mastery." in seen_prompts[0]

        _, artifacts = prepare_job_packet(
            conn,
            job_ref="1",
            profile=profile,
            bank=bank,
            apps_dir=tmp_path / "apps",
            write_docx=False,
        )
        diff_md = artifacts.diff_report_path.read_text(encoding="utf-8")
        assert "Active Verified Corrections" in diff_md
        assert "Prefer metric-first bullets." in diff_md
        assert "Do not claim Go mastery." in diff_md
        assert "Inactive old rule." not in diff_md
    finally:
        conn.close()
