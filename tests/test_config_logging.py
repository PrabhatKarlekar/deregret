"""Tests for redacted logging and OLLAMA_HOST normalization."""

from __future__ import annotations

from pathlib import Path

from jobagent.config import load_settings
from jobagent.logging_utils import redact_text


def test_redact_text_scrubs_secrets_emails_and_phones() -> None:
    raw = (
        "password=supersecret token: abc123 email=user@example.com "
        "phone=+91-9876543210 key=sk-abcdefghijklm123"
    )
    cleaned = redact_text(raw)
    assert "supersecret" not in cleaned
    assert "abc123" not in cleaned
    assert "user@example.com" not in cleaned
    assert "9876543210" not in cleaned
    assert "sk-abcdefghijklm123" not in cleaned


def test_load_settings_normalizes_bare_ollama_host(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434/")
    settings = load_settings(tmp_path / "state")
    assert settings.ollama_host == "http://127.0.0.1:11434"
