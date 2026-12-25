"""Human-gated application form state machine and sensitive-field guardrails."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

from jobagent.models import ApplicationStatus


class FormState(StrEnum):
    OPEN = "OPEN"
    INSPECT = "INSPECT"
    MAP = "MAP"
    FILL = "FILL"
    VERIFY_FIELDS = "VERIFY_FIELDS"
    REVIEW = "REVIEW"
    USER_SUBMIT = "USER_SUBMIT"
    CONFIRM = "CONFIRM"


_ALLOWED_TRANSITIONS: dict[FormState, frozenset[FormState]] = {
    FormState.OPEN: frozenset({FormState.INSPECT}),
    FormState.INSPECT: frozenset({FormState.MAP}),
    FormState.MAP: frozenset({FormState.FILL}),
    FormState.FILL: frozenset({FormState.VERIFY_FIELDS, FormState.INSPECT}),
    FormState.VERIFY_FIELDS: frozenset({FormState.REVIEW, FormState.INSPECT}),
    FormState.REVIEW: frozenset({FormState.USER_SUBMIT}),
    FormState.USER_SUBMIT: frozenset({FormState.CONFIRM}),
    FormState.CONFIRM: frozenset(),
}

_FORBIDDEN_SUBMIT_RE = re.compile(
    r"\b(submit(\s+my)?(\s+application)?|send\s+application|apply\s+now|"
    r"confirm\s+submission|finish\s+and\s+apply|final\s+submit)\b",
    re.IGNORECASE,
)

_ALWAYS_ASK_RE = re.compile(
    r"\b(citizen(ship)?|work\s+authori[sz](ation|ed)?|authori[sz]ed\s+to\s+work|"
    r"legally\s+authori[sz]ed|eligible\s+to\s+work|visa|sponsor(ship)?|export\s+control|"
    r"security\s+clearance|itar|ear|salary|ctc|compensation|notice\s+period|start\s+date|"
    r"relocat(e|ion)|travel|shift|gender|pronoun|race|ethnic(ity)?|veteran|disabilit(y|ies)|"
    r"lgbtq|criminal|conviction|felony|government\s+entity|public\s+sector|"
    r"date\s+of\s+birth|dob|background\s+check|drug\s+screen|non[- ]compete|"
    r"conflict\s+of\s+interest|relative)\b",
    re.IGNORECASE,
)


class InvalidTransitionError(RuntimeError):
    """Raised when automation attempts an illegal state jump (e.g., skipping REVIEW)."""


def is_forbidden_submit_label(label: str) -> bool:
    """Return True if a button/control label looks like final application submission."""
    return bool(_FORBIDDEN_SUBMIT_RE.search(label.strip()))


def requires_human_confirmation(field_label: str) -> bool:
    """Return True if a form field must always pause for explicit user review."""
    return bool(_ALWAYS_ASK_RE.search(field_label.strip()))


@dataclass(slots=True)
class FormSession:
    """Tracks one visible browser application session with enforced human Submit gate."""

    job_key: str
    state: FormState = FormState.OPEN
    flagged_fields: list[str] = field(default_factory=list)
    final_status: ApplicationStatus | None = None

    def transition(self, next_state: FormState) -> None:
        if next_state not in _ALLOWED_TRANSITIONS[self.state]:
            raise InvalidTransitionError(
                f"Illegal transition {self.state.value} -> {next_state.value} for {self.job_key}"
            )
        self.state = next_state

    def assert_safe_click(self, button_label: str) -> None:
        """Block any automated click matching final submission wording."""
        if is_forbidden_submit_label(button_label):
            raise InvalidTransitionError(
                f"Automated click blocked on final-submit control: {button_label!r}"
            )

    def classify_field(self, field_label: str) -> bool:
        """Flag sensitive fields; return True when field must stay blank for human review."""
        if requires_human_confirmation(field_label):
            self.flagged_fields.append(field_label)
            return True
        return False

    def finalize(self, *, confirmation_evidence: str) -> ApplicationStatus:
        """Mark APPLIED only with visible confirmation evidence; else SUBMITTED_PENDING."""
        if self.state != FormState.CONFIRM:
            raise InvalidTransitionError(
                f"Cannot finalize before CONFIRM state (currently {self.state.value})."
            )
        evidence = confirmation_evidence.strip()
        self.final_status = (
            ApplicationStatus.APPLIED if evidence else ApplicationStatus.SUBMITTED_PENDING
        )
        return self.final_status
