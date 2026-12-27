"""Scoring and offline hard-gate sweep CLI commands (`rank`, `sweep-gates`)."""

from __future__ import annotations

from typing import Annotated

import typer

from jobagent.cli.app import app, console, load_vault
from jobagent.config import load_settings
from jobagent.db import connect_db, initialize_db
from jobagent.lock import PhaseLockError, acquire_phase_lock
from jobagent.match.embed_filter import ollama_embed
from jobagent.match.llm_scorer import ollama_chat_json
from jobagent.pipeline import rank_discovered_jobs, sweep_hard_gates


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
    profile, bank, prefs = load_vault(settings.paths.master)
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
    _profile, _bank, prefs = load_vault(settings.paths.master)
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
