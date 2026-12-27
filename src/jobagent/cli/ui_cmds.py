"""Local Review UI and Candidate Wallet v1.0 CLI commands (`serve-ui`, `wallet-export`)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from jobagent.cli.app import app, console, load_vault
from jobagent.config import load_settings, repo_root
from jobagent.db import connect_db, initialize_db
from jobagent.review_ui import create_review_server
from jobagent.wallet import export_candidate_wallet, write_wallet_json


@app.command("wallet-export")
def wallet_export(
    out: Annotated[
        Path | None,
        typer.Option("--out", help="Output JSON path (defaults to $JOBAGENT_HOME/wallet_v1.json)."),
    ] = None,
    include_private: bool = typer.Option(
        False,
        "--include-do-not-share",
        help="Include do_not_share bullets/projects (default False).",
    ),
) -> None:
    """Export credential-free Candidate Wallet v1.0 JSON (evidence_refs, owner-only 0600)."""
    settings = load_settings()
    profile, bank, _prefs = load_vault(settings.paths.master)
    target = out if out is not None else (settings.paths.home / "wallet_v1.json")
    initialize_db(settings.paths.db_path)
    conn = connect_db(settings.paths.db_path)
    try:
        wallet = export_candidate_wallet(
            profile,
            bank,
            conn,
            include_do_not_share=include_private,
        )
    finally:
        conn.close()
    try:
        saved = write_wallet_json(target, wallet, forbidden_root=repo_root())
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(
        f"[green]Exported Candidate Wallet v{wallet.schema_version}:[/] {saved} "
        f"(experiences={len(wallet.experiences)}, verified_qa={len(wallet.verified_answers)})"
    )


@app.command("serve-ui")
def serve_ui(
    host: str = typer.Option("127.0.0.1", "--host", help="Loopback only (127.0.0.1)."),
    port: int = typer.Option(8765, "--port", min=1024, max=65535),
) -> None:
    """Serve minimal offline Review UI bound strictly to 127.0.0.1 with CSRF protection."""
    settings = load_settings()
    try:
        server, _state = create_review_server(
            db_path=settings.paths.db_path,
            apps_dir=settings.paths.applications,
            host=host,
            port=port,
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    bound_host, bound_port = server.server_address[:2]
    console.print(
        f"[bold green]Deregret Review UI running locally at:[/] http://{bound_host}:{bound_port}/"
    )
    console.print("Press Ctrl+C to stop. Bound strictly to loopback with session CSRF protection.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        console.print("\nStopping local Review UI.")
    finally:
        server.server_close()
