"""Tests for `jobagent init` safety guarantees (0700 dirs, no overwrite)."""

from __future__ import annotations

import json
import stat
from pathlib import Path

from jobagent.cli import init_workspace
from jobagent.config import load_settings, templates_dir, templates_root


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


def test_templates_root_contains_all_six_master_files_and_resume_template() -> None:
    master = templates_dir()
    expected = {
        "profile.yaml",
        "experience_bank.yaml",
        "preferences.yaml",
        "target_companies.yaml",
        "rules.yaml",
        "answer_bank.json",
    }
    present = {p.name for p in master.iterdir() if p.is_file()}
    assert expected.issubset(present)
    parsed_bank = json.loads((master / "answer_bank.json").read_text(encoding="utf-8"))
    assert isinstance(parsed_bank, (list, dict))
    assert (templates_root() / "resume_ats.tex").is_file()
    assert (templates_root() / "resume" / "default.typ").is_file()
