"""End-to-end Walking Skeleton orchestration over SQLite WAL and local models."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jobagent.discover.obscura_fetcher import (
    FetchStatus,
    HttpxFallbackFetcher,
    ObscuraCliFetcher,
)
from jobagent.learning.correction_store import (
    format_corrections_for_prompt,
    load_correction_bundle,
)
from jobagent.match.embed_filter import EmbedFn, score_embedding_similarity
from jobagent.match.hard_gates import Preferences, evaluate_hard_gates
from jobagent.match.llm_scorer import (
    ChatFn,
    classify_queue_band,
    condense_candidate_summary,
    score_job_with_llm,
)
from jobagent.match.normalize import source_priority
from jobagent.models import (
    ApplicationStatus,
    AtsType,
    ExperienceBank,
    JobPosting,
    JobSource,
    MasterProfile,
    MatchResult,
    assert_no_placeholders,
)
from jobagent.tailor.resume_builder import BuildArtifacts, build_tailored_packet

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slug(value: str, limit: int = 24) -> str:
    return _SLUG_RE.sub("_", value.lower()).strip("_")[:limit] or "item"


@dataclass(frozen=True, slots=True)
class UpsertStats:
    inserted: int = 0
    upgraded_source: int = 0
    duplicates_skipped: int = 0
    soft_dups_flagged: int = 0


@dataclass(frozen=True, slots=True)
class SweepStats:
    scanned: int = 0
    filtered_out: int = 0
    marked_unknown: int = 0
    kept: int = 0
    reasons: dict[str, int] | None = None


_PROTECTED_STATUSES = frozenset(
    {
        ApplicationStatus.APPLIED.value,
        ApplicationStatus.OA.value,
        ApplicationStatus.SCREEN.value,
        ApplicationStatus.SUBMITTED_PENDING.value,
        ApplicationStatus.INTERVIEW.value,
        ApplicationStatus.OFFER.value,
    }
)


def upsert_jobs(conn: sqlite3.Connection, jobs: list[JobPosting]) -> UpsertStats:
    """Insert jobs with canonical URL/key dedup, direct-ATS priority, and soft-dup flagging."""
    inserted = upgraded = skipped = soft_dups = 0
    with conn:
        for job in jobs:
            canonical_url = str(job.canonical_apply_url)
            existing = conn.execute(
                "SELECT id, source FROM jobs WHERE job_key = ? OR canonical_apply_url = ? LIMIT 1",
                (job.job_key, canonical_url),
            ).fetchone()
            if existing is not None:
                old_priority = source_priority(JobSource(str(existing["source"])))
                if source_priority(job.source) > old_priority:
                    conn.execute(
                        """
                        UPDATE jobs
                        SET source = ?, source_url = ?, canonical_apply_url = ?,
                            last_verified_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (
                            job.source.value,
                            str(job.source_url) if job.source_url else None,
                            str(job.canonical_apply_url),
                            int(existing["id"]),
                        ),
                    )
                    upgraded += 1
                else:
                    skipped += 1
                continue

            soft_match = conn.execute(
                "SELECT id FROM jobs WHERE soft_dup_hash = ? LIMIT 1",
                (job.soft_dup_hash,),
            ).fetchone()
            soft_dup_of = int(soft_match["id"]) if soft_match is not None else None
            if soft_dup_of is not None:
                soft_dups += 1

            conn.execute(
                """
                INSERT INTO jobs (
                    job_key, soft_dup_hash, soft_dup_of_job_id, source, source_url,
                    canonical_apply_url, ats_type, ats_req_id, company, title, location,
                    work_mode, employment_type, seniority, salary_min, salary_max,
                    currency, jd_text, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.job_key,
                    job.soft_dup_hash,
                    soft_dup_of,
                    job.source.value,
                    str(job.source_url) if job.source_url else None,
                    str(job.canonical_apply_url),
                    job.ats_type.value,
                    job.ats_req_id,
                    job.company,
                    job.title,
                    job.location,
                    job.work_mode,
                    job.employment_type,
                    job.seniority,
                    job.salary_min,
                    job.salary_max,
                    job.currency,
                    job.jd_text,
                    ApplicationStatus.DISCOVERED.value,
                ),
            )
            inserted += 1

    return UpsertStats(
        inserted=inserted,
        upgraded_source=upgraded,
        duplicates_skipped=skipped,
        soft_dups_flagged=soft_dups,
    )


def _row_to_job(row: sqlite3.Row) -> JobPosting:
    return JobPosting(
        job_key=str(row["job_key"]),
        soft_dup_hash=str(row["soft_dup_hash"]),
        source=JobSource(str(row["source"])),
        source_url=str(row["source_url"]) if row["source_url"] else None,
        canonical_apply_url=str(row["canonical_apply_url"]),
        ats_type=AtsType(str(row["ats_type"])) if row["ats_type"] else AtsType.UNKNOWN,
        ats_req_id=str(row["ats_req_id"]) if row["ats_req_id"] else None,
        company=str(row["company"]),
        title=str(row["title"]),
        location=str(row["location"] or "unknown"),
        work_mode=str(row["work_mode"] or "unknown"),
        employment_type=str(row["employment_type"] or "unknown"),
        seniority=str(row["seniority"] or "unknown"),
        salary_min=row["salary_min"],
        salary_max=row["salary_max"],
        currency=str(row["currency"]) if row["currency"] else None,
        jd_text=str(row["jd_text"]),
    )


@dataclass(frozen=True, slots=True)
class RankStats:
    processed: int = 0
    filtered_out: int = 0
    eligibility_unknown: int = 0
    shortlisted: int = 0
    review_queue: int = 0
    gates_only_passed: int = 0
    errors: int = 0


def rank_discovered_jobs(
    conn: sqlite3.Connection,
    *,
    prefs: Preferences,
    profile: MasterProfile,
    bank: ExperienceBank,
    embed_fn: EmbedFn | None = None,
    chat_fn: ChatFn | None = None,
    limit: int = 50,
    llm_limit: int | None = None,
    embed_only: bool = False,
    cooldown_seconds: float = 0.0,
) -> RankStats:
    """Run hard gates -> contiguous Pass-1 embeddings -> contiguous Pass-2 LLM rubric.

    Separating Pass 1 and Pass 2 prevents Ollama from thrashing embedding and 9B models
    back and forth on 16 GB laptops, cutting latency and heat substantially.
    """
    applied_rows = conn.execute(
        "SELECT id, job_key FROM jobs "
        "WHERE status IN ('APPLIED', 'SUBMITTED_PENDING', 'INTERVIEW', 'OFFER')"
    ).fetchall()
    applied_keys = {str(r["job_key"]) for r in applied_rows}
    applied_ids = {int(r["id"]) for r in applied_rows}

    pending = conn.execute(
        "SELECT * FROM jobs WHERE status = 'DISCOVERED' "
        "ORDER BY COALESCE(embedding_score, -1) DESC, id ASC LIMIT ?",
        (limit,),
    ).fetchall()

    processed = filtered = unknown = shortlisted = review = gates_ok = errors = 0

    # Pass 0: deterministic hard gates (0 GPU).
    gate_passed_rows: list[tuple[sqlite3.Row, JobPosting, str]] = []
    for row in pending:
        processed += 1
        row_id = int(row["id"])
        job = _row_to_job(row)
        dup_of = row["soft_dup_of_job_id"]
        if dup_of is not None and int(dup_of) in applied_ids:
            applied_keys.add(job.job_key)
        gate = evaluate_hard_gates(job, prefs, applied_job_keys=applied_keys)
        gate_json = json.dumps(gate.model_dump())

        if gate.unknown_eligibility:
            unknown += 1
            with conn:
                conn.execute(
                    "UPDATE jobs SET gate_passed = 0, gate_results_json = ?, status = ? "
                    "WHERE id = ?",
                    (gate_json, ApplicationStatus.ELIGIBILITY_UNKNOWN.value, row_id),
                )
            continue

        if not gate.passed:
            filtered += 1
            with conn:
                conn.execute(
                    "UPDATE jobs SET gate_passed = 0, gate_results_json = ?, status = ? "
                    "WHERE id = ?",
                    (gate_json, ApplicationStatus.FILTERED_OUT.value, row_id),
                )
            continue

        gate_passed_rows.append((row, job, gate_json))

    # Pass 1: contiguous embedding pass (keeps embed model hot once; skips cached scores).
    candidates: list[tuple[int, JobPosting, str, float | None]] = []
    needs_embed = any(r["embedding_score"] is None for r, _, _ in gate_passed_rows)
    profile_summary = condense_candidate_summary(profile, bank) if embed_fn is not None else ""
    cached_vec: list[float] | None = None
    if embed_fn is not None and needs_embed:
        cached_vec = embed_fn(profile_summary)

    for row, job, gate_json in gate_passed_rows:
        row_id = int(row["id"])
        raw_embed = row["embedding_score"]
        existing_embed = float(raw_embed) if raw_embed is not None else None
        if embed_fn is None:
            candidates.append((row_id, job, gate_json, existing_embed))
            continue

        if existing_embed is not None:
            embed_score = existing_embed
            embed_ok = embed_score >= prefs.embed_similarity_min
        else:
            try:
                embed_score, embed_ok = score_embedding_similarity(
                    profile_summary,
                    job.jd_text,
                    embed_fn=embed_fn,
                    min_threshold=prefs.embed_similarity_min,
                    cached_profile_vec=cached_vec,
                )
            except Exception:
                errors += 1
                continue

        if not embed_ok:
            filtered += 1
            with conn:
                conn.execute(
                    "UPDATE jobs SET gate_passed = 1, gate_results_json = ?, "
                    "embedding_score = ?, status = ? WHERE id = ?",
                    (gate_json, embed_score, ApplicationStatus.FILTERED_OUT.value, row_id),
                )
            continue

        with conn:
            conn.execute(
                "UPDATE jobs SET gate_passed = 1, gate_results_json = ?, "
                "embedding_score = ? WHERE id = ?",
                (gate_json, embed_score, row_id),
            )
        candidates.append((row_id, job, gate_json, embed_score))

    # Highest embedding similarity first so daily LLM budgets target top matches.
    candidates.sort(
        key=lambda item: (item[3] if item[3] is not None else -1.0, -item[0]),
        reverse=True,
    )

    if embed_only:
        return RankStats(
            processed=processed,
            filtered_out=filtered,
            eligibility_unknown=unknown,
            shortlisted=shortlisted,
            review_queue=review,
            gates_only_passed=len(candidates),
            errors=errors,
        )

    if chat_fn is None:
        for row_id, _job, gate_json, embed_score in candidates:
            gates_ok += 1
            with conn:
                conn.execute(
                    "UPDATE jobs SET gate_passed = 1, gate_results_json = ?, "
                    "embedding_score = ?, status = ? WHERE id = ?",
                    (gate_json, embed_score, ApplicationStatus.REVIEW_QUEUE.value, row_id),
                )
        return RankStats(
            processed=processed,
            filtered_out=filtered,
            eligibility_unknown=unknown,
            shortlisted=shortlisted,
            review_queue=review,
            gates_only_passed=gates_ok,
            errors=errors,
        )

    # Pass 2: contiguous LLM rubric pass (keeps 9B model hot once; zero swap churn).
    corrections_bundle = load_correction_bundle(conn)
    corrections_text = format_corrections_for_prompt(
        corrections_bundle, scopes=("skill_claim", "filter_rule")
    )
    cap = llm_limit if llm_limit is not None else len(candidates)
    for idx, (row_id, job, gate_json, embed_score) in enumerate(candidates[:cap]):
        try:
            match = score_job_with_llm(
                job,
                profile,
                bank,
                chat_fn=chat_fn,
                user_corrections_text=corrections_text,
            )
        except Exception:
            # Leave row as DISCOVERED (with cached embedding_score) on timeout/error.
            errors += 1
            continue

        status = classify_queue_band(
            match.fit_score,
            auto_prepare_min=prefs.auto_prepare_min_score,
            human_review_min=prefs.human_review_min_score,
        )
        if status == ApplicationStatus.SHORTLISTED:
            shortlisted += 1
        elif status == ApplicationStatus.REVIEW_QUEUE:
            review += 1
        else:
            filtered += 1

        with conn:
            conn.execute(
                """
                UPDATE jobs
                SET gate_passed = 1, gate_results_json = ?, embedding_score = ?,
                    llm_fit_score = ?, llm_analysis_json = ?, status = ?
                WHERE id = ?
                """,
                (
                    gate_json,
                    embed_score,
                    match.fit_score,
                    json.dumps(match.model_dump()),
                    status.value,
                    row_id,
                ),
            )
        if cooldown_seconds > 0 and idx + 1 < min(cap, len(candidates)):
            time.sleep(cooldown_seconds)

    return RankStats(
        processed=processed,
        filtered_out=filtered,
        eligibility_unknown=unknown,
        shortlisted=shortlisted,
        review_queue=review,
        gates_only_passed=gates_ok,
        errors=errors,
    )


def prepare_job_packet(
    conn: sqlite3.Connection,
    *,
    job_ref: str,
    profile: MasterProfile,
    bank: ExperienceBank,
    apps_dir: Path,
    write_docx: bool = True,
    max_pages: int = 1,
    pdf_backend: str = "auto",
) -> tuple[int, BuildArtifacts]:
    """Build verified application packet without overwriting prior versions or status."""
    assert_no_placeholders(profile, bank)
    if job_ref.isdigit():
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (int(job_ref),)).fetchone()
    else:
        row = conn.execute("SELECT * FROM jobs WHERE job_key = ?", (job_ref,)).fetchone()
    if row is None:
        raise LookupError(f"Job not found: {job_ref}")

    job_id = int(row["id"])
    current_status = str(row["status"])
    job = _row_to_job(row)
    match: MatchResult | None = None
    if row["llm_analysis_json"]:
        match = MatchResult.model_validate(json.loads(str(row["llm_analysis_json"])))

    folder_name = f"JOB-{job_id:04d}_{_slug(job.company)}_{_slug(job.title)}"
    base_dir = apps_dir / folder_name
    out_dir = base_dir
    if (base_dir / "resume_tailored.pdf").exists():
        version = 2
        while (base_dir / f"v{version}").exists():
            version += 1
        out_dir = base_dir / f"v{version}"

    corrections_bundle = load_correction_bundle(conn)
    active_tailor_rules = corrections_bundle.for_scopes(("resume_style", "skill_claim"))
    artifacts = build_tailored_packet(
        job=job,
        profile=profile,
        bank=bank,
        out_dir=out_dir,
        match=match,
        write_docx=write_docx,
        max_pages=max_pages,
        pdf_backend=pdf_backend,
        active_corrections=active_tailor_rules,
    )
    (out_dir / "source_job.json").write_text(
        json.dumps(job.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )
    (out_dir / "job_description.md").write_text(
        f"# {job.company} — {job.title}\n\n{job.jd_text}\n",
        encoding="utf-8",
    )

    with conn:
        conn.execute(
            """
            INSERT INTO resume_versions (
                job_id, tex_path, pdf_path, docx_path, evidence_map_path,
                diff_summary, fact_guard_passed, pdf_qa_passed
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                str(artifacts.tex_path or artifacts.typ_path or ""),
                str(artifacts.pdf_path),
                str(artifacts.docx_path) if artifacts.docx_path else None,
                str(artifacts.evidence_map_path),
                f"{len(artifacts.pdf_qa.errors)} QA errors",
                int(artifacts.fact_guard.passed),
                int(artifacts.pdf_qa.passed),
            ),
        )
        if (
            artifacts.fact_guard.passed
            and artifacts.pdf_qa.passed
            and current_status not in _PROTECTED_STATUSES
        ):
            conn.execute(
                "UPDATE jobs SET status = ? WHERE id = ?",
                (ApplicationStatus.PREPARED.value, job_id),
            )

    return job_id, artifacts


def fetch_review_queue(
    conn: sqlite3.Connection,
    *,
    status_filter: str | None = None,
    include_unknown: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return actionable jobs awaiting review, preparation, or submission confirmation."""
    if status_filter:
        rows = conn.execute(
            """
            SELECT id, company, title, location, ats_type, source,
                   embedding_score, llm_fit_score, status, soft_dup_of_job_id
            FROM jobs
            WHERE status = ?
            ORDER BY COALESCE(llm_fit_score, -1) DESC,
                     COALESCE(embedding_score, -1) DESC, id ASC
            LIMIT ?
            """,
            (status_filter.upper(), limit),
        ).fetchall()
        return [dict(r) for r in rows]

    statuses = [
        "PREPARED",
        "SHORTLISTED",
        "REVIEW_QUEUE",
        "NEEDS_USER",
        "SUBMITTED_PENDING",
    ]
    if include_unknown:
        statuses.append("ELIGIBILITY_UNKNOWN")
    placeholders = ", ".join("?" for _ in statuses)
    rows = conn.execute(
        f"""
        SELECT id, company, title, location, ats_type, source,
               embedding_score, llm_fit_score, status, soft_dup_of_job_id
        FROM jobs
        WHERE status IN ({placeholders})
        ORDER BY COALESCE(llm_fit_score, -1) DESC,
                 COALESCE(embedding_score, -1) DESC, id ASC
        LIMIT ?
        """,  # noqa: S608 — fixed internal status placeholders
        (*statuses, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def sweep_hard_gates(
    conn: sqlite3.Connection,
    *,
    prefs: Preferences,
    include_review: bool = False,
    include_unknown: bool = False,
    dry_run: bool = False,
) -> SweepStats:
    """Re-evaluate deterministic Pass-0 hard gates without calling Ollama or deleting rows.

    Never modifies APPLIED, SUBMITTED_PENDING, INTERVIEW, OFFER, or terminal-history rows.
    """
    statuses = [ApplicationStatus.DISCOVERED.value]
    if include_review:
        statuses.extend(
            [
                ApplicationStatus.SHORTLISTED.value,
                ApplicationStatus.REVIEW_QUEUE.value,
                ApplicationStatus.PREPARED.value,
            ]
        )
    if include_unknown:
        statuses.append(ApplicationStatus.ELIGIBILITY_UNKNOWN.value)

    applied_rows = conn.execute(
        "SELECT id, job_key FROM jobs "
        "WHERE status IN ('APPLIED', 'SUBMITTED_PENDING', 'INTERVIEW', 'OFFER')"
    ).fetchall()
    applied_keys = {str(r["job_key"]) for r in applied_rows}
    applied_ids = {int(r["id"]) for r in applied_rows}

    placeholders = ", ".join("?" for _ in statuses)
    rows = conn.execute(
        f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY id ASC",  # noqa: S608
        tuple(statuses),
    ).fetchall()

    filtered = unknown = kept = 0
    reasons: dict[str, int] = {}
    for row in rows:
        row_id = int(row["id"])
        job = _row_to_job(row)
        local_applied = set(applied_keys)
        dup_of = row["soft_dup_of_job_id"]
        if dup_of is not None and int(dup_of) in applied_ids:
            local_applied.add(job.job_key)

        gate = evaluate_hard_gates(job, prefs, applied_job_keys=local_applied)
        gate_json = json.dumps(gate.model_dump())

        if not gate.passed and not gate.unknown_eligibility:
            filtered += 1
            for g in gate.failed_gates:
                key = g.split(":", 1)[0]
                reasons[key] = reasons.get(key, 0) + 1
            if not dry_run:
                with conn:
                    conn.execute(
                        "UPDATE jobs SET gate_passed = 0, gate_results_json = ?, status = ? "
                        "WHERE id = ?",
                        (gate_json, ApplicationStatus.FILTERED_OUT.value, row_id),
                    )
        elif gate.unknown_eligibility:
            unknown += 1
            if not dry_run and str(row["status"]) != ApplicationStatus.ELIGIBILITY_UNKNOWN.value:
                with conn:
                    conn.execute(
                        "UPDATE jobs SET gate_passed = 0, gate_results_json = ?, status = ? "
                        "WHERE id = ?",
                        (gate_json, ApplicationStatus.ELIGIBILITY_UNKNOWN.value, row_id),
                    )
        else:
            kept += 1

    return SweepStats(
        scanned=len(rows),
        filtered_out=filtered,
        marked_unknown=unknown,
        kept=kept,
        reasons=reasons,
    )


@dataclass(frozen=True, slots=True)
class VerifyJdsStats:
    scanned: int = 0
    hydrated: int = 0
    filtered_out: int = 0
    marked_unknown: int = 0
    maintenance_skipped: int = 0
    errors: int = 0


_NON_VERIFY_STATUSES = (
    ApplicationStatus.APPLIED.value,
    ApplicationStatus.OA.value,
    ApplicationStatus.SCREEN.value,
    ApplicationStatus.SUBMITTED_PENDING.value,
    ApplicationStatus.INTERVIEW.value,
    ApplicationStatus.OFFER.value,
    ApplicationStatus.FILTERED_OUT.value,
    ApplicationStatus.REJECTED.value,
    ApplicationStatus.WITHDRAWN.value,
    ApplicationStatus.STALE.value,
)


def verify_short_jds(
    conn: sqlite3.Connection,
    *,
    prefs: Preferences,
    fetcher: ObscuraCliFetcher | HttpxFallbackFetcher,
    min_jd_chars: int = 400,
    limit: int = 25,
    delay_seconds: float = 2.0,
    dry_run: bool = False,
) -> VerifyJdsStats:
    """Hydrate short public JDs and re-run hard gates (never touches APPLIED/terminal rows)."""
    placeholders = ", ".join("?" for _ in _NON_VERIFY_STATUSES)
    rows = conn.execute(
        f"""
        SELECT * FROM jobs
        WHERE length(jd_text) < ?
          AND status NOT IN ({placeholders})
        ORDER BY id ASC
        LIMIT ?
        """,  # noqa: S608 — fixed internal status placeholders
        (min_jd_chars, *_NON_VERIFY_STATUSES, limit),
    ).fetchall()

    scanned = hydrated = filtered = unknown = maint = errors = 0
    last_host_time: dict[str, float] = {}
    for row in rows:
        scanned += 1
        row_id = int(row["id"])
        job = _row_to_job(row)
        url = str(job.canonical_apply_url)
        host = (urlparse(url).hostname or "").lower()
        if delay_seconds > 0 and host in last_host_time:
            remaining = delay_seconds - (time.monotonic() - last_host_time[host])
            if remaining > 0:
                time.sleep(remaining)
        res = fetcher.fetch_result(url)
        last_host_time[host] = time.monotonic()

        if res.status == FetchStatus.PORTAL_MAINTENANCE:
            maint += 1
            continue
        if res.status != FetchStatus.OK or len(res.text) < 250:
            errors += 1
            continue
        if len(res.text) <= len(job.jd_text):
            continue

        hydrated += 1
        updated_job = job.model_copy(update={"jd_text": res.text})
        gate = evaluate_hard_gates(updated_job, prefs)
        gate_json = json.dumps(gate.model_dump())

        new_status = str(row["status"])
        if not gate.passed and not gate.unknown_eligibility:
            filtered += 1
            new_status = ApplicationStatus.FILTERED_OUT.value
        elif gate.unknown_eligibility:
            unknown += 1
            new_status = ApplicationStatus.ELIGIBILITY_UNKNOWN.value

        if not dry_run:
            with conn:
                conn.execute(
                    """
                    UPDATE jobs
                    SET jd_text = ?, gate_passed = ?, gate_results_json = ?,
                        status = ?, last_verified_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (res.text, int(gate.passed), gate_json, new_status, row_id),
                )

    return VerifyJdsStats(
        scanned=scanned,
        hydrated=hydrated,
        filtered_out=filtered,
        marked_unknown=unknown,
        maintenance_skipped=maint,
        errors=errors,
    )
