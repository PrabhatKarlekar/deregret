"""Tailoring, review-queue, and browser-fill CLI commands (`prepare`, `review`, `fill`)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table

from jobagent.apply.greenhouse_adapter import fill_greenhouse_cdp
from jobagent.cli.app import app, console, load_vault
from jobagent.config import load_settings
from jobagent.db import connect_db, initialize_db
from jobagent.lock import PhaseLockError, acquire_phase_lock
from jobagent.models import assert_no_placeholders
from jobagent.pipeline import _row_to_job, fetch_review_queue, prepare_job_packet


@app.command()
def prepare(
    job_ref: str = typer.Argument(..., help="Numeric job ID or canonical job_key."),
    max_pages: int = typer.Option(1, "--max-pages", min=1, max=2),
    docx: bool = typer.Option(True, "--docx/--no-docx"),
    pdf_backend: str = typer.Option(
        "auto",
        "--pdf-backend",
        help="PDF renderer: auto (prefers typst) | typst | latex.",
    ),
) -> None:
    """Build grounded tailored PDF (+ optional DOCX), evidence_map.json, and QA checks."""
    settings = load_settings()
    profile, bank, _ = load_vault(settings.paths.master)
    try:
        assert_no_placeholders(profile, bank)
        with acquire_phase_lock(settings.paths.phase_lock, "phase_a_prepare"):
            initialize_db(settings.paths.db_path)
            conn = connect_db(settings.paths.db_path)
            try:
                job_id, artifacts = prepare_job_packet(
                    conn,
                    job_ref=job_ref,
                    profile=profile,
                    bank=bank,
                    apps_dir=settings.paths.applications,
                    write_docx=docx,
                    max_pages=max_pages,
                    pdf_backend=pdf_backend,
                )
            finally:
                conn.close()
    except (PhaseLockError, LookupError, ValueError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Prepared JOB-{job_id:04d} ({artifacts.pdf_backend}):[/] {artifacts.out_dir}"
    )
    console.print(f"  fact_guard={'PASS' if artifacts.fact_guard.passed else 'FAIL'}")
    console.print(
        f"  pdf_qa={'PASS' if artifacts.pdf_qa.passed else 'FAIL'} "
        f"(pages={artifacts.pdf_qa.page_count}, chars={artifacts.pdf_qa.extracted_chars})"
    )


@app.command()
def review(
    status: Annotated[
        str | None,
        typer.Option(
            "--status",
            help="Filter by exact status (e.g. PREPARED, ELIGIBILITY_UNKNOWN).",
        ),
    ] = None,
    include_unknown: bool = typer.Option(
        False,
        "--include-unknown",
        help="Include ELIGIBILITY_UNKNOWN roles in the default table.",
    ),
    limit: int = typer.Option(50, "--limit", min=1, max=500),
) -> None:
    """List actionable jobs awaiting human review, preparation, or SUBMITTED_PENDING check."""
    settings = load_settings()
    initialize_db(settings.paths.db_path)
    conn = connect_db(settings.paths.db_path)
    try:
        rows = fetch_review_queue(
            conn,
            status_filter=status,
            include_unknown=include_unknown,
            limit=limit,
        )
    finally:
        conn.close()

    table = Table(title=f"JobAgent Review Queue ({len(rows)} shown)")
    table.add_column("ID", style="cyan")
    table.add_column("Company")
    table.add_column("Title")
    table.add_column("Status", style="bold")
    table.add_column("Score")
    table.add_column("ATS")
    for r in rows:
        score = str(r["llm_fit_score"]) if r["llm_fit_score"] is not None else "-"
        dup_flag = " (soft-dup)" if r["soft_dup_of_job_id"] else ""
        table.add_row(
            f"JOB-{r['id']:04d}",
            str(r["company"]),
            str(r["title"]) + dup_flag,
            str(r["status"]),
            score,
            str(r["ats_type"] or "-"),
        )
    console.print(table)


@app.command()
def fill(
    job_ref: str = typer.Argument(..., help="Numeric job ID or canonical job_key."),
    cdp_url: str = typer.Option("http://127.0.0.1:9222", "--cdp-url"),
) -> None:
    """Open isolated visible browser over CDP, fill safe Greenhouse fields, hard-stop."""
    settings = load_settings()
    profile, bank, _ = load_vault(settings.paths.master)
    try:
        assert_no_placeholders(profile, bank)
        with acquire_phase_lock(settings.paths.phase_lock, "phase_b_fill"):
            initialize_db(settings.paths.db_path)
            conn = connect_db(settings.paths.db_path)
            try:
                if job_ref.isdigit():
                    row = conn.execute(
                        "SELECT * FROM jobs WHERE id = ?", (int(job_ref),)
                    ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT * FROM jobs WHERE job_key = ?", (job_ref,)
                    ).fetchone()
                if row is None:
                    raise LookupError(f"Job not found: {job_ref}")
                job = _row_to_job(row)
                rv = conn.execute(
                    "SELECT pdf_path, fact_guard_passed, pdf_qa_passed FROM resume_versions "
                    "WHERE job_id = ? ORDER BY id DESC LIMIT 1",
                    (int(row["id"]),),
                ).fetchone()
            finally:
                conn.close()

            if job.ats_type.value != "greenhouse":
                console.print(
                    f"[yellow]Automated adapter currently targets Greenhouse only "
                    f"(got {job.ats_type.value}). Open manually:[/] {job.canonical_apply_url}"
                )
                raise typer.Exit(code=2)
            if rv is None:
                console.print(
                    f"[red]No prepared PDF yet. Run `jobagent prepare {job_ref}` first.[/red]"
                )
                raise typer.Exit(code=1)
            if not (int(rv["fact_guard_passed"]) and int(rv["pdf_qa_passed"])):
                console.print(
                    f"[red]Refusing to upload unverified PDF for {job_ref}: "
                    f"fact_guard_passed={rv['fact_guard_passed']}, "
                    f"pdf_qa_passed={rv['pdf_qa_passed']}.[/red]"
                )
                raise typer.Exit(code=1)

            pdf_path = Path(str(rv["pdf_path"]))
            summary = asyncio.run(
                fill_greenhouse_cdp(
                    job=job,
                    profile=profile,
                    pdf_path=pdf_path,
                    out_dir=pdf_path.parent,
                    cdp_url=cdp_url,
                )
            )
    except (PhaseLockError, LookupError, ValueError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Paused at {summary['state']}[/] — filled={len(summary['filled'])}, "
        f"flagged_blank={summary['flagged_count']}, resume_uploaded={summary['resume_uploaded']}"
    )
    console.print(f"  Review checklist: {summary['checklist']}")
