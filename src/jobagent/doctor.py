"""Fail-fast environment, security, and local-AI diagnostics (`jobagent doctor`)."""

from __future__ import annotations

import importlib.util
import platform
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import httpx
import yaml

from jobagent.config import Settings, has_group_or_other_access
from jobagent.db import initialize_db
from jobagent.discover.obscura_fetcher import find_obscura_binary
from jobagent.models import ExperienceBank, MasterProfile, find_placeholder_fields

Status = Literal["PASS", "WARN", "FAIL"]
MIN_FREE_DISK_GB = 50.0
MIN_MEMORY_GB = 15.0
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
REQUIRED_MASTER_FILES = (
    "profile.yaml",
    "experience_bank.yaml",
    "rules.yaml",
    "preferences.yaml",
    "answer_bank.json",
    "target_companies.yaml",
)


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    status: Status
    detail: str


def _model_matches(required: str, available_tags: set[str]) -> bool:
    return required in available_tags or (
        ":" not in required and f"{required}:latest" in available_tags
    )


def _probe_binary(name: str) -> CheckResult:
    resolved = shutil.which(name)
    if resolved:
        return CheckResult(name=f"cli:{name}", status="PASS", detail=resolved)
    return CheckResult(
        name=f"cli:{name}",
        status="FAIL",
        detail="Not found in PATH. Install missing tool before tailoring/QA.",
    )


def _probe_typst_backend() -> CheckResult:
    if importlib.util.find_spec("typst") is not None:
        return CheckResult(name="pdf:typst", status="PASS", detail="typst (Python wheel)")
    cli = shutil.which("typst")
    if cli:
        return CheckResult(name="pdf:typst", status="PASS", detail=cli)
    return CheckResult(
        name="pdf:typst",
        status="WARN",
        detail="Typst not installed (optional if LaTeX is installed).",
    )


def _probe_latex_compiler(typst_ready: bool = False) -> CheckResult:
    for candidate in ("pdflatex", "xelatex", "tectonic"):
        resolved = shutil.which(candidate)
        if resolved:
            return CheckResult(name="pdf:latex", status="PASS", detail=resolved)
        texbin = Path("/Library/TeX/texbin") / candidate
        if texbin.is_file():
            return CheckResult(name="pdf:latex", status="PASS", detail=str(texbin))
    if typst_ready:
        return CheckResult(
            name="pdf:latex",
            status="PASS",
            detail="Not installed (optional fallback — Typst backend active).",
        )
    return CheckResult(
        name="pdf:latex",
        status="FAIL",
        detail="No PDF compiler found (install `typst` or pdflatex/xelatex/tectonic).",
    )


def _probe_pdf_inspector() -> CheckResult:
    if importlib.util.find_spec("pypdf") is not None:
        return CheckResult(name="pdf:inspector", status="PASS", detail="pypdf (pure Python)")
    pdfinfo = shutil.which("pdfinfo")
    pdftotext = shutil.which("pdftotext")
    if pdfinfo and pdftotext:
        return CheckResult(name="pdf:inspector", status="PASS", detail=f"{pdfinfo}, {pdftotext}")
    return CheckResult(
        name="pdf:inspector",
        status="FAIL",
        detail="Install `pypdf` via uv (or optional poppler for pdfinfo/pdftotext).",
    )


def _probe_obscura() -> CheckResult:
    binary = find_obscura_binary()
    if binary is None:
        return CheckResult(
            name="discover:obscura",
            status="WARN",
            detail=(
                "Optional non-stealth Obscura not installed "
                "(live-JD hydration falls back to httpx)."
            ),
        )
    try:
        out = subprocess.check_output(
            [str(binary), "--version"],
            text=True,
            stderr=subprocess.STDOUT,
            timeout=3,
        ).strip()
        return CheckResult(name="discover:obscura", status="PASS", detail=f"{out} ({binary})")
    except (OSError, subprocess.SubprocessError) as exc:
        return CheckResult(
            name="discover:obscura",
            status="WARN",
            detail=f"Obscura found at {binary} but --version failed ({type(exc).__name__}).",
        )


def _probe_browser() -> CheckResult:
    chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if chrome.is_file():
        return CheckResult(name="browser:cdp", status="PASS", detail=str(chrome))
    pw_cache = Path.home() / "Library" / "Caches" / "ms-playwright"
    if pw_cache.is_dir():
        matches = sorted(
            pw_cache.glob("chromium-*/**/Google Chrome for Testing"),
            reverse=True,
        ) + sorted(pw_cache.glob("chromium-*/**/chrome"), reverse=True)
        if matches:
            return CheckResult(
                name="browser:cdp",
                status="PASS",
                detail=f"{matches[0]} (Playwright Chromium fallback)",
            )
    return CheckResult(
        name="browser:cdp",
        status="WARN",
        detail="No Chrome or Playwright Chromium found (needed only in Step 6 browser slice).",
    )


def _probe_memory_bytes() -> int | None:
    try:
        out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=3)
        return int(out.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _probe_vault_placeholders(master_dir: Path) -> CheckResult:
    profile_path = master_dir / "profile.yaml"
    bank_path = master_dir / "experience_bank.yaml"
    if not profile_path.is_file():
        return CheckResult(
            name="vault:placeholders",
            status="WARN",
            detail="profile.yaml not found (run `jobagent init`).",
        )
    try:
        profile = MasterProfile.model_validate(
            yaml.safe_load(profile_path.read_text(encoding="utf-8")) or {}
        )
        bank = (
            ExperienceBank.model_validate(
                yaml.safe_load(bank_path.read_text(encoding="utf-8")) or {}
            )
            if bank_path.is_file()
            else None
        )
    except Exception as exc:
        return CheckResult(
            name="vault:placeholders",
            status="FAIL",
            detail=f"Master vault schema error: {type(exc).__name__}",
        )
    flagged = find_placeholder_fields(profile, bank)
    if flagged:
        return CheckResult(
            name="vault:placeholders",
            status="FAIL",
            detail=f"Unpopulated REPLACE_ME field(s): {', '.join(flagged)}",
        )
    return CheckResult(
        name="vault:placeholders",
        status="PASS",
        detail="No REPLACE_ME placeholders found in master vault.",
    )


def _probe_ollama_tags(ollama_host: str) -> tuple[bool, set[str], str]:
    try:
        resp = httpx.get(f"{ollama_host}/api/tags", timeout=3.0)
        resp.raise_for_status()
        data = resp.json()
        models = {
            str(entry.get("name", ""))
            for entry in data.get("models", [])
            if isinstance(entry, dict) and entry.get("name")
        }
        return True, models, f"Reachable ({len(models)} local model(s))"
    except (httpx.HTTPError, ValueError) as exc:
        return False, set(), f"Unreachable at {ollama_host} ({type(exc).__name__})"


def run_diagnostics(settings: Settings) -> list[CheckResult]:
    """Run read-only safety and readiness checks against the current environment."""
    results: list[CheckResult] = []

    # 1. Platform / hardware
    arch = platform.machine()
    results.append(
        CheckResult(
            name="platform:arch",
            status="PASS" if arch == "arm64" else "WARN",
            detail=f"{platform.system()} {platform.mac_ver()[0]} ({arch})",
        )
    )
    mem_bytes = _probe_memory_bytes()
    if mem_bytes is not None:
        mem_gb = mem_bytes / (1024**3)
        results.append(
            CheckResult(
                name="hardware:memory",
                status="PASS" if mem_gb >= MIN_MEMORY_GB else "WARN",
                detail=f"{mem_gb:.1f} GiB unified memory",
            )
        )
    usage = shutil.disk_usage(settings.paths.home if settings.paths.home.exists() else "/")
    free_gb = usage.free / (1024**3)
    results.append(
        CheckResult(
            name="hardware:disk_free",
            status="PASS" if free_gb >= MIN_FREE_DISK_GB else "WARN",
            detail=f"{free_gb:.1f} GiB free (keep >= {MIN_FREE_DISK_GB:.0f} GiB reserve)",
        )
    )

    # 2. Private runtime directory permissions
    home = settings.paths.home
    if not home.exists():
        results.append(
            CheckResult(
                name="state:home",
                status="FAIL",
                detail=f"{home} does not exist yet. Run `jobagent init`.",
            )
        )
    else:
        insecure = [
            str(d)
            for d in settings.paths.all_dirs()
            if d.exists() and has_group_or_other_access(d)
        ]
        if insecure:
            results.append(
                CheckResult(
                    name="security:permissions",
                    status="FAIL",
                    detail=(
                        f"Group/other access open on: {', '.join(insecure)} "
                        "(run `chmod -R go-rwx`)."
                    ),
                )
            )
        else:
            results.append(
                CheckResult(
                    name="security:permissions",
                    status="PASS",
                    detail=f"All existing dirs under {home} are owner-only (0700).",
                )
            )

        missing_master = [
            f for f in REQUIRED_MASTER_FILES if not (settings.paths.master / f).exists()
        ]
        if missing_master:
            results.append(
                CheckResult(
                    name="vault:master_files",
                    status="WARN",
                    detail=(
                        f"Missing master templates: {', '.join(missing_master)} "
                        "(run `jobagent init`)."
                    ),
                )
            )
        else:
            results.append(
                CheckResult(
                    name="vault:master_files",
                    status="PASS",
                    detail="All 6 master vault files present.",
                )
            )
        results.append(_probe_vault_placeholders(settings.paths.master))

        # 3. SQLite WAL check (only if initialized)
        if settings.paths.db_path.exists():
            try:
                mode, _ = initialize_db(settings.paths.db_path)
                results.append(
                    CheckResult(
                        name="db:sqlite_wal",
                        status="PASS" if mode.lower() == "wal" else "WARN",
                        detail=f"journal_mode={mode} ({settings.paths.db_path.name})",
                    )
                )
            except Exception as exc:
                results.append(
                    CheckResult(
                        name="db:sqlite_wal",
                        status="FAIL",
                        detail=f"SQLite check failed: {type(exc).__name__}",
                    )
                )
        else:
            results.append(
                CheckResult(
                    name="db:sqlite_wal",
                    status="WARN",
                    detail="tracker.db not created yet (run `jobagent init`).",
                )
            )

    # 4. Ollama localhost boundary & baseline models
    parsed = urlparse(settings.ollama_host)
    hostname = (parsed.hostname or "").lower()
    if hostname not in LOOPBACK_HOSTS:
        results.append(
            CheckResult(
                name="security:ollama_host",
                status="FAIL",
                detail=f"OLLAMA_HOST must be loopback-only (got {settings.ollama_host}).",
            )
        )
    else:
        results.append(
            CheckResult(
                name="security:ollama_host",
                status="PASS",
                detail=f"Loopback only ({settings.ollama_host})",
            )
        )
        ok, tags, msg = _probe_ollama_tags(settings.ollama_host)
        results.append(CheckResult(name="ollama:api", status="PASS" if ok else "FAIL", detail=msg))
        if ok:
            cloud_tags = sorted(t for t in tags if t.endswith(":cloud"))
            if cloud_tags:
                results.append(
                    CheckResult(
                        name="security:no_cloud_models",
                        status="FAIL",
                        detail=f"Disallowed :cloud model(s) detected: {', '.join(cloud_tags)}",
                    )
                )
            else:
                results.append(
                    CheckResult(
                        name="security:no_cloud_models",
                        status="PASS",
                        detail="Zero :cloud model tags present.",
                    )
                )
            for label, required, missing_status in (
                ("ollama:embed_model", settings.embed_model, "WARN"),
                ("ollama:llm_model", settings.llm_model, "FAIL"),
            ):
                present = _model_matches(required, tags)
                results.append(
                    CheckResult(
                        name=label,
                        status="PASS" if present else missing_status,
                        detail=(
                            f"{required} installed"
                            if present
                            else f"{required} missing (`ollama pull {required}`)"
                        ),
                    )
                )

    # 5. Required external CLIs & reusable PDF/browser stacks
    typst_check = _probe_typst_backend()
    results.append(typst_check)
    results.append(_probe_latex_compiler(typst_ready=typst_check.status == "PASS"))
    results.append(_probe_pdf_inspector())
    results.append(_probe_obscura())
    results.append(_probe_browser())
    for tool in ("sqlite3", "node"):
        results.append(_probe_binary(tool))

    # 6. Manual FileVault reminder
    try:
        fv = subprocess.check_output(
            ["fdesetup", "status"],
            text=True,
            stderr=subprocess.STDOUT,
            timeout=3,
        )
        fv_clean = fv.strip()
        results.append(
            CheckResult(
                name="security:filevault",
                status="PASS" if "On." in fv_clean else "FAIL",
                detail=fv_clean,
            )
        )
    except (OSError, subprocess.SubprocessError):
        results.append(
            CheckResult(
                name="security:filevault",
                status="WARN",
                detail=(
                    "Verify manually via `fdesetup status` or "
                    "System Settings → Privacy & Security."
                ),
            )
        )

    return results


def has_failures(results: list[CheckResult]) -> bool:
    """Return True if any diagnostic check failed."""
    return any(r.status == "FAIL" for r in results)
