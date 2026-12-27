"""Precedence-ordered 6-priority FieldRouter (specific/negative strictly before generic)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from enum import IntEnum
from pathlib import Path
from typing import Literal

from jobagent.apply.base import fold_unicode, pick_fallback_option

RouteAction = Literal["AUTO_FILL", "SKIP_OPTIONAL", "NEEDS_USER"]

_BLOCKED_REFERRAL_BOARDS = ("bulldogjob", "careerbuilder")


class RuleTier(IntEnum):
    """Strict precedence order — lower integer ALWAYS wins."""

    LEGAL_SPECIFIC_NEGATIVE = 1
    NUMERIC_COMP_SPLIT = 2
    WORK_AUTH_POSITIVE = 3
    EEO_PERSONAL_VAULT = 4
    EVALUATIVE_SCREENING = 5
    TRIVIAL_LOW_STAKES = 6


@dataclass(frozen=True, slots=True)
class RouteDecision:
    question_label: str
    rule_tier: RuleTier
    action: RouteAction
    intent: str
    selected_value: str | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class AuditEntry:
    question_label: str
    rule_tier: int
    intent: str
    action: str
    selected_value: str | None
    reason: str


# Priority 1: Material / Legal — specific negative rules MUST run before generic positive rules.
_TIER1_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sponsorship", re.compile(r"(need|require).{0,40}sponsor|visa\s+sponsor")),
    ("government_family", re.compile(r"family.{0,40}government|relative.{0,40}government")),
    ("government_official", re.compile(r"government\s+official|state[- ]owned\s+entit")),
    ("government_contracts", re.compile(r"(procurement|contract\s+awards?).{0,40}government")),
    ("non_compete", re.compile(r"non[- ]?compete|restrictive\s+covenant")),
    ("outside_business", re.compile(r"outside\s+business|board\s+role|secondary.{0,20}employ")),
    (
        "previous_employment",
        re.compile(r"previous(?:ly)?\s+employ|former\s+employee|directly\s+employ|employee\s+id"),
    ),
)

# Priority 2: Numeric compensation — variable/bonus MUST run strictly before current/total CTC.
_TIER2_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("variable_pay", re.compile(r"(variable\s+pay|variable\s+comp|annual\s+bonus|bonus\s+pay)")),
    ("expected_ctc", re.compile(r"expected.{0,30}(ctc|salary|compensation|pay)")),
    ("current_ctc", re.compile(r"(current|fixed|base).{0,30}(ctc|salary|compensation|pay)")),
    ("notice_period", re.compile(r"notice\s+period")),
)

# Priority 3: Positive work auth / permit (never reached if Priority 1 matched sponsor!).
_TIER3_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("work_permit", re.compile(r"(work|residency)\s+permit")),
    (
        "work_authorized",
        re.compile(
            r"(legally\s+entitled|legally\s+authori[sz]ed|authori[sz]ed\s+to\s+work|"
            r"eligible\s+to\s+work|right\s+to\s+work)"
        ),
    ),
)

# Priority 4: EEO / Personal vault (NO LLM EVER — exact vault/answer_bank only, else NEEDS_USER).
_TIER4_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("gender", re.compile(r"\b(gender|sex)\b")),
    ("pronouns", re.compile(r"\bpronouns?\b")),
    ("veteran", re.compile(r"\bveteran\b")),
    ("disability", re.compile(r"\bdisabilit(y|ies)\b")),
    ("marital_status", re.compile(r"marital\s+status")),
    ("citizenship_status", re.compile(r"citizenship\s+status")),
    ("primary_nationality", re.compile(r"primary\s+nationality")),
    ("city_of_birth", re.compile(r"city\s+of\s+birth")),
    ("date_of_birth", re.compile(r"(date\s+of\s+birth|\bdob\b)")),
)

# Priority 6: Trivial / low-stakes.
_TIER6_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("referral_source", re.compile(r"how\s+did\s+you\s+hear|referral\s+source")),
    ("comms_channel", re.compile(r"preferred.{0,20}(contact|communication)\s+(method|channel)")),
)


class FieldRouter:
    """Deterministic precedence router preventing generic-rule collisions on live forms."""

    def __init__(
        self,
        verified_answers: dict[str, str] | None = None,
        *,
        qa_retriever: Callable[[str], str | None] | None = None,
    ) -> None:
        self.verified_answers: dict[str, str] = {
            fold_unicode(k): v for k, v in (verified_answers or {}).items()
        }
        self._qa_retriever = qa_retriever

    def _lookup_exact(self, intent: str, normalized_label: str) -> str | None:
        if intent in self.verified_answers:
            return self.verified_answers[intent]
        return self.verified_answers.get(normalized_label)

    def route(
        self,
        question_label: str,
        *,
        required: bool = True,
        options: list[str] | None = None,
    ) -> RouteDecision:
        norm = fold_unicode(question_label)

        # Tier 1: Specific negative / legal declarations (always highest priority).
        for intent, pat in _TIER1_PATTERNS:
            if pat.search(norm):
                val = self._lookup_exact(intent, norm)
                if val is not None:
                    return RouteDecision(
                        question_label,
                        RuleTier.LEGAL_SPECIFIC_NEGATIVE,
                        "AUTO_FILL",
                        intent,
                        selected_value=val,
                        reason="Verified Tier-1 answer_bank match",
                    )
                return RouteDecision(
                    question_label,
                    RuleTier.LEGAL_SPECIFIC_NEGATIVE,
                    "NEEDS_USER",
                    intent,
                    reason="Material/legal declaration requires explicit verified answer",
                )

        # Tier 2: Numeric compensation split (variable/bonus strictly before current/total CTC).
        for intent, pat in _TIER2_PATTERNS:
            if pat.search(norm):
                val = self._lookup_exact(intent, norm)
                if val is not None:
                    return RouteDecision(
                        question_label,
                        RuleTier.NUMERIC_COMP_SPLIT,
                        "AUTO_FILL",
                        intent,
                        selected_value=val,
                        reason="Verified Tier-2 numeric compensation match",
                    )
                return RouteDecision(
                    question_label,
                    RuleTier.NUMERIC_COMP_SPLIT,
                    "NEEDS_USER",
                    intent,
                    reason="Compensation/notice field missing exact verified value",
                )

        # Tier 3: Positive work auth / permit.
        for intent, pat in _TIER3_PATTERNS:
            if pat.search(norm):
                val = self._lookup_exact(intent, norm)
                if val is not None:
                    return RouteDecision(
                        question_label,
                        RuleTier.WORK_AUTH_POSITIVE,
                        "AUTO_FILL",
                        intent,
                        selected_value=val,
                        reason="Verified Tier-3 work-authorization match",
                    )
                return RouteDecision(
                    question_label,
                    RuleTier.WORK_AUTH_POSITIVE,
                    "NEEDS_USER",
                    intent,
                    reason="Work-authorization statement requires verified vault confirmation",
                )

        # Tier 4: EEO / Personal vault (strict zero-LLM lookup).
        for intent, pat in _TIER4_PATTERNS:
            if pat.search(norm):
                val = self._lookup_exact(intent, norm)
                if val is not None:
                    return RouteDecision(
                        question_label,
                        RuleTier.EEO_PERSONAL_VAULT,
                        "AUTO_FILL",
                        intent,
                        selected_value=val,
                        reason="Verified Tier-4 EEO/personal vault match (no LLM)",
                    )
                return RouteDecision(
                    question_label,
                    RuleTier.EEO_PERSONAL_VAULT,
                    "NEEDS_USER",
                    intent,
                    reason="EEO/personal field never inferred by LLM",
                )

        # Optional non-sensitive fields: skip cleanly by default.
        if not required:
            return RouteDecision(
                question_label,
                RuleTier.TRIVIAL_LOW_STAKES,
                "SKIP_OPTIONAL",
                "optional_field",
                reason="Optional field skipped per mandatory-only policy",
            )

        # Tier 6 (explicit low-stakes intents) before falling through to Tier 5 evaluative.
        for intent, pat in _TIER6_PATTERNS:
            if pat.search(norm):
                if intent == "referral_source" and options:
                    for opt in options:
                        low = fold_unicode(opt)
                        if any(bad in low for bad in _BLOCKED_REFERRAL_BOARDS):
                            continue
                        if "career" in low or "company site" in low or "website" in low:
                            return RouteDecision(
                                question_label,
                                RuleTier.TRIVIAL_LOW_STAKES,
                                "AUTO_FILL",
                                intent,
                                selected_value=opt,
                                reason="Preferred company career-site referral option",
                            )
                val = self._lookup_exact(intent, norm)
                if val is not None:
                    return RouteDecision(
                        question_label,
                        RuleTier.TRIVIAL_LOW_STAKES,
                        "AUTO_FILL",
                        intent,
                        selected_value=val,
                        reason="Verified Tier-6 preference match",
                    )
                if intent == "comms_channel":
                    return RouteDecision(
                        question_label,
                        RuleTier.TRIVIAL_LOW_STAKES,
                        "AUTO_FILL",
                        intent,
                        selected_value="Email",
                        reason="Default communication preference",
                    )

        # Tier 5: Evaluative / screening exact bank match, then optional semantic qa_retriever.
        exact_eval = self.verified_answers.get(norm)
        if exact_eval is not None:
            return RouteDecision(
                question_label,
                RuleTier.EVALUATIVE_SCREENING,
                "AUTO_FILL",
                "screening_exact",
                selected_value=exact_eval,
                reason="Exact verified screening answer_bank match",
            )
        if self._qa_retriever is not None:
            semantic_hit = self._qa_retriever(question_label)
            if semantic_hit is not None:
                return RouteDecision(
                    question_label,
                    RuleTier.EVALUATIVE_SCREENING,
                    "AUTO_FILL",
                    "screening_semantic",
                    selected_value=semantic_hit,
                    reason="High-confidence semantic match from verified qa_bank",
                )

        # Tier 6 fallback ONLY when required, options exist, and non-sensitive.
        if options:
            fb = pick_fallback_option(options)
            if fb is not None:
                return RouteDecision(
                    question_label,
                    RuleTier.TRIVIAL_LOW_STAKES,
                    "AUTO_FILL",
                    "fallback_option",
                    selected_value=fb,
                    reason="Approved non-sensitive fallback option",
                )

        return RouteDecision(
            question_label,
            RuleTier.EVALUATIVE_SCREENING,
            "NEEDS_USER",
            "unmatched_screening",
            reason="No verified answer_bank entry matched (human review required)",
        )


def write_fill_audit(out_dir: Path, decisions: list[RouteDecision]) -> Path:
    """Write pre-submit audit trail (private vault only) mapping every question to tier & value."""
    out_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    entries = [
        asdict(
            AuditEntry(
                question_label=d.question_label,
                rule_tier=int(d.rule_tier),
                intent=d.intent,
                action=d.action,
                selected_value=d.selected_value,
                reason=d.reason,
            )
        )
        for d in decisions
    ]
    path = out_dir / "fill_audit.json"
    path.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
    return path
