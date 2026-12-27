"""Punctuation-safe boundary matching for technical skills (e.g., 'Rust.', 'C++', 'Node.js')."""

from __future__ import annotations

import re

_SPECIAL_SKILL_PATTERNS: dict[str, re.Pattern[str]] = {
    "C": re.compile(r"(?<![A-Za-z0-9_/])C(?![A-Za-z0-9_+#])"),
    "Go": re.compile(r"(?<![A-Za-z0-9_])(?:Go|Golang)(?![A-Za-z0-9_])"),
}


def tokenize_skill_match(skill: str, text: str) -> bool:
    """Return True if `skill` appears in `text` on safe token boundaries.

    Handles trailing/surrounding punctuation ("We write Rust.", "(PostgreSQL)",
    "C++,", "Node.js.") without false substring hits ("Trust" vs "Rust",
    "C++" vs "C", or "going" vs "Go").
    """
    cleaned = skill.strip()
    if not cleaned or not text:
        return False
    special = _SPECIAL_SKILL_PATTERNS.get(cleaned)
    if special is not None:
        return bool(special.search(text))
    escaped = re.escape(cleaned)
    pattern = rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])"
    return bool(re.search(pattern, text, flags=re.IGNORECASE))


def extract_word_tokens(text: str) -> set[str]:
    """Extract normalized word tokens, stripping trailing dots/punctuation safely."""
    raw = re.findall(r"[a-z0-9+#.]{2,}", text.lower())
    return {tok.strip(".") for tok in raw if len(tok.strip(".")) >= 2}
