"""Shared Typer application instance and private-vault loader helpers."""

from __future__ import annotations

from pathlib import Path

import typer
import yaml
from rich.console import Console

from jobagent.match.hard_gates import Preferences
from jobagent.models import ExperienceBank, MasterProfile

app = typer.Typer(
    name="jobagent",
    help="Local-first, human-gated job application assistant for Apple Silicon macOS.",
    no_args_is_help=True,
)
console = Console()


def load_yaml_file(path: Path) -> dict:
    """Read a YAML file from the private vault or exit cleanly if missing."""
    if not path.is_file():
        console.print(f"[red]Missing required file:[/] {path} (run `jobagent init`).")
        raise typer.Exit(code=1)
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def load_vault(master_dir: Path) -> tuple[MasterProfile, ExperienceBank, Preferences]:
    """Validate and return (profile, experience_bank, preferences) from master/."""
    profile = MasterProfile.model_validate(load_yaml_file(master_dir / "profile.yaml"))
    bank = ExperienceBank.model_validate(load_yaml_file(master_dir / "experience_bank.yaml"))
    prefs = Preferences.model_validate(load_yaml_file(master_dir / "preferences.yaml"))
    return profile, bank, prefs
