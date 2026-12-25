"""Atomic mutex preventing Phase A (batch LLM) and Phase B (Chrome fill) overlap on 16 GB RAM."""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path


class PhaseLockError(RuntimeError):
    """Raised when another JobAgent phase already holds the exclusive lock."""


@contextmanager
def acquire_phase_lock(lock_path: Path, phase: str) -> Iterator[None]:
    """Acquire an exclusive non-blocking flock so heavy RAM phases never collide."""
    lock_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            existing = os.pread(fd, 512, 0).decode("utf-8", errors="replace").strip()
            detail = f" ({existing})" if existing else ""
            raise PhaseLockError(
                f"Cannot start {phase}: another phase holds {lock_path}{detail}."
            ) from exc

        payload = json.dumps(
            {
                "phase": phase,
                "pid": os.getpid(),
                "acquired_at": datetime.now(UTC).isoformat(),
            }
        )
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, payload.encode("utf-8"))
        yield
    finally:
        try:
            os.ftruncate(fd, 0)
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
