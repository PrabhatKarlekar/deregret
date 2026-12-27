"""Runtime configuration, JOBAGENT_HOME paths, and filesystem permission guards."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_EMBED_MODEL = "nomic-embed-text"
DEFAULT_LLM_MODEL = "qwen3.5:4b"
PRIVATE_DIR_MODE = 0o700


def repo_root() -> Path:
    """Return the root of the source code repository."""
    return Path(__file__).resolve().parents[2]


def templates_root() -> Path:
    """Return the root directory containing bundled templates (master/ and resume templates).

    Prefers package-bundled resources (wheel / `uv tool install`), falling back to the
    repository root `templates/` directory during editable local development.
    """
    bundled = Path(str(resources.files("jobagent").joinpath("templates")))
    if (bundled / "master").is_dir():
        return bundled
    return repo_root() / "templates"


def templates_dir() -> Path:
    """Return the path to non-PII blank master templates."""
    return templates_root() / "master"


@dataclass(frozen=True, slots=True)
class AgentPaths:
    """Resolved paths inside the private runtime state directory ($JOBAGENT_HOME)."""

    home: Path

    @property
    def master(self) -> Path:
        return self.home / "master"

    @property
    def data(self) -> Path:
        return self.home / "data"

    @property
    def recipes(self) -> Path:
        return self.data / "recipes"

    @property
    def db_path(self) -> Path:
        return self.data / "tracker.db"

    @property
    def phase_lock(self) -> Path:
        return self.data / "phase.lock"

    @property
    def applications(self) -> Path:
        return self.home / "applications"

    @property
    def logs(self) -> Path:
        return self.home / "logs"

    @property
    def backups(self) -> Path:
        return self.home / "backups"

    @property
    def sandbox(self) -> Path:
        return self.home / "sandbox"

    @property
    def browser_profile(self) -> Path:
        return self.home / "browser-profile"

    def all_dirs(self) -> tuple[Path, ...]:
        return (
            self.home,
            self.master,
            self.data,
            self.recipes,
            self.applications,
            self.logs,
            self.backups,
            self.sandbox,
            self.browser_profile,
        )


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    paths: AgentPaths
    ollama_host: str
    embed_model: str
    llm_model: str


def load_settings(home_override: Path | None = None) -> Settings:
    """Build Settings from environment variables with safe localhost defaults."""
    raw_home = str(home_override) if home_override else os.environ.get("JOBAGENT_HOME")
    home = Path(raw_home).expanduser().resolve() if raw_home else (Path.home() / "JobAgent")
    ollama_raw = os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST).strip()
    if not ollama_raw.startswith(("http://", "https://")):
        ollama_raw = f"http://{ollama_raw}"
    return Settings(
        paths=AgentPaths(home=home),
        ollama_host=ollama_raw.rstrip("/"),
        embed_model=os.environ.get("JOBAGENT_EMBED_MODEL", DEFAULT_EMBED_MODEL).strip(),
        llm_model=os.environ.get("JOBAGENT_LLM_MODEL", DEFAULT_LLM_MODEL).strip(),
    )


def ensure_private_dirs(paths: AgentPaths) -> list[Path]:
    """Create private runtime directories with strict 0o700 permissions."""
    created: list[Path] = []
    for directory in paths.all_dirs():
        if not directory.exists():
            directory.mkdir(parents=True, mode=PRIVATE_DIR_MODE, exist_ok=True)
            created.append(directory)
        os.chmod(directory, PRIVATE_DIR_MODE)
    return created


def has_group_or_other_access(path: Path) -> bool:
    """Return True if a path grants any group or world permissions."""
    mode = stat.S_IMODE(path.stat().st_mode)
    return bool(mode & (stat.S_IRWXG | stat.S_IRWXO))
