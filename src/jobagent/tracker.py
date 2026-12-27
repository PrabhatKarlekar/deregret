"""Application tracking ledger, user corrections, and funnel analytics helpers."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from jobagent.models import ApplicationStatus

ALLOWED_TRACK_STATUSES = frozenset(
    {
        ApplicationStatus.NEEDS_USER,
        ApplicationStatus.SUBMITTED_PENDING,
        ApplicationStatus.APPLIED,
        ApplicationStatus.OA,
        ApplicationStatus.SCREEN,
        ApplicationStatus.INTERVIEW,
        ApplicationStatus.OFFER,
        ApplicationStatus.REJECTED,
        ApplicationStatus.WITHDRAWN,
        ApplicationStatus.STALE,
    }
)


def _resolve_job_id(conn: sqlite3.Connection, job_ref: str) -> int:
    if job_ref.isdigit():
        row = conn.execute("SELECT id FROM jobs WHERE id = ?", (int(job_ref),)).fetchone()
    else:
        row = conn.execute("SELECT id FROM jobs WHERE job_key = ?", (job_ref,)).fetchone()
    if row is None:
        raise LookupError(f"Job not found: {job_ref}")
    return int(row["id"])


def record_application_status(
    conn: sqlite3.Connection,
    *,
    job_ref: str,
    status: ApplicationStatus,
    evidence: str = "",
    follow_up_date: str | None = None,
    next_action: str | None = None,
) -> tuple[int, ApplicationStatus]:
    """Update job/application status; APPLIED strictly requires non-empty evidence."""
    if status not in ALLOWED_TRACK_STATUSES:
        allowed = ", ".join(sorted(s.value for s in ALLOWED_TRACK_STATUSES))
        raise ValueError(f"Status {status.value!r} is not trackable. Allowed: {allowed}")

    clean_evidence = evidence.strip()
    effective_status = status
    if status == ApplicationStatus.APPLIED and not clean_evidence:
        # Enforce safety invariant: never mark APPLIED without confirmation evidence.
        effective_status = ApplicationStatus.SUBMITTED_PENDING

    job_id = _resolve_job_id(conn, job_ref)
    outcome_map = {
        ApplicationStatus.OA: "OA",
        ApplicationStatus.SCREEN: "SCREEN",
        ApplicationStatus.INTERVIEW: "INTERVIEW",
        ApplicationStatus.OFFER: "OFFER",
        ApplicationStatus.REJECTED: "REJECTED",
        ApplicationStatus.WITHDRAWN: "WITHDRAWN",
    }
    outcome = outcome_map.get(effective_status, "PENDING")

    with conn:
        conn.execute(
            "UPDATE jobs SET status = ? WHERE id = ?",
            (effective_status.value, job_id),
        )
        conn.execute(
            """
            INSERT INTO applications (
                job_id, submission_evidence, submitted_at, follow_up_date, outcome, next_action
            ) VALUES (
                ?, ?,
                CASE WHEN ? IN ('APPLIED', 'SUBMITTED_PENDING')
                     THEN CURRENT_TIMESTAMP ELSE NULL END,
                ?, ?, ?
            )
            ON CONFLICT(job_id) DO UPDATE SET
                submission_evidence = COALESCE(NULLIF(excluded.submission_evidence, ''),
                                               applications.submission_evidence),
                submitted_at = COALESCE(applications.submitted_at, excluded.submitted_at),
                follow_up_date = COALESCE(excluded.follow_up_date, applications.follow_up_date),
                outcome = CASE WHEN excluded.outcome != 'PENDING' THEN excluded.outcome
                               ELSE applications.outcome END,
                next_action = COALESCE(excluded.next_action, applications.next_action)
            """,
            (
                job_id,
                clean_evidence or None,
                effective_status.value,
                follow_up_date,
                outcome,
                next_action,
            ),
        )
    return job_id, effective_status


def save_user_correction(
    conn: sqlite3.Connection,
    *,
    scope: str,
    rule_text: str,
) -> int:
    """Persist a verified editorial, skill, answer, or filter correction."""
    allowed_scopes = {"resume_style", "skill_claim", "screening_answer", "filter_rule"}
    if scope not in allowed_scopes:
        raise ValueError(f"Invalid scope {scope!r}. Expected one of {sorted(allowed_scopes)}")
    text = rule_text.strip()
    if not text:
        raise ValueError("Correction rule_text cannot be empty.")
    with conn:
        cur = conn.execute(
            "INSERT INTO user_corrections (scope, rule_text, verified_by_user, active) "
            "VALUES (?, ?, 1, 1)",
            (scope, text),
        )
        return int(cur.lastrowid)


def list_active_corrections(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, scope, rule_text, created_at FROM user_corrections "
        "WHERE active = 1 ORDER BY id DESC"
    ).fetchall()
    return [dict(r) for r in rows]


@dataclass(frozen=True, slots=True)
class FunnelReport:
    total_jobs: int
    by_status: dict[str, int]
    by_source: dict[str, int]
    top_companies_actionable: list[tuple[str, int]]
    outcome_funnel: dict[str, int]
    conversion_rates: dict[str, float]


def build_funnel_report(conn: sqlite3.Connection) -> FunnelReport:
    """Aggregate job counts by status, source, actionable companies, and outcome conversion."""
    total = int(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])
    by_status = {
        str(r["status"]): int(r["cnt"])
        for r in conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status ORDER BY cnt DESC"
        ).fetchall()
    }
    by_source = {
        str(r["source"]): int(r["cnt"])
        for r in conn.execute(
            "SELECT source, COUNT(*) AS cnt FROM jobs GROUP BY source ORDER BY cnt DESC"
        ).fetchall()
    }
    top_companies = [
        (str(r["company"]), int(r["cnt"]))
        for r in conn.execute(
            """
            SELECT company, COUNT(*) AS cnt
            FROM jobs
            WHERE status IN (
                'SHORTLISTED', 'PREPARED', 'REVIEW_QUEUE', 'SUBMITTED_PENDING',
                'APPLIED', 'OA', 'SCREEN', 'INTERVIEW', 'OFFER'
            )
            GROUP BY company
            ORDER BY cnt DESC, company ASC
            LIMIT 10
            """
        ).fetchall()
    ]
    oa_cnt = by_status.get("OA", 0)
    screen_cnt = by_status.get("SCREEN", 0)
    interview_cnt = by_status.get("INTERVIEW", 0)
    offer_cnt = by_status.get("OFFER", 0)
    rejected_cnt = by_status.get("REJECTED", 0)
    withdrawn_cnt = by_status.get("WITHDRAWN", 0)
    pending_cnt = by_status.get("SUBMITTED_PENDING", 0)
    applied_total = (
        by_status.get("APPLIED", 0)
        + oa_cnt
        + screen_cnt
        + interview_cnt
        + offer_cnt
        + rejected_cnt
        + withdrawn_cnt
    )
    denom = float(applied_total) if applied_total > 0 else 0.0
    outcome_funnel = {
        "APPLIED_TOTAL": applied_total,
        "SUBMITTED_PENDING": pending_cnt,
        "OA": oa_cnt,
        "SCREEN": screen_cnt,
        "INTERVIEW": interview_cnt,
        "OFFER": offer_cnt,
        "REJECTED": rejected_cnt,
        "WITHDRAWN": withdrawn_cnt,
    }
    conversion_rates = {
        "oa_rate": round((oa_cnt + screen_cnt + interview_cnt + offer_cnt) / denom * 100, 1)
        if denom
        else 0.0,
        "screen_rate": round((screen_cnt + interview_cnt + offer_cnt) / denom * 100, 1)
        if denom
        else 0.0,
        "interview_rate": round((interview_cnt + offer_cnt) / denom * 100, 1) if denom else 0.0,
        "offer_rate": round(offer_cnt / denom * 100, 1) if denom else 0.0,
    }
    return FunnelReport(
        total_jobs=total,
        by_status=by_status,
        by_source=by_source,
        top_companies_actionable=top_companies,
        outcome_funnel=outcome_funnel,
        conversion_rates=conversion_rates,
    )
