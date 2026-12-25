"""Tests for blind_login origin allowlisting and human-gated form state machine."""

from __future__ import annotations

import asyncio

import pytest

from jobagent.apply.blind_login import DisallowedOriginError, blind_login, verify_allowed_host
from jobagent.apply.state_machine import (
    FormSession,
    FormState,
    InvalidTransitionError,
    is_forbidden_submit_label,
    requires_human_confirmation,
)
from jobagent.models import ApplicationStatus


class _FakePage:
    def __init__(self, url: str) -> None:
        self.url = url
        self.actions: list[tuple[str, str]] = []

    async def fill(self, selector: str, value: str) -> None:
        self.actions.append(("fill", selector))

    async def click(self, selector: str) -> None:
        self.actions.append(("click", selector))


def test_verify_allowed_host_blocks_lookalikes_and_http() -> None:
    allowed = {"acme.myworkdayjobs.com"}
    assert verify_allowed_host("https://acme.myworkdayjobs.com/login", allowed) == (
        "acme.myworkdayjobs.com"
    )
    for bad in (
        "http://acme.myworkdayjobs.com/login",
        "https://acme.myworkdayjobs.com.evil.example/login",
        "https://evil-acme.myworkdayjobs.com/login",
        "https://phishing.example/login",
    ):
        with pytest.raises(DisallowedOriginError):
            verify_allowed_host(bad, allowed)


def test_blind_login_never_returns_secret_and_blocks_bad_host() -> None:
    secret_called = False

    def getter(service: str, user: str) -> str:
        nonlocal secret_called
        secret_called = True
        return "super-secret-value"

    bad_page = _FakePage("https://evil.example/login")
    with pytest.raises(DisallowedOriginError):
        asyncio.run(
            blind_login(
                bad_page,
                service_name="svc",
                email="u@example.com",
                allowed_hosts={"acme.myworkdayjobs.com"},
                email_sel="#e",
                pass_sel="#p",
                submit_sel="#s",
                secret_getter=getter,
            )
        )
    assert not secret_called
    assert bad_page.actions == []

    good_page = _FakePage("https://acme.myworkdayjobs.com/login")
    result = asyncio.run(
        blind_login(
            good_page,
            service_name="svc",
            email="u@example.com",
            allowed_hosts={"acme.myworkdayjobs.com"},
            email_sel="#e",
            pass_sel="#p",
            submit_sel="#s",
            secret_getter=getter,
        )
    )
    assert result == {"login_attempted": True, "host": "acme.myworkdayjobs.com"}
    assert "super-secret-value" not in repr(result)
    assert good_page.actions == [("fill", "#e"), ("fill", "#p"), ("click", "#s")]


def test_state_machine_enforces_human_gate_and_pending_vs_applied() -> None:
    session = FormSession(job_key="https://boards.greenhouse.io/acme/jobs/1")
    with pytest.raises(InvalidTransitionError):
        session.transition(FormState.CONFIRM)

    for label in ("Submit Application", "Submit", "Send Application", "Apply Now"):
        assert is_forbidden_submit_label(label)
        with pytest.raises(InvalidTransitionError):
            session.assert_safe_click(label)

    assert not is_forbidden_submit_label("Next Step")
    assert requires_human_confirmation("Are you authorized to work in India?")
    assert requires_human_confirmation("Work authorisation required for UK role?")
    assert requires_human_confirmation("Are you legally authorised to work?")
    assert requires_human_confirmation("Have you worked for a government entity?")
    assert requires_human_confirmation("Expected CTC / Salary expectations")
    assert requires_human_confirmation("Date of birth")
    assert not requires_human_confirmation("GitHub URL")

    assert session.classify_field("Notice period (days)")
    session.transition(FormState.INSPECT)
    session.transition(FormState.MAP)
    session.transition(FormState.FILL)
    session.transition(FormState.VERIFY_FIELDS)
    session.transition(FormState.REVIEW)
    session.transition(FormState.USER_SUBMIT)
    session.transition(FormState.CONFIRM)
    assert session.finalize(confirmation_evidence="") == ApplicationStatus.SUBMITTED_PENDING
    assert (
        session.finalize(confirmation_evidence="Thank you for applying #1234")
        == ApplicationStatus.APPLIED
    )
