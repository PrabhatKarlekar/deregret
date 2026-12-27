"""Offline tests for optional non-stealth Obscura fetcher, SSRF guards, and verify-jds."""

from __future__ import annotations

import subprocess
from pathlib import Path

import httpx
import pytest
import yaml

from jobagent import doctor
from jobagent.cli import init_workspace
from jobagent.db import connect_db, initialize_db
from jobagent.discover.obscura_fetcher import (
    FetchResult,
    FetchStatus,
    HttpxFallbackFetcher,
    ObscuraCliFetcher,
    is_loading_shell,
    is_maintenance_page,
    validate_public_https_url,
    wrap_untrusted_jd,
)
from jobagent.match.hard_gates import Preferences
from jobagent.match.normalize import normalize_job
from jobagent.pipeline import upsert_jobs, verify_short_jds

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.com/job/1",
        "file:///etc/passwd",
        "https://localhost/job",
        "https://sub.localhost/job",
        "https://127.0.0.1/job",
        "https://[::1]/job",
        "https://10.0.0.5/job",
        "https://192.168.1.10/job",
        "https://169.254.169.254/latest/meta-data/",
        "https://private.example/job",
    ],
)
def test_ssrf_guard_blocks_unsafe_urls_before_subprocess(
    bad_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    called = False

    def _boom(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("subprocess.run must never be invoked for blocked URLs")

    monkeypatch.setattr(subprocess, "run", _boom)

    def _fake_resolve(host: str, port: int) -> list[str]:
        if host == "private.example":
            return ["172.16.0.10"]
        return ["93.184.216.34"]

    fetcher = ObscuraCliFetcher(binary=Path("/usr/local/bin/obscura"), resolver=_fake_resolve)
    res = fetcher.fetch_result(bad_url)
    assert res.status == FetchStatus.BLOCKED_URL
    assert not called


def test_validate_public_https_url_allows_public_ip() -> None:
    url = "https://careers.example.com/jobs/123"
    assert validate_public_https_url(url, resolver=lambda h, p: ["93.184.216.34"]) == url


def test_obscura_cli_flags_never_use_stealth_and_truncate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_cmd: list[str] = []

    def _fake_run(cmd, **kwargs):
        seen_cmd.extend(cmd)
        html = "<script>alert(1)</script><p>Software Engineer " + ("X" * 500) + "</p>"
        return subprocess.CompletedProcess(cmd, 0, stdout=html, stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    fetcher = ObscuraCliFetcher(
        binary=Path("/opt/bin/obscura"),
        resolver=lambda h, p: ["93.184.216.34"],
        max_chars=120,
    )
    res = fetcher.fetch_result("https://careers.example.com/job/42", timeout_s=15.0)
    assert res.status == FetchStatus.OK
    assert "--obey-robots" in seen_cmd
    assert "fetch" in seen_cmd and "--quiet" in seen_cmd
    assert "--dump" in seen_cmd and "text" in seen_cmd
    assert "--wait" in seen_cmd and "6" in seen_cmd
    assert "--stealth" not in seen_cmd
    assert "--platform" not in seen_cmd
    assert "--allow-private-network" not in seen_cmd
    assert len(res.text) == 120
    assert "alert(1)" not in res.text
    wrapped = wrap_untrusted_jd(res.text)
    assert wrapped.startswith("<untrusted_job_data>\n")
    assert wrapped.endswith("\n</untrusted_job_data>")


def test_obscura_handles_timeout_and_maintenance_banner(monkeypatch: pytest.MonkeyPatch) -> None:
    def _timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="obscura", timeout=5)

    monkeypatch.setattr(subprocess, "run", _timeout)
    fetcher = ObscuraCliFetcher(
        binary=Path("/opt/bin/obscura"),
        resolver=lambda h, p: ["93.184.216.34"],
    )
    assert fetcher.fetch_result("https://careers.example.com/job/1").status == FetchStatus.ERROR

    maint_text = "Workday is currently unavailable due to scheduled maintenance."
    assert is_maintenance_page(maint_text)
    assert not is_maintenance_page("Great role. " + ("x" * 3500) + " under maintenance.")

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=maint_text, stderr=""),
    )
    assert (
        fetcher.fetch_result("https://acme.wd5.myworkdayjobs.com/job/1").status
        == FetchStatus.PORTAL_MAINTENANCE
    )

    shell_text = "Skip to main content Loading Follow Us Privacy Policy"
    assert is_loading_shell(shell_text)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=shell_text, stderr=""),
    )
    shell_res = fetcher.fetch_result("https://acme.wd5.myworkdayjobs.com/job/2")
    assert shell_res.status == FetchStatus.ERROR
    assert "loading shell" in shell_res.error.lower()


def test_httpx_fallback_blocks_redirect_to_loopback() -> None:
    def _redirect_get(url, **kwargs):
        return httpx.Response(
            302,
            headers={"Location": "http://127.0.0.1:8080/internal"},
            request=httpx.Request("GET", url),
        )

    fb = HttpxFallbackFetcher(
        resolver=lambda h, p: ["93.184.216.34"],
        http_get=_redirect_get,
    )
    res = fb.fetch_result("https://careers.example.com/redirect")
    assert res.status == FetchStatus.BLOCKED_URL


def test_verify_short_jds_refilters_yoe_and_skips_applied_and_maintenance(
    tmp_path: Path,
) -> None:
    prefs = Preferences.model_validate(
        yaml.safe_load((FIXTURES / "fake_preferences.yaml").read_text(encoding="utf-8"))
    ).model_copy(
        update={
            "hard_gates": Preferences.model_validate(
                yaml.safe_load((FIXTURES / "fake_preferences.yaml").read_text(encoding="utf-8"))
            ).hard_gates.model_copy(update={"max_required_years_exp": 5})
        }
    )

    j_short = normalize_job(
        {
            "source": "workday",
            "company": "Acme",
            "title": "Software Engineer",
            "location": "Pune, India",
            "canonical_apply_url": "https://acme.wd5.myworkdayjobs.com/jobs/1",
            "jd_text": "Short summary.",
        }
    )
    j_maint = normalize_job(
        {
            "source": "workday",
            "company": "MaintCo",
            "title": "Backend Engineer",
            "location": "Pune, India",
            "canonical_apply_url": "https://maint.wd5.myworkdayjobs.com/jobs/2",
            "jd_text": "Keep me cached.",
        }
    )
    j_applied = normalize_job(
        {
            "source": "workday",
            "company": "AppliedCo",
            "title": "Systems Engineer",
            "location": "Pune, India",
            "canonical_apply_url": "https://done.wd5.myworkdayjobs.com/jobs/3",
            "jd_text": "Short applied.",
        }
    )

    db_path = tmp_path / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    try:
        upsert_jobs(conn, [j_short, j_maint, j_applied])
        with conn:
            conn.execute("UPDATE jobs SET status = 'APPLIED' WHERE id = 3")

        class _FakeFetcher:
            def fetch_result(self, url: str, *, timeout_s: float = 20.0) -> FetchResult:
                if "done.wd5" in url:
                    raise AssertionError("Must never fetch APPLIED jobs")
                if "maint.wd5" in url:
                    return FetchResult(
                        status=FetchStatus.PORTAL_MAINTENANCE,
                        text="Workday is currently unavailable",
                        fetcher="fake",
                    )
                return FetchResult(
                    status=FetchStatus.OK,
                    text=(
                        "Detailed live posting: We require 10+ years required experience "
                        "building large-scale distributed storage platforms in Python, Linux, "
                        "Kubernetes, PostgreSQL, and networking stacks across multiple regions "
                        "with strong ownership of reliability, incident response, and design."
                    ),
                    fetcher="fake",
                )

        stats = verify_short_jds(
            conn,
            prefs=prefs,
            fetcher=_FakeFetcher(),  # type: ignore[arg-type]
            min_jd_chars=400,
            delay_seconds=0.0,
        )
        assert stats.scanned == 2
        assert stats.hydrated == 1
        assert stats.filtered_out == 1
        assert stats.maintenance_skipped == 1

        rows = {
            int(r["id"]): (str(r["status"]), str(r["jd_text"]))
            for r in conn.execute("SELECT id, status, jd_text FROM jobs").fetchall()
        }
        assert rows[1][0] == "FILTERED_OUT"
        assert "10+ years required" in rows[1][1]
        assert rows[2][0] == "DISCOVERED"
        assert rows[2][1] == "Keep me cached."
        assert rows[3][0] == "APPLIED"
        assert rows[3][1] == "Short applied."
    finally:
        conn.close()


def test_doctor_obscura_check_optional_when_missing_or_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_workspace(tmp_path / "JobAgent")
    monkeypatch.setattr(doctor, "find_obscura_binary", lambda: None)
    missing = doctor._probe_obscura()
    assert missing.name == "discover:obscura"
    assert missing.status == "WARN"

    monkeypatch.setattr(doctor, "find_obscura_binary", lambda: Path("/opt/bin/obscura"))
    monkeypatch.setattr(doctor.subprocess, "check_output", lambda *a, **kw: "obscura 0.2.9\n")
    present = doctor._probe_obscura()
    assert present.status == "PASS"
    assert "0.2.9" in present.detail
