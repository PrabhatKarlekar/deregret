"""Offline tests for OS Keychain board helpers, origin allowlists, and clip-import."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from jobagent.apply.blind_login import DisallowedOriginError, blind_login
from jobagent.apply.board_assist import (
    BOARD_SPECS,
    CLIP_BOOKMARKLET,
    build_board_search_url,
    get_board_credential_status,
    get_board_spec,
    import_clipped_job,
    set_board_credential,
)
from jobagent.cli import app
from jobagent.db import connect_db, initialize_db
from jobagent.match.normalize import normalize_job
from jobagent.models import AtsType
from jobagent.pipeline import upsert_jobs


class _FakePage:
    def __init__(self, url: str) -> None:
        self.url = url
        self.actions: list[tuple[str, str]] = []

    async def fill(self, selector: str, value: str) -> None:
        self.actions.append(("fill", selector))

    async def click(self, selector: str) -> None:
        self.actions.append(("click", selector))


def test_board_specs_and_keychain_helpers_never_leak_secret() -> None:
    assert set(BOARD_SPECS) == {"linkedin", "naukri", "indeed", "wellfound"}
    assert BOARD_SPECS["linkedin"].service_name == "jobagent_board_linkedin"
    assert BOARD_SPECS["naukri"].service_name == "jobagent_board_naukri"
    assert BOARD_SPECS["indeed"].service_name == "jobagent_board_indeed"
    assert BOARD_SPECS["wellfound"].service_name == "jobagent_board_wellfound"

    with pytest.raises(ValueError, match="Unsupported board"):
        get_board_spec("glassdoor")

    store: dict[tuple[str, str], str] = {}

    def _setter(svc: str, user: str, secret: str) -> None:
        store[(svc, user)] = secret

    def _getter(svc: str, user: str) -> str | None:
        return store.get((svc, user))

    secret_val = "s3cr3t-not-for-output!"
    assert get_board_credential_status("linkedin", "u@example.invalid", secret_getter=_getter) == (
        "MISSING"
    )
    svc = set_board_credential("linkedin", "u@example.invalid", secret_val, secret_setter=_setter)
    assert svc == "jobagent_board_linkedin"
    status = get_board_credential_status("linkedin", "u@example.invalid", secret_getter=_getter)
    assert status == "SET"
    assert secret_val not in status

    with pytest.raises(ValueError, match="empty"):
        set_board_credential("naukri", "u@example.invalid", "", secret_setter=_setter)
    with pytest.raises(ValueError, match="empty"):
        set_board_credential("indeed", " ", "pw", secret_setter=_setter)


@pytest.mark.parametrize(
    ("board", "bad_url"),
    [
        ("linkedin", "http://www.linkedin.com/login"),
        ("linkedin", "https://linkedin.com.evil.example/login"),
        ("naukri", "https://evil-naukri.com/nlogin/login"),
        ("indeed", "https://www.indeed.com/auth"),
        ("wellfound", "https://evil-wellfound.com/login"),
    ],
)
def test_origin_mismatch_aborts_before_reading_keychain(board: str, bad_url: str) -> None:
    spec = get_board_spec(board)
    keyring_called = False

    def _boom_getter(svc: str, user: str) -> str:
        nonlocal keyring_called
        keyring_called = True
        raise AssertionError("Keychain must never be read on mismatched origin")

    page = _FakePage(bad_url)
    with pytest.raises(DisallowedOriginError):
        asyncio.run(
            blind_login(
                page,
                service_name=spec.service_name,
                email="u@example.invalid",
                allowed_hosts=set(spec.allowed_hosts),
                email_sel=spec.email_sel,
                pass_sel=spec.pass_sel,
                submit_sel=spec.submit_sel,
                secret_getter=_boom_getter,
            )
        )
    assert not keyring_called
    assert page.actions == []


def test_clip_import_prefers_direct_ats_and_dedups_applied_workday(tmp_path: Path) -> None:
    db_path = tmp_path / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    try:
        # Seed an already-APPLIED direct Workday role.
        wd_job = normalize_job(
            {
                "source": "workday",
                "company": "Acme Corp",
                "title": "Software Engineer",
                "location": "Pune, India",
                "canonical_apply_url": "https://acme.wd5.myworkdayjobs.com/jobs/R-123",
                "jd_text": "Python, Linux, and distributed systems engineering in Pune.",
            }
        )
        upsert_jobs(conn, [wd_job])
        with conn:
            conn.execute("UPDATE jobs SET status = 'APPLIED' WHERE id = 1")

        # 1. LinkedIn repost of the exact same role flags already_applied_match_id == 1.
        repost_payload = json.dumps(
            {
                "url": "https://www.linkedin.com/jobs/view/999000111",
                "company": "Acme Corp",
                "title": "Software Engineer",
                "location": "Pune, India",
                "jd_text": "Python, Linux, and distributed systems engineering in Pune.",
            }
        )
        res_dup = import_clipped_job(conn, repost_payload)
        assert res_dup.preferred_route == "ASSISTED_BOARD_APPLY"
        assert res_dup.upsert_stats.soft_dups_flagged == 1
        assert res_dup.already_applied_match_id == 1

        # 2. Naukri listing with external Greenhouse link prefers DIRECT_ATS.
        ext_payload = json.dumps(
            {
                "url": "https://www.naukri.com/job-listings-backend-123",
                "external_apply_url": "https://job-boards.greenhouse.io/beta/jobs/4242",
                "company": "Beta Labs",
                "title": "Backend Engineer",
                "location": "Bengaluru, India",
                "jd_text": "Rust and PostgreSQL backend services.",
            }
        )
        res_ext = import_clipped_job(conn, ext_payload)
        assert res_ext.preferred_route == "DIRECT_ATS"
        assert res_ext.ats_type == AtsType.GREENHOUSE
        assert res_ext.canonical_apply_url == "https://job-boards.greenhouse.io/beta/jobs/4242"
        assert res_ext.already_applied_match_id is None

        # 3. Malformed payload fails loudly.
        with pytest.raises(ValueError, match="Invalid clipped JSON"):
            import_clipped_job(conn, "{not json")
        with pytest.raises(ValueError, match="Missing required clipped field"):
            import_clipped_job(conn, json.dumps({"url": "https://www.linkedin.com/jobs/view/1"}))
    finally:
        conn.close()


def test_board_cli_commands_and_no_password_flag() -> None:
    runner = CliRunner()
    res_set_help = runner.invoke(app, ["vault", "set-credential", "--help"])
    assert res_set_help.exit_code == 0
    assert "--password" not in res_set_help.output

    res_sess_help = runner.invoke(app, ["session", "--help"])
    assert res_sess_help.exit_code == 0
    assert "open" in res_sess_help.output and "login" in res_sess_help.output

    res_bm = runner.invoke(app, ["clip-import", "--show-bookmarklet"])
    assert res_bm.exit_code == 0
    assert "javascript:" in res_bm.output
    assert "navigator.clipboard" in CLIP_BOOKMARKLET
    assert "wellfound" in build_board_search_url("wellfound", location="India")
    assert "naukri.com" in build_board_search_url("naukri", query="Python Rust", location="Pune")
    assert "in.indeed.com" in build_board_search_url("indeed", query="Python", location="India")
    assert "linkedin.com/jobs/search" in build_board_search_url("linkedin", location="India")
    res_search = runner.invoke(app, ["session", "search", "all", "--location", "India"])
    assert res_search.exit_code == 0
    assert "wellfound:" in res_search.output
