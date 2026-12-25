"""Tests for the Phase A / Phase B mutual-exclusion lockfile."""

from __future__ import annotations

from pathlib import Path

import pytest

from jobagent.lock import PhaseLockError, acquire_phase_lock


def test_phase_lock_blocks_concurrent_acquisition_and_releases(tmp_path: Path) -> None:
    lock_file = tmp_path / "phase.lock"
    with (
        acquire_phase_lock(lock_file, "phase_a_prep"),
        pytest.raises(PhaseLockError, match="phase_a_prep"),
        acquire_phase_lock(lock_file, "phase_b_fill"),
    ):
        pass

    # Lock must be released cleanly once the context exits.
    with acquire_phase_lock(lock_file, "phase_b_fill"):
        assert lock_file.exists()


def test_phase_lock_releases_on_exception(tmp_path: Path) -> None:
    lock_file = tmp_path / "phase.lock"
    with pytest.raises(ValueError, match="boom"), acquire_phase_lock(lock_file, "phase_a_prep"):
        raise ValueError("boom")

    with acquire_phase_lock(lock_file, "phase_a_prep"):
        pass
