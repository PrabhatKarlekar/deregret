"""Tracking, learning, and funnel-report CLI commands (`learn`, `track`, `report`)."""

from __future__ import annotations

from typing import Annotated

import typer
from rich.table import Table

from jobagent.cli.app import app, console
from jobagent.config import load_settings
from jobagent.db import connect_db, initialize_db
from jobagent.models import ApplicationStatus
from jobagent.tracker import (
    build_funnel_report,
    list_active_corrections,
    record_application_status,
    save_user_correction,
)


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
        help=(
            "NEEDS_USER|SUBMITTED_PENDING|APPLIED|OA|SCREEN|"
            "INTERVIEW|OFFER|REJECTED|WITHDRAWN|STALE"
        ),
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

    t_funnel = Table(title="Outcome Funnel")
    t_funnel.add_column("Stage", style="cyan")
    t_funnel.add_column("Count", justify="right")
    t_funnel.add_column("Rate vs Applied", justify="right")
    rates = {
        "OA": f"{rep.conversion_rates['oa_rate']}% (OA+)",
        "SCREEN": f"{rep.conversion_rates['screen_rate']}% (Screen+)",
        "INTERVIEW": f"{rep.conversion_rates['interview_rate']}% (Interview+)",
        "OFFER": f"{rep.conversion_rates['offer_rate']}%",
    }
    for stage, count in rep.outcome_funnel.items():
        t_funnel.add_row(stage, str(count), rates.get(stage, "-"))
    console.print(t_funnel)

    if rep.top_companies_actionable:
        t_co = Table(title="Top Actionable Companies")
        t_co.add_column("Company", style="green")
        t_co.add_column("Count", justify="right")
        for k, v in rep.top_companies_actionable:
            t_co.add_row(k, str(v))
        console.print(t_co)
