"""Tests for `jobagent doctor` checks using mocked probes."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from jobagent import doctor
from jobagent.cli import init_workspace
from jobagent.config import load_settings

FIXTURES = Path(__file__).parent / "fixtures"


def test_doctor_passes_when_healthy(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "JobAgent"
    init_workspace(home)
    settings = load_settings(home)
    # Blank template intentionally ships REPLACE_ME; populate synthetic clean profile.
    shutil.copy2(FIXTURES / "fake_profile.yaml", settings.paths.master / "profile.yaml")

    monkeypatch.setattr(
        doctor,
        "_probe_ollama_tags",
        lambda host: (True, {"nomic-embed-text:latest", "qwen3.5:4b"}, "Reachable"),
    )
    monkeypatch.setattr(
        doctor,
        "_probe_typst_backend",
        lambda: doctor.CheckResult("pdf:typst", "PASS", "typst (Python wheel)"),
    )
    monkeypatch.setattr(
        doctor,
        "_probe_latex_compiler",
        lambda typst_ready=False: doctor.CheckResult(
            "pdf:latex", "PASS", "/Library/TeX/texbin/pdflatex"
        ),
    )
    monkeypatch.setattr(
        doctor,
        "_probe_pdf_inspector",
        lambda: doctor.CheckResult("pdf:inspector", "PASS", "pypdf (pure Python)"),
    )
    monkeypatch.setattr(
        doctor,
        "_probe_browser",
        lambda: doctor.CheckResult("browser:cdp", "PASS", "chromium fallback"),
    )
    monkeypatch.setattr(
        doctor,
        "_probe_binary",
        lambda name: doctor.CheckResult(f"cli:{name}", "PASS", f"/usr/bin/{name}"),
    )
    monkeypatch.setattr(doctor, "_probe_memory_bytes", lambda: 16 * 1024**3)

    results = doctor.run_diagnostics(settings)
    assert not doctor.has_failures(results)


def test_doctor_flags_cloud_model_non_loopback_and_insecure_perms(
    tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path / "JobAgent"
    init_workspace(home)
    os.chmod(home / "master", 0o755)  # noqa: S103 — intentionally insecure for test
    monkeypatch.setenv("OLLAMA_HOST", "http://0.0.0.0:11434")
    settings = load_settings(home)

    monkeypatch.setattr(
        doctor,
        "_probe_binary",
        lambda name: doctor.CheckResult(f"cli:{name}", "PASS", f"/usr/bin/{name}"),
    )
    results = {r.name: r for r in doctor.run_diagnostics(settings)}
    assert results["security:permissions"].status == "FAIL"
    assert results["security:ollama_host"].status == "FAIL"
    assert results["vault:placeholders"].status == "FAIL"

    # Now test :cloud tag rejection and missing LLM/WARN embed model on loopback host.
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    settings = load_settings(home)
    monkeypatch.setattr(
        doctor,
        "_probe_ollama_tags",
        lambda host: (True, {"gemma4:12b", "gpt-oss:cloud"}, "Reachable"),
    )
    results2 = {r.name: r for r in doctor.run_diagnostics(settings)}
    assert results2["security:no_cloud_models"].status == "FAIL"
    assert results2["ollama:llm_model"].status == "FAIL"
    assert results2["ollama:embed_model"].status == "WARN"


def test_doctor_treats_missing_latex_as_optional_when_typst_present(monkeypatch) -> None:
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    monkeypatch.setattr(doctor.Path, "is_file", lambda self: False)
    res_with_typst = doctor._probe_latex_compiler(typst_ready=True)
    assert res_with_typst.status == "PASS"
    res_without_typst = doctor._probe_latex_compiler(typst_ready=False)
    assert res_without_typst.status == "FAIL"
