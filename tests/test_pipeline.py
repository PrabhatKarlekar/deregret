"""Offline integration tests for discovery, dedup priority, ranking, and packet preparation."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from jobagent.db import connect_db, initialize_db
from jobagent.discover.ats_feeds import fetch_watchlist
from jobagent.discover.manual_import import build_manual_job
from jobagent.match.hard_gates import Preferences
from jobagent.match.normalize import normalize_job
from jobagent.models import ExperienceBank, MasterProfile
from jobagent.pipeline import (
    fetch_review_queue,
    prepare_job_packet,
    rank_discovered_jobs,
    sweep_hard_gates,
    upsert_jobs,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _fake_llm_reply(system_prompt: str, user_prompt: str, schema: dict) -> str:
    score = 26 if "Northstar Labs" in user_prompt else 15
    return json.dumps(
        {
            "fit_score": score + 20 + 12 + 8 + 9 + 5 + 4,
            "dimension_scores": {
                "core_skills": score,
                "responsibilities": 20,
                "seniority_depth": 12,
                "domain_industry": 8,
                "education_certs": 9,
                "location_mode": 5,
                "compensation": 4,
            },
            "skills_matched": ["Python", "PostgreSQL"],
            "skills_missing": [],
            "experience_gap_flag": False,
            "experience_gap_reason": "",
            "evidence_reasons": ["Matches backend stack."],
            "dealbreakers": [],
            "tailoring_strategy": ["EXP-001-B1"],
        }
    )


def test_fetch_watchlist_handles_gh_lever_ashby_and_isolates_errors() -> None:
    def fake_get(url: str):
        if "/broken/" in url:
            raise RuntimeError("boom")
        if "greenhouse.io" in url:
            return {
                "jobs": [
                    {
                        "id": 42,
                        "title": "Backend Engineer",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/42",
                        "location": {"name": "Pune, India"},
                        "content": "<p>Python &amp; <b>PostgreSQL</b></p>",
                    }
                ]
            }
        if "lever.co" in url:
            return [
                {
                    "id": "11111111-2222-3333-4444-555555555555",
                    "text": "Systems Engineer",
                    "hostedUrl": "https://jobs.lever.co/beta/11111111-2222-3333-4444-555555555555",
                    "categories": {"location": "Bengaluru"},
                    "workplaceType": "hybrid",
                    "descriptionPlain": "Go and Linux.",
                }
            ]
        if "ashbyhq.com" in url:
            return {
                "jobs": [
                    {
                        "id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                        "title": "Infra Engineer",
                        "applyUrl": "https://jobs.ashbyhq.com/gamma/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                        "location": "Remote India",
                        "isRemote": True,
                        "descriptionPlain": "Docker and Kubernetes.",
                    }
                ]
            }
        raise RuntimeError("boom")

    jobs, errors = fetch_watchlist(
        [
            {"company": "Acme", "ats_type": "greenhouse", "board_token": "acme"},
            {"company": "Beta", "ats_type": "lever", "board_token": "beta"},
            {"company": "Gamma", "ats_type": "ashby", "board_token": "gamma"},
            {"company": "Broken", "ats_type": "greenhouse", "board_token": "broken"},
        ],
        http_get=fake_get,
    )
    assert len(jobs) == 3
    assert "Python & PostgreSQL" in jobs[0].jd_text
    assert len(errors) == 1
    assert "Broken" in errors[0]


def test_end_to_end_walking_skeleton_on_synthetic_fixtures(tmp_path: Path) -> None:
    profile = MasterProfile.model_validate(
        yaml.safe_load((FIXTURES / "fake_profile.yaml").read_text(encoding="utf-8"))
    )
    bank = ExperienceBank.model_validate(
        yaml.safe_load((FIXTURES / "fake_experience_bank.yaml").read_text(encoding="utf-8"))
    )
    prefs = Preferences.model_validate(
        yaml.safe_load((FIXTURES / "fake_preferences.yaml").read_text(encoding="utf-8"))
    )
    raw_jobs = json.loads((FIXTURES / "sample_jobs.json").read_text(encoding="utf-8"))
    normalized = [normalize_job(r) for r in raw_jobs]
    # Put aggregator copy first so direct ATS upgrade path is exercised.
    ordered = [normalized[1], normalized[0], *normalized[2:]]

    manual = build_manual_job(
        url="https://www.linkedin.com/jobs/view/999999",
        company="Manual Corp",
        title="Backend Engineer",
        location="Pune, India",
        jd_text="Python, PostgreSQL, Redis.",
    )
    ordered.append(manual)

    db_path = tmp_path / "data" / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    try:
        up = upsert_jobs(conn, ordered)
        assert up.inserted == 10
        assert up.upgraded_source == 1

        rank_stats = rank_discovered_jobs(
            conn,
            prefs=prefs,
            profile=profile,
            bank=bank,
            embed_fn=lambda text: [1.0, 0.0],
            chat_fn=_fake_llm_reply,
            limit=50,
        )
        assert rank_stats.processed == 10
        assert rank_stats.eligibility_unknown == 1
        assert rank_stats.filtered_out == 4
        assert rank_stats.shortlisted >= 1

        queue = fetch_review_queue(conn)
        top_id = str(queue[0]["id"])
        job_id, artifacts = prepare_job_packet(
            conn,
            job_ref=top_id,
            profile=profile,
            bank=bank,
            apps_dir=tmp_path / "applications",
            write_docx=True,
        )
        assert job_id == int(top_id)
        assert artifacts.fact_guard.passed
        assert artifacts.pdf_qa.passed
        status_row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        assert str(status_row["status"]) == "PREPARED"

        # M0 regression: re-preparing an APPLIED job preserves status and versions PDF.
        conn.execute("UPDATE jobs SET status = 'APPLIED' WHERE id = ?", (job_id,))
        conn.commit()
        _, v2_artifacts = prepare_job_packet(
            conn,
            job_ref=top_id,
            profile=profile,
            bank=bank,
            apps_dir=tmp_path / "applications",
            write_docx=False,
        )
        assert v2_artifacts.pdf_path.parent.name == "v2"
        assert v2_artifacts.pdf_path != artifacts.pdf_path
        after_row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        assert str(after_row["status"]) == "APPLIED"
    finally:
        conn.close()


def test_rank_commits_per_job_when_llm_times_out(tmp_path: Path) -> None:
    profile = MasterProfile.model_validate(
        yaml.safe_load((FIXTURES / "fake_profile.yaml").read_text(encoding="utf-8"))
    )
    bank = ExperienceBank.model_validate(
        yaml.safe_load((FIXTURES / "fake_experience_bank.yaml").read_text(encoding="utf-8"))
    )
    prefs = Preferences.model_validate(
        yaml.safe_load((FIXTURES / "fake_preferences.yaml").read_text(encoding="utf-8"))
    )
    raw_jobs = json.loads((FIXTURES / "sample_jobs.json").read_text(encoding="utf-8"))
    j1 = normalize_job(raw_jobs[0])
    j2 = normalize_job(raw_jobs[2])

    db_path = tmp_path / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    try:
        upsert_jobs(conn, [j1, j2])
        calls = 0

        def flaky_llm(sys_p: str, usr_p: str, schema: dict) -> str:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise TimeoutError("simulated ollama timeout")
            return _fake_llm_reply(sys_p, usr_p, schema)

        stats = rank_discovered_jobs(
            conn,
            prefs=prefs,
            profile=profile,
            bank=bank,
            embed_fn=lambda text: [1.0, 0.0],
            chat_fn=flaky_llm,
            limit=10,
        )
        assert stats.errors == 1
        statuses = [
            str(r["status"])
            for r in conn.execute("SELECT status FROM jobs ORDER BY id").fetchall()
        ]
        assert statuses[0] != "DISCOVERED"
        assert statuses[1] == "DISCOVERED"
    finally:
        conn.close()


def test_answer_bank_template_is_valid_json() -> None:
    tpl = Path(__file__).resolve().parents[1] / "templates" / "master" / "answer_bank.json"
    assert json.loads(tpl.read_text(encoding="utf-8")) == []


def test_rank_batches_embeddings_before_llm_and_sorts_highest_first(tmp_path: Path) -> None:
    profile = MasterProfile.model_validate(
        yaml.safe_load((FIXTURES / "fake_profile.yaml").read_text(encoding="utf-8"))
    )
    bank = ExperienceBank.model_validate(
        yaml.safe_load((FIXTURES / "fake_experience_bank.yaml").read_text(encoding="utf-8"))
    )
    prefs = Preferences.model_validate(
        yaml.safe_load((FIXTURES / "fake_preferences.yaml").read_text(encoding="utf-8"))
    )
    raw_jobs = json.loads((FIXTURES / "sample_jobs.json").read_text(encoding="utf-8"))
    j_low = normalize_job(raw_jobs[0]).model_copy(update={"jd_text": "LOW_MATCH Python backend"})
    j_high = normalize_job(raw_jobs[2]).model_copy(update={"jd_text": "HIGH_MATCH Python backend"})

    db_path = tmp_path / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    try:
        upsert_jobs(conn, [j_low, j_high])
        events: list[str] = []

        def fake_embed(text: str) -> list[float]:
            events.append("embed")
            if "LOW_MATCH" in text:
                return [0.7, 0.7]
            if "HIGH_MATCH" in text:
                return [1.0, 0.0]
            return [1.0, 0.0]

        def fake_llm(sys_p: str, usr_p: str, schema: dict) -> str:
            events.append("llm:HIGH" if "HIGH_MATCH" in usr_p else "llm:LOW")
            return _fake_llm_reply(sys_p, usr_p, schema)

        stats = rank_discovered_jobs(
            conn,
            prefs=prefs,
            profile=profile,
            bank=bank,
            embed_fn=fake_embed,
            chat_fn=fake_llm,
            limit=10,
            llm_limit=1,
        )
        # All embeds happen strictly before ANY LLM call (prevents model thrashing).
        first_llm = next(i for i, e in enumerate(events) if e.startswith("llm:"))
        assert all(e == "embed" for e in events[:first_llm])
        # Highest embedding similarity job is scored first within llm_limit=1.
        assert events[first_llm:] == ["llm:HIGH"]
        assert stats.shortlisted + stats.review_queue + stats.filtered_out == 1
    finally:
        conn.close()


def test_sweep_hard_gates_dry_run_and_preserves_applied(tmp_path: Path) -> None:
    prefs = Preferences.model_validate(
        yaml.safe_load((FIXTURES / "fake_preferences.yaml").read_text(encoding="utf-8"))
    ).model_copy(
        update={
            "hard_gates": Preferences.model_validate(
                yaml.safe_load((FIXTURES / "fake_preferences.yaml").read_text(encoding="utf-8"))
            ).hard_gates.model_copy(
                update={
                    "allowed_locations": ["India", "Pune", "Bengaluru"],
                    "allowed_work_modes": ["hybrid", "onsite"],
                    "exclude_remote_roles": True,
                    "allow_unknown_visa_fallback": False,
                }
            )
        }
    )
    raw_jobs = json.loads((FIXTURES / "sample_jobs.json").read_text(encoding="utf-8"))
    j_india = normalize_job(raw_jobs[0]).model_copy(
        update={"location": "Bengaluru, India", "work_mode": "onsite"}
    )
    j_uk = normalize_job(raw_jobs[2]).model_copy(
        update={"location": "London, UK", "work_mode": "onsite", "jd_text": "Relocation provided."}
    )
    j_applied_uk = normalize_job(raw_jobs[3]).model_copy(
        update={"location": "Dublin, Ireland", "work_mode": "onsite"}
    )

    db_path = tmp_path / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    try:
        upsert_jobs(conn, [j_india, j_uk, j_applied_uk])
        with conn:
            conn.execute(
                "UPDATE jobs SET status = 'APPLIED' WHERE job_key = ?", (j_applied_uk.job_key,)
            )
            conn.execute(
                "UPDATE jobs SET status = 'SHORTLISTED' WHERE job_key = ?", (j_uk.job_key,)
            )

        dry = sweep_hard_gates(conn, prefs=prefs, include_review=True, dry_run=True)
        assert dry.scanned == 2 and dry.filtered_out == 1 and dry.kept == 1
        assert (
            str(
                conn.execute(
                    "SELECT status FROM jobs WHERE job_key = ?", (j_uk.job_key,)
                ).fetchone()["status"]
            )
            == "SHORTLISTED"
        )

        real = sweep_hard_gates(conn, prefs=prefs, include_review=True, dry_run=False)
        assert real.filtered_out == 1 and real.kept == 1
        assert (
            str(
                conn.execute(
                    "SELECT status FROM jobs WHERE job_key = ?", (j_uk.job_key,)
                ).fetchone()["status"]
            )
            == "FILTERED_OUT"
        )
        assert (
            str(
                conn.execute(
                    "SELECT status FROM jobs WHERE job_key = ?", (j_applied_uk.job_key,)
                ).fetchone()["status"]
            )
            == "APPLIED"
        )
    finally:
        conn.close()
