"""Redacted structured logging to prevent accidental secret or PII leakage."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key|cookie)\s*[:=]\s*\S+"),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<!\w)\+?\d[\d -]{8,14}\d(?!\w)"), "[REDACTED_PHONE]"),
)


def redact_text(message: str) -> str:
    """Scrub likely credentials, emails, and phone numbers from log text."""
    sanitized = message
    for pattern, replacement in _SECRET_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


class RedactingFormatter(logging.Formatter):
    """Logging formatter that redacts sensitive fields before writing."""

    def format(self, record: logging.LogRecord) -> str:
        rendered = super().format(record)
        return redact_text(rendered)


def configure_logger(name: str, log_file: Path | None = None) -> logging.Logger:
    """Create a redacted logger writing to stderr and optionally a private 0600 log file."""
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    logger.propagate = False
    formatter = RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        if log_file.exists():
            os.chmod(log_file, 0o600)

    return logger
