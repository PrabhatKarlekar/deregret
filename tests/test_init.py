"""Tests for `jobagent init` safety guarantees (0700 dirs, no overwrite)."""

from __future__ import annotations

import stat
from pathlib import Path

from jobagent.cli import init_workspace
from jobagent.config import load_settings


def test_init_creates_private_dirs_and_never_overwrites_master(tmp_path: Path) -> None:
    home = tmp_path / "JobAgent"
    created, copied, skipped, journal_mode = init_workspace(home)
    assert created
    assert "profile.yaml" in copied
    assert skipped == []
    assert journal_mode.lower() == "wal"

    settings = load_settings(home)
    for directory in settings.paths.all_dirs():
        assert directory.is_dir()
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700

    profile_path = settings.paths.master / "profile.yaml"
    sentinel = "# customized by user\n"
    profile_path.write_text(sentinel, encoding="utf-8")

    _, copied_again, skipped_again, _ = init_workspace(home)
    assert copied_again == []
    assert "profile.yaml" in skipped_again
    assert profile_path.read_text(encoding="utf-8") == sentinel
