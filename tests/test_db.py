"""Tests for SQLite WAL setup, foreign keys, and idempotent migrations."""

from __future__ import annotations

import sqlite3
import stat
from pathlib import Path

import pytest

from jobagent.db import connect_db, initialize_db, migrate


def test_initialize_db_enables_wal_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "tracker.db"
    mode, applied_first = initialize_db(db_path)
    assert mode.lower() == "wal"
    assert applied_first == [1, 2]
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

    mode_again, applied_second = initialize_db(db_path)
    assert mode_again.lower() == "wal"
    assert applied_second == []


def test_unique_job_key_and_foreign_key_enforcement(tmp_path: Path) -> None:
    db_path = tmp_path / "tracker.db"
    conn = connect_db(db_path)
    try:
        migrate(conn)
        conn.execute(
            """
            INSERT INTO jobs (
                job_key, soft_dup_hash, source, canonical_apply_url, company, title, jd_text
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "https://boards.greenhouse.io/acme/jobs/1",
                "abc123",
                "greenhouse",
                "https://boards.greenhouse.io/acme/jobs/1",
                "Acme",
                "Backend Engineer",
                "Python role",
            ),
        )
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO jobs (
                job_key, soft_dup_hash, source, canonical_apply_url, company, title, jd_text
            )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "https://boards.greenhouse.io/acme/jobs/1",
                    "abc123",
                    "hiringcafe_mcp",
                    "https://boards.greenhouse.io/acme/jobs/1",
                    "Acme",
                    "Backend Engineer",
                    "Duplicate role",
                ),
            )

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO applications (job_id) VALUES (?)",
                (999999,),
            )
    finally:
        conn.close()
