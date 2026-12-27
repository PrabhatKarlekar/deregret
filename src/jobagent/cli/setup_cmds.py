"""Workspace initialization and diagnostic CLI commands (`init`, `doctor`)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import typer
from rich.table import Table

from jobagent.cli.app import app, console
from jobagent.config import ensure_private_dirs, load_settings, templates_dir
from jobagent.db import initialize_db
from jobagent.doctor import has_failures, run_diagnostics


def init_workspace(
    home_override: Path | None = None,
) -> tuple[list[Path], list[str], list[str], str]:
    """Create private 0700 state dirs, copy missing blank templates safely, and migrate SQLite."""
    settings = load_settings(home_override)
    created_dirs = ensure_private_dirs(settings.paths)

    copied_files: list[str] = []
    skipped_files: list[str] = []
    src_dir = templates_dir()
    for src in sorted(src_dir.iterdir()):
        if not src.is_file():
            continue
        dst = settings.paths.master / src.name
        if dst.exists():
            skipped_files.append(src.name)
            continue
        shutil.copy2(src, dst)
        os.chmod(dst, 0o600)
        copied_files.append(src.name)

    journal_mode, _ = initialize_db(settings.paths.db_path)

    if shutil.which("tmutil"):
        for target in (settings.paths.browser_profile, settings.paths.logs):
            subprocess.run(
                ["tmutil", "addexclusion", str(target)],
                check=False,
                capture_output=True,
            )

    return created_dirs, copied_files, skipped_files, journal_mode


@app.command()
def init() -> None:
    """Initialize $JOBAGENT_HOME (chmod 700), blank master/ templates, and SQLite WAL ledger."""
    settings = load_settings()
    created_dirs, copied_files, skipped_files, journal_mode = init_workspace()
    console.print(f"[bold green]Initialized private state at:[/] {settings.paths.home}")
    console.print(f"  Created directories: {len(created_dirs)}")
    copied_msg = ", ".join(copied_files) if copied_files else "none"
    skipped_msg = ", ".join(skipped_files) if skipped_files else "none"
    console.print(f"  Copied blank templates: {copied_msg}")
    console.print(f"  Preserved existing files: {skipped_msg}")
    console.print(f"  SQLite journal mode: {journal_mode}")


@app.command()
def doctor() -> None:
    """Run read-only environment, security, Ollama, and tool readiness diagnostics."""
    settings = load_settings()
    results = run_diagnostics(settings)

    table = Table(title=f"JobAgent Doctor — {settings.paths.home}")
    table.add_column("Check", style="cyan")
    table.add_column("Status", style="bold")
    table.add_column("Detail")

    color_map = {"PASS": "green", "WARN": "yellow", "FAIL": "red"}
    for item in results:
        color = color_map[item.status]
        table.add_row(item.name, f"[{color}]{item.status}[/{color}]", item.detail)

    console.print(table)
    if has_failures(results):
        raise typer.Exit(code=1)
