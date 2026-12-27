"""Command-line interface package for JobAgent (NO bulk apply-all command)."""

from __future__ import annotations

# Import command modules to register all Typer commands on `app`.
from jobagent.cli import (  # noqa: F401
    apply_cmds,
    board_cmds,
    discover_cmds,
    rank_cmds,
    setup_cmds,
    track_cmds,
    ui_cmds,
)
from jobagent.cli.app import app, console
from jobagent.cli.setup_cmds import init_workspace

__all__ = ["app", "console", "init_workspace"]
