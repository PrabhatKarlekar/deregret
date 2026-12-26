"""Command-line interface for JobAgent (explicitly NO apply-all bulk submit command)."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path
from typing import Annotated

import typer
import yaml
from rich.console import Console
from rich.table import Table

from jobagent.apply.greenhouse_adapter import fill_greenhouse_cdp
from jobagent.config import ensure_private_dirs, load_settings, templates_dir
from jobagent.db import connect_db, initialize_db
from jobagent.discover.ats_feeds import fetch_watchlist
from jobagent.discover.extra_platforms import fetch_extra_platforms
from jobagent.discover.hiringcafe_mcp import search_hiringcafe
from jobagent.discover.manual_import import build_manual_job
from jobagent.doctor import has_failures, run_diagnostics
from jobagent.lock import PhaseLockError, acquire_phase_lock
from jobagent.match.embed_filter import ollama_embed
from jobagent.match.hard_gates import Preferences
from jobagent.match.llm_scorer import ollama_chat_json
from jobagent.models import ApplicationStatus, ExperienceBank, MasterProfile
from jobagent.pipeline import (
    _row_to_job,
    fetch_review_queue,
    prepare_job_packet,
    rank_discovered_jobs,
    sweep_hard_gates,
    upsert_jobs,
)
from jobagent.tracker import (
    build_funnel_report,
    list_active_corrections,
    record_application_status,
    save_user_correction,
)

app = typer.Typer(
    name="jobagent",
    help="Local-first, human-gated job application assistant for Apple Silicon macOS.",
    no_args_is_help=True,
)
console = Console()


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


def _load_yaml_file(path: Path) -> dict:
    if not path.is_file():
        console.print(f"[red]Missing required file:[/] {path} (run `jobagent init`).")
        raise typer.Exit(code=1)
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _load_vault(master_dir: Path) -> tuple[MasterProfile, ExperienceBank, Preferences]:
    profile = MasterProfile.model_validate(_load_yaml_file(master_dir / "profile.yaml"))
    bank = ExperienceBank.model_validate(_load_yaml_file(master_dir / "experience_bank.yaml"))
    prefs = Preferences.model_validate(_load_yaml_file(master_dir / "preferences.yaml"))
    return profile, bank, prefs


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


@app.command("import")
def import_job(
    url: str = typer.Option(..., "--url", help="Posting or application URL."),
    company: str = typer.Option(..., "--company", help="Employer name."),
    title: str = typer.Option(..., "--title", help="Role title."),
    location: str = typer.Option("unknown", "--location", help="Location string."),
    work_mode: str = typer.Option("unknown", "--work-mode", help="remote|hybrid|onsite|unknown"),
    employment_type: str = typer.Option("unknown", "--employment-type"),
    jd: str | None = typer.Option(None, "--jd", help="Inline job description text."),
    jd_file: Annotated[
        Path | None,
        typer.Option("--jd-file", help="Path to plain-text JD file."),
    ] = None,
) -> None:
    """Manually import a job URL + JD text (compliance-safe path for LinkedIn/Naukri)."""
    if (jd is None) == (jd_file is None):
        console.print("[red]Provide exactly one of --jd or --jd-file.[/red]")
        raise typer.Exit(code=1)
    jd_text = jd if jd is not None else jd_file.read_text(encoding="utf-8")  # type: ignore[union-attr]
    posting = build_manual_job(
        url=url,
        company=company,
        title=title,
        location=location,
        work_mode=work_mode,
        employment_type=employment_type,
        jd_text=jd_text,
    )
    settings = load_settings()
    initialize_db(settings.paths.db_path)
    conn = connect_db(settings.paths.db_path)
    try:
        stats = upsert_jobs(conn, [posting])
    finally:
        conn.close()
    console.print(
        f"[green]Imported[/] {posting.company} — {posting.title} "
        f"(inserted={stats.inserted}, upgraded={stats.upgraded_source}, "
        f"dup={stats.duplicates_skipped}, soft_dup={stats.soft_dups_flagged})"
    )


@app.command()
def scan(
    hiringcafe: bool = typer.Option(
        False,
        "--hiringcafe",
        help="Also query HiringCafe public MCP using hiringcafe_queries in target_companies.yaml.",
    ),
    extra: bool = typer.Option(
        False,
        "--extra-platforms",
        help="Also query configured Workday, Amazon Jobs, Remotive, Arbeitnow, SmartRecruiters.",
    ),
    limit_per_query: int = typer.Option(5, "--limit-per-query", min=1, max=25),
) -> None:
    """Discover postings from ATS JSON feeds, extra public platforms, and HiringCafe MCP."""
    settings = load_settings()
    cfg = _load_yaml_file(settings.paths.master / "target_companies.yaml")
    companies = cfg.get("companies") or []
    hc_queries = cfg.get("hiringcafe_queries") or []
    if not companies and not extra and not (hiringcafe and hc_queries):
        console.print(
            "[yellow]No companies or hiringcafe_queries configured in "
            "master/target_companies.yaml yet.[/yellow]"
        )
        return
    try:
        with acquire_phase_lock(settings.paths.phase_lock, "phase_a_scan"):
            jobs, errors = fetch_watchlist(companies) if companies else ([], [])
            initialize_db(settings.paths.db_path)
            conn = connect_db(settings.paths.db_path)
            try:
                if extra:
                    wd_rows = conn.execute(
                        "SELECT job_key, canonical_apply_url FROM jobs WHERE source = 'workday'"
                    ).fetchall()
                    known_wd: set[str] = set()
                    for r in wd_rows:
                        known_wd.add(str(r["job_key"]))
                        known_wd.add(str(r["canonical_apply_url"]))
                    ex_jobs, ex_errors = fetch_extra_platforms(cfg, known_workday_keys=known_wd)
                    jobs.extend(ex_jobs)
                    errors.extend(ex_errors)
                if hiringcafe and hc_queries:
                    known_rows = conn.execute(
                        "SELECT ats_req_id FROM jobs "
                        "WHERE source = 'hiringcafe_mcp' AND ats_req_id IS NOT NULL"
                    ).fetchall()
                    known_ids = {str(r["ats_req_id"]) for r in known_rows}
                    bounded_queries = [
                        {**q, "limit": min(int(q.get("limit", limit_per_query)), limit_per_query)}
                        for q in hc_queries
                    ]
                    hc_jobs, hc_errors = search_hiringcafe(
                        queries=bounded_queries,
                        known_req_ids=known_ids,
                    )
                    jobs.extend(hc_jobs)
                    errors.extend(hc_errors)
                stats = upsert_jobs(conn, jobs)
            finally:
                conn.close()
    except PhaseLockError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Scan complete:[/] fetched={len(jobs)}, inserted={stats.inserted}, "
        f"upgraded={stats.upgraded_source}, dup={stats.duplicates_skipped}, "
        f"soft_dup={stats.soft_dups_flagged}"
    )
    for err in errors:
        console.print(f"[yellow]  WARN:[/] {err}")


@app.command()
def rank(
    limit: int = typer.Option(30, "--limit", min=1, max=1000, help="Max DISCOVERED rows to scan."),
    llm_limit: Annotated[
        int | None,
        typer.Option("--llm-limit", min=1, max=200, help="Cap Pass-2 LLM calls to top N embedded."),
    ] = None,
    embed_only: bool = typer.Option(
        False,
        "--embed-only",
        help="Run Pass-0 gates + Pass-1 embeddings only (fast, low heat; keeps winners pending).",
    ),
    cooldown: float = typer.Option(
        0.0,
        "--cooldown",
        min=0.0,
        max=30.0,
        help="Seconds to pause between Pass-2 LLM calls (reduces fanless laptop heat).",
    ),
    use_embed: bool = typer.Option(True, "--embed/--no-embed", help="Use Pass-1 local embeddings."),
    use_llm: bool = typer.Option(True, "--llm/--no-llm", help="Use Pass-2 local LLM rubric."),
    model: Annotated[
        str | None,
        typer.Option("--model", help="Override Ollama model (e.g. qwen3.5:9b for Phase A solo)."),
    ] = None,
) -> None:
    """Apply hard gates, contiguous Pass-1 embeddings, and contiguous Pass-2 LLM rubric."""
    settings = load_settings()
    profile, bank, prefs = _load_vault(settings.paths.master)
    llm_model = model or settings.llm_model
    if llm_model.endswith(":cloud"):
        console.print(f"[red]Refusing disallowed cloud model tag: {llm_model}[/red]")
        raise typer.Exit(code=1)

    embed_fn = (
        (
            lambda text: ollama_embed(
                text,
                ollama_host=settings.ollama_host,
                model=settings.embed_model,
            )
        )
        if use_embed
        else None
    )
    chat_fn = (
        (
            lambda sys_p, usr_p, schema: ollama_chat_json(
                sys_p,
                usr_p,
                schema,
                ollama_host=settings.ollama_host,
                model=llm_model,
            )
        )
        if (use_llm and not embed_only)
        else None
    )

    try:
        with acquire_phase_lock(settings.paths.phase_lock, "phase_a_rank"):
            initialize_db(settings.paths.db_path)
            conn = connect_db(settings.paths.db_path)
            try:
                stats = rank_discovered_jobs(
                    conn,
                    prefs=prefs,
                    profile=profile,
                    bank=bank,
                    embed_fn=embed_fn,
                    chat_fn=chat_fn,
                    limit=limit,
                    llm_limit=llm_limit,
                    embed_only=embed_only,
                    cooldown_seconds=cooldown,
                )
            finally:
                conn.close()
    except PhaseLockError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Ranked {stats.processed} job(s):[/] "
        f"shortlisted={stats.shortlisted}, review={stats.review_queue}, "
        f"pending_llm={stats.gates_only_passed}, unknown_elig={stats.eligibility_unknown}, "
        f"filtered={stats.filtered_out}, errors={stats.errors}"
    )


@app.command()
def prepare(
    job_ref: str = typer.Argument(..., help="Numeric job ID or canonical job_key."),
    max_pages: int = typer.Option(1, "--max-pages", min=1, max=2),
    docx: bool = typer.Option(True, "--docx/--no-docx"),
) -> None:
    """Build grounded tailored PDF (+ optional DOCX), evidence_map.json, and QA checks."""
    settings = load_settings()
    profile, bank, _ = _load_vault(settings.paths.master)
    try:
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
                )
            finally:
                conn.close()
    except (PhaseLockError, LookupError, ValueError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(f"[green]Prepared JOB-{job_id:04d}:[/] {artifacts.out_dir}")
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
    profile, _, _ = _load_vault(settings.paths.master)
    try:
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
    except (PhaseLockError, LookupError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[green]Paused at {summary['state']}[/] — filled={len(summary['filled'])}, "
        f"flagged_blank={summary['flagged_count']}, resume_uploaded={summary['resume_uploaded']}"
    )
    console.print(f"  Review checklist: {summary['checklist']}")


@app.command()
def learn(
    scope: Annotated[
        str | None,
        typer.Option(
            "--scope",
            help="resume_style | skill_claim | screening_answer | filter_rule",
        ),
    ] = None,
    rule: Annotated[
        str | None,
        typer.Option("--rule", help="Verified correction text to persist."),
    ] = None,
) -> None:
    """Save a verified correction or list active learning rules."""
    settings = load_settings()
    initialize_db(settings.paths.db_path)
    conn = connect_db(settings.paths.db_path)
    try:
        if scope and rule:
            cid = save_user_correction(conn, scope=scope, rule_text=rule)
            console.print(f"[green]Saved correction #{cid}[/] ({scope}).")
        elif scope or rule:
            console.print("[red]Provide both --scope and --rule to save a correction.[/red]")
            raise typer.Exit(code=1)
        items = list_active_corrections(conn)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    finally:
        conn.close()

    table = Table(title=f"Active Corrections ({len(items)})")
    table.add_column("ID", style="cyan")
    table.add_column("Scope")
    table.add_column("Rule")
    for item in items:
        table.add_row(str(item["id"]), str(item["scope"]), str(item["rule_text"]))
    console.print(table)


@app.command()
def track(
    job_ref: str = typer.Argument(..., help="Numeric job ID or canonical job_key."),
    status: str = typer.Option(
        ...,
        "--status",
        help="NEEDS_USER|SUBMITTED_PENDING|APPLIED|INTERVIEW|OFFER|REJECTED|WITHDRAWN|STALE",
    ),
    evidence: str = typer.Option(
        "", "--evidence", help="Confirmation text/ID (required for APPLIED)."
    ),
    follow_up: Annotated[str | None, typer.Option("--follow-up", help="YYYY-MM-DD")] = None,
    next_action: Annotated[str | None, typer.Option("--next-action")] = None,
) -> None:
    """Record application outcome (APPLIED without --evidence becomes SUBMITTED_PENDING)."""
    settings = load_settings()
    initialize_db(settings.paths.db_path)
    conn = connect_db(settings.paths.db_path)
    try:
        parsed_status = ApplicationStatus(status.upper())
        job_id, effective = record_application_status(
            conn,
            job_ref=job_ref,
            status=parsed_status,
            evidence=evidence,
            follow_up_date=follow_up,
            next_action=next_action,
        )
    except (ValueError, LookupError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    finally:
        conn.close()

    note = ""
    if (
        parsed_status == ApplicationStatus.APPLIED
        and effective == ApplicationStatus.SUBMITTED_PENDING
    ):
        note = " (downgraded from APPLIED — missing --evidence confirmation)"
    console.print(f"[green]Updated JOB-{job_id:04d} -> {effective.value}[/]{note}")


@app.command("sweep-gates")
def sweep_gates(
    include_review: bool = typer.Option(
        False,
        "--include-review",
        help="Also re-check SHORTLISTED, REVIEW_QUEUE, and PREPARED rows.",
    ),
    include_unknown: bool = typer.Option(
        False,
        "--include-unknown",
        help="Also re-check ELIGIBILITY_UNKNOWN rows.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Report what would change without modifying SQLite.",
    ),
) -> None:
    """Re-apply Pass-0 hard gates offline (0 GPU; never deletes rows or touches APPLIED)."""
    settings = load_settings()
    _profile, _bank, prefs = _load_vault(settings.paths.master)
    initialize_db(settings.paths.db_path)
    conn = connect_db(settings.paths.db_path)
    try:
        stats = sweep_hard_gates(
            conn,
            prefs=prefs,
            include_review=include_review,
            include_unknown=include_unknown,
            dry_run=dry_run,
        )
    finally:
        conn.close()

    tag = "DRY-RUN" if dry_run else "Applied"
    console.print(
        f"[green]{tag} sweep:[/] scanned={stats.scanned}, filtered_out={stats.filtered_out}, "
        f"unknown={stats.marked_unknown}, kept={stats.kept}"
    )
    for reason, count in sorted((stats.reasons or {}).items(), key=lambda kv: (-kv[1], kv[0])):
        console.print(f"  {reason}: {count}")


@app.command()
def report() -> None:
    """Summarize funnel conversion counts by status, source, and top actionable companies."""
    settings = load_settings()
    initialize_db(settings.paths.db_path)
    conn = connect_db(settings.paths.db_path)
    try:
        rep = build_funnel_report(conn)
    finally:
        conn.close()

    console.print(f"[bold]Total Jobs in Ledger:[/] {rep.total_jobs}")
    t_status = Table(title="By Status")
    t_status.add_column("Status", style="cyan")
    t_status.add_column("Count", justify="right")
    for k, v in rep.by_status.items():
        t_status.add_row(k, str(v))
    console.print(t_status)

    t_src = Table(title="By Source")
    t_src.add_column("Source", style="cyan")
    t_src.add_column("Count", justify="right")
    for k, v in rep.by_source.items():
        t_src.add_row(k, str(v))
    console.print(t_src)

    if rep.top_companies_actionable:
        t_co = Table(title="Top Actionable Companies")
        t_co.add_column("Company", style="green")
        t_co.add_column("Count", justify="right")
        for k, v in rep.top_companies_actionable:
            t_co.add_row(k, str(v))
        console.print(t_co)


if __name__ == "__main__":
    app()
