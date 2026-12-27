"""Discovery and manual-import CLI commands (`import`, `scan`)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from jobagent.cli.app import app, console, load_vault, load_yaml_file
from jobagent.config import load_settings
from jobagent.db import connect_db, initialize_db
from jobagent.discover.ats_feeds import fetch_watchlist
from jobagent.discover.extra_platforms import fetch_extra_platforms
from jobagent.discover.hiringcafe_mcp import search_hiringcafe
from jobagent.discover.manual_import import build_manual_job
from jobagent.discover.obscura_fetcher import build_fetcher
from jobagent.lock import PhaseLockError, acquire_phase_lock
from jobagent.pipeline import upsert_jobs, verify_short_jds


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
    cfg = load_yaml_file(settings.paths.master / "target_companies.yaml")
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
                    known_wd = {
                        str(val)
                        for r in wd_rows
                        for val in (r["job_key"], r["canonical_apply_url"])
                    }
                    ex_jobs, ex_errors = fetch_extra_platforms(cfg, known_workday_keys=known_wd)
                    jobs.extend(ex_jobs)
                    errors.extend(ex_errors)
                if hiringcafe and hc_queries:
                    known_rows = conn.execute(
                        "SELECT ats_req_id FROM jobs "
                        "WHERE source = 'hiringcafe_mcp' AND ats_req_id IS NOT NULL"
                    ).fetchall()
                    known_ids = {str(r["ats_req_id"]) for r in known_rows}
                    bounded = [
                        {**q, "limit": min(int(q.get("limit", limit_per_query)), limit_per_query)}
                        for q in hc_queries
                    ]
                    hc_jobs, hc_errors = search_hiringcafe(queries=bounded, known_req_ids=known_ids)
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


@app.command("verify-jds")
def verify_jds(
    fetcher: str = typer.Option(
        "auto",
        "--fetcher",
        help="Public JD fetcher: auto (prefers non-stealth obscura) | obscura | httpx.",
    ),
    min_jd_chars: int = typer.Option(
        400, "--min-jd-chars", min=50, max=5000, help="Only hydrate JDs shorter than this length."
    ),
    limit: int = typer.Option(25, "--limit", min=1, max=200),
    delay: float = typer.Option(2.0, "--delay", min=0.0, max=30.0, help="Per-host polite delay."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Report changes without updating SQLite."
    ),
) -> None:
    """Hydrate short public JDs (Phase A read-only) and re-run hard gates (e.g., live YoE)."""
    settings = load_settings()
    _profile, _bank, prefs = load_vault(settings.paths.master)
    try:
        active_fetcher = build_fetcher(fetcher)
        with acquire_phase_lock(settings.paths.phase_lock, "phase_a_verify_jds"):
            initialize_db(settings.paths.db_path)
            conn = connect_db(settings.paths.db_path)
            try:
                stats = verify_short_jds(
                    conn,
                    prefs=prefs,
                    fetcher=active_fetcher,
                    min_jd_chars=min_jd_chars,
                    limit=limit,
                    delay_seconds=delay,
                    dry_run=dry_run,
                )
            finally:
                conn.close()
    except (PhaseLockError, ValueError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    tag = "DRY-RUN" if dry_run else "Verified"
    console.print(
        f"[green]{tag} short JDs ({fetcher}):[/] scanned={stats.scanned}, "
        f"hydrated={stats.hydrated}, filtered_out={stats.filtered_out}, "
        f"unknown={stats.marked_unknown}, maintenance={stats.maintenance_skipped}, "
        f"errors={stats.errors}"
    )
