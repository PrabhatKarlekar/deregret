"""SQLite WAL connection manager and idempotent schema migrations."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

MIGRATION_001_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_key TEXT UNIQUE NOT NULL,
    soft_dup_hash TEXT NOT NULL,
    soft_dup_of_job_id INTEGER REFERENCES jobs(id),
    source TEXT NOT NULL,
    source_url TEXT,
    canonical_apply_url TEXT NOT NULL,
    ats_type TEXT,
    ats_req_id TEXT,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT,
    work_mode TEXT,
    employment_type TEXT,
    seniority TEXT,
    salary_min REAL,
    salary_max REAL,
    currency TEXT,
    jd_text TEXT NOT NULL,
    posted_at DATETIME,
    first_seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    last_verified_at DATETIME,
    gate_passed INTEGER,
    gate_results_json TEXT,
    embedding_score REAL,
    llm_fit_score INTEGER,
    llm_analysis_json TEXT,
    status TEXT NOT NULL DEFAULT 'DISCOVERED'
);

CREATE INDEX IF NOT EXISTS idx_jobs_soft_dup_hash ON jobs(soft_dup_hash);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

CREATE TABLE IF NOT EXISTS resume_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    tex_path TEXT,
    pdf_path TEXT NOT NULL,
    docx_path TEXT,
    evidence_map_path TEXT NOT NULL,
    diff_summary TEXT,
    fact_guard_passed INTEGER NOT NULL,
    pdf_qa_passed INTEGER NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER UNIQUE NOT NULL REFERENCES jobs(id),
    resume_version_id INTEGER REFERENCES resume_versions(id),
    filled_answers_json TEXT,
    screenshot_dir TEXT,
    submission_evidence TEXT,
    submitted_at DATETIME,
    follow_up_date DATE,
    outcome TEXT NOT NULL DEFAULT 'PENDING',
    next_action TEXT
);

CREATE TABLE IF NOT EXISTS qa_bank (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_normalized TEXT NOT NULL,
    question_embedding BLOB NOT NULL,
    approved_answer TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'global',
    category TEXT,
    verified_by_user INTEGER NOT NULL DEFAULT 0,
    last_used_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    rule_text TEXT NOT NULL,
    verified_by_user INTEGER NOT NULL DEFAULT 1,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS company_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT UNIQUE NOT NULL,
    ats_type TEXT NOT NULL,
    board_token TEXT,
    careers_url TEXT NOT NULL,
    source_policy_note TEXT,
    last_checked_at DATETIME
);
"""

MIGRATION_002_SQL = """
CREATE TABLE IF NOT EXISTS form_checkpoints (
    job_id INTEGER PRIMARY KEY REFERENCES jobs(id),
    step_name TEXT NOT NULL,
    url TEXT NOT NULL,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);
"""

MIGRATIONS: tuple[tuple[int, str, str], ...] = (
    (1, "initial_schema", MIGRATION_001_SQL),
    (2, "form_checkpoints", MIGRATION_002_SQL),
)


def connect_db(db_path: Path) -> sqlite3.Connection:
    """Open SQLite in WAL mode with foreign keys enabled and private 0600 file permissions."""
    db_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    if db_path.exists():
        os.chmod(db_path, 0o600)
    return conn


def migrate(conn: sqlite3.Connection) -> list[int]:
    """Apply pending schema migrations idempotently and return applied version numbers."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    applied_rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    applied = {int(row["version"]) for row in applied_rows}
    newly_applied: list[int] = []

    for version, name, sql in MIGRATIONS:
        if version in applied:
            continue
        with conn:
            conn.executescript(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                (version, name),
            )
        newly_applied.append(version)

    return newly_applied


def initialize_db(db_path: Path) -> tuple[str, list[int]]:
    """Create/open the ledger, run migrations, and return journal mode + applied versions."""
    conn = connect_db(db_path)
    try:
        journal_mode = str(conn.execute("PRAGMA journal_mode;").fetchone()[0])
        applied = migrate(conn)
        return journal_mode, applied
    finally:
        conn.close()
