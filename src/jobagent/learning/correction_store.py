"""Load and format active verified `user_corrections` into tailoring and scoring flows."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from jobagent.tracker import list_active_corrections


@dataclass(frozen=True, slots=True)
class CorrectionBundle:
    resume_style: tuple[str, ...] = ()
    skill_claim: tuple[str, ...] = ()
    screening_answer: tuple[str, ...] = ()
    filter_rule: tuple[str, ...] = ()

    def for_scopes(self, scopes: Sequence[str]) -> list[str]:
        items: list[str] = []
        for scope in scopes:
            vals = getattr(self, scope, ())
            items.extend(vals)
        return items


def load_correction_bundle(conn: sqlite3.Connection) -> CorrectionBundle:
    """Group active user-verified corrections from SQLite `user_corrections` by scope."""
    grouped: dict[str, list[str]] = {
        "resume_style": [],
        "skill_claim": [],
        "screening_answer": [],
        "filter_rule": [],
    }
    for row in list_active_corrections(conn):
        scope = str(row.get("scope", ""))
        rule = str(row.get("rule_text", "")).strip()
        if scope in grouped and rule:
            grouped[scope].append(rule)
    return CorrectionBundle(
        resume_style=tuple(grouped["resume_style"]),
        skill_claim=tuple(grouped["skill_claim"]),
        screening_answer=tuple(grouped["screening_answer"]),
        filter_rule=tuple(grouped["filter_rule"]),
    )


def format_corrections_for_prompt(
    bundle: CorrectionBundle,
    *,
    scopes: Sequence[str] = ("skill_claim", "filter_rule"),
) -> str:
    """Render compact verified correction rules block for LLM prompts ('' if empty)."""
    lines = bundle.for_scopes(scopes)
    if not lines:
        return ""
    bullets = "\n".join(f"- {rule}" for rule in lines)
    return f"<verified_user_corrections>\n{bullets}\n</verified_user_corrections>"
