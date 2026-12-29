"""OS Keychain vault, assisted board session, and 1-click tab clip-import CLI commands."""

from __future__ import annotations

import asyncio
import getpass
import subprocess
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table

from jobagent.apply.board_assist import (
    BOARD_SPECS,
    CLIP_BOOKMARKLET,
    build_board_search_url,
    get_board_credential_status,
    import_clipped_job,
    login_board_session,
    open_board_session,
    set_board_credential,
)
from jobagent.cli.app import app, console, load_vault
from jobagent.config import load_settings
from jobagent.db import connect_db, initialize_db
from jobagent.lock import PhaseLockError, acquire_phase_lock

vault_app = typer.Typer(
    name="vault",
    help="Manage board credentials strictly inside OS Keychain (never plaintext).",
    no_args_is_help=True,
)
session_app = typer.Typer(
    name="session",
    help="Open or explicitly sign in to visible assisted board sessions (zero scraping).",
    no_args_is_help=True,
)
app.add_typer(vault_app, name="vault")
app.add_typer(session_app, name="session")


def _resolve_username(username: str | None) -> str:
    if username and username.strip():
        return username.strip()
    settings = load_settings()
    profile, _bank, _prefs = load_vault(settings.paths.master)
    return profile.identity.email


@vault_app.command("set-credential")
def vault_set_credential(
    board: str = typer.Argument(..., help="linkedin | naukri | indeed | wellfound"),
    username: Annotated[
        str | None,
        typer.Option("--username", help="Account email/phone (defaults to profile.yaml email)."),
    ] = None,
) -> None:
    """Prompt securely via getpass and save board password into OS Keychain only."""
    try:
        resolved_user = _resolve_username(username)
        secret = getpass.getpass(f"Password for {board} ({resolved_user}): ")
        service = set_board_credential(board, resolved_user, secret)
        del secret
    except (ValueError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Stored credential securely in OS Keychain:[/] {service}")


@vault_app.command("status")
def vault_status(
    username: Annotated[
        str | None,
        typer.Option("--username", help="Account email/phone (defaults to profile.yaml email)."),
    ] = None,
) -> None:
    """Display ONLY SET / MISSING Keychain status (never prints secrets)."""
    try:
        resolved_user = _resolve_username(username)
    except (ValueError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    table = Table(title="Board Keychain Credential Status")
    table.add_column("Board", style="cyan")
    table.add_column("Keychain Service")
    table.add_column("Status", style="bold")
    for board_name, spec in BOARD_SPECS.items():
        st = get_board_credential_status(board_name, resolved_user)
        color = "green" if st == "SET" else "yellow"
        table.add_row(board_name, spec.service_name, f"[{color}]{st}[/{color}]")
    console.print(table)


@session_app.command("open")
def session_open(
    board: str = typer.Argument(..., help="linkedin | naukri | indeed | wellfound"),
    cdp_url: str = typer.Option("http://127.0.0.1:9222", "--cdp-url"),
) -> None:
    """Open board page inside the visible isolated Chromium window."""
    settings = load_settings()
    try:
        with acquire_phase_lock(settings.paths.phase_lock, f"phase_b_open_{board}"):
            res = asyncio.run(open_board_session(board, cdp_url=cdp_url))
    except (PhaseLockError, ValueError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Opened {res['board']} (visible manual session):[/] {res['url']}")


@session_app.command("login")
def session_login(
    board: str = typer.Argument(..., help="linkedin | naukri | indeed | wellfound"),
    username: Annotated[
        str | None,
        typer.Option("--username", help="Account email/phone (defaults to profile.yaml email)."),
    ] = None,
    cdp_url: str = typer.Option("http://127.0.0.1:9222", "--cdp-url"),
) -> None:
    """Explicit origin-allowlisted Keychain login in visible Chromium (pauses on OTP/CAPTCHA)."""
    settings = load_settings()
    try:
        resolved_user = _resolve_username(username)
        with acquire_phase_lock(settings.paths.phase_lock, f"phase_b_login_{board}"):
            res = asyncio.run(
                login_board_session(board, username=resolved_user, cdp_url=cdp_url)
            )
    except (PhaseLockError, ValueError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(
        f"[green]Session login status={res['status']}[/] "
        f"(attempted={res['login_attempted']}, host={res['host']})"
    )
    console.print(f"  Next: {res['next_action']}")


@session_app.command("search")
def session_search(
    board: str = typer.Argument(..., help="linkedin | naukri | indeed | wellfound | all"),
    query: str = typer.Option("Python Rust Backend Distributed Systems", "--query"),
    location: str = typer.Option("India", "--location"),
    exp_years: int = typer.Option(4, "--exp-years", min=0, max=20),
    open_tabs: bool = typer.Option(
        False, "--open", help="Open generated search URLs in visible Chromium via CDP."
    ),
    cdp_url: str = typer.Option("http://127.0.0.1:9222", "--cdp-url"),
) -> None:
    """Print (or open) clean pre-filtered India engineering search URLs (zero scraping)."""
    targets = list(BOARD_SPECS) if board.strip().lower() == "all" else [board.strip().lower()]
    urls: list[tuple[str, str]] = []
    try:
        for b in targets:
            urls.append(
                (
                    b,
                    build_board_search_url(b, query=query, location=location, exp_years=exp_years),
                )
            )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    for b, url in urls:
        console.print(f"[cyan]{b}:[/] {url}")

    if open_tabs:
        from jobagent.apply.greenhouse_adapter import verify_localhost_cdp

        async def _open_all() -> None:
            from playwright.async_api import async_playwright

            safe_cdp = verify_localhost_cdp(cdp_url)
            async with async_playwright() as pw:
                browser = await pw.chromium.connect_over_cdp(safe_cdp)
                ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
                for _b, url in urls:
                    pg = await ctx.new_page()
                    await pg.goto(url, wait_until="domcontentloaded", timeout=30_000)

        asyncio.run(_open_all())


@app.command("clip-import")
def clip_import(
    file_path: Annotated[
        Path | None,
        typer.Option("--file", help="Path to clipped JSON file."),
    ] = None,
    clipboard: bool = typer.Option(
        False, "--clipboard", help="Read clipped JSON from macOS clipboard (pbpaste)."
    ),
    stdin: bool = typer.Option(False, "--stdin", help="Read clipped JSON from stdin."),
    show_bookmarklet: bool = typer.Option(
        False, "--show-bookmarklet", help="Print the local zero-network bookmarklet JS and exit."
    ),
) -> None:
    """Import a 1-click clipped LinkedIn/Naukri/Indeed tab with dedup & direct-ATS routing."""
    if show_bookmarklet:
        console.print(CLIP_BOOKMARKLET)
        return

    sources = sum(bool(x) for x in (file_path is not None, clipboard, stdin))
    if sources != 1:
        console.print("[red]Provide exactly one of --file, --clipboard, or --stdin.[/red]")
        raise typer.Exit(code=1)

    if file_path is not None:
        raw = file_path.read_text(encoding="utf-8")
    elif clipboard:
        raw = subprocess.check_output(["pbpaste"], text=True, timeout=5)
    else:
        raw = sys.stdin.read()

    settings = load_settings()
    initialize_db(settings.paths.db_path)
    conn = connect_db(settings.paths.db_path)
    try:
        res = import_clipped_job(conn, raw)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    finally:
        conn.close()

    console.print(
        f"[green]Clipped[/] {res.company} — {res.title} "
        f"(route={res.preferred_route}, ats={res.ats_type.value}, "
        f"inserted={res.upsert_stats.inserted}, dup={res.upsert_stats.duplicates_skipped}, "
        f"soft_dup={res.upsert_stats.soft_dups_flagged})"
    )
    if res.already_applied_match_id is not None:
        console.print(
            f"[yellow]  DUPLICATE GUARD:[/] Matches already-applied "
            f"JOB-{res.already_applied_match_id:04d} — skip re-applying!"
        )
