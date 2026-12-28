"""Offline regression tests for BaseAdapter, FieldRouter, and all 20 ATS failure modes."""

from __future__ import annotations

import asyncio
import functools
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from jobagent.apply.base import (
    AdapterStatus,
    BaseAdapter,
    check_live_jd_eligibility,
    detect_step_from_snapshot,
    fold_unicode,
    has_errors_found_banner,
    is_captcha_iframe_visible,
    is_honeypot_label,
    normalize_indian_phone,
    sanitize_numeric_salary,
    validate_upload_pdf,
)
from jobagent.apply.field_router import FieldRouter, RuleTier, write_fill_audit
from jobagent.db import connect_db, initialize_db
from jobagent.match.hard_gates import Preferences
from jobagent.match.normalize import normalize_job
from jobagent.pipeline import upsert_jobs

FIXTURES = Path(__file__).parent / "fixtures"
ATS_PAGES = FIXTURES / "ats_pages"


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return


@pytest.fixture(scope="module")
def ats_server_url() -> str:
    handler = functools.partial(_QuietHandler, directory=str(ATS_PAGES))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


# --- Pure-Python contract tests (always run in CI even without Playwright) ---


def test_field_router_precedence_and_audit_log(tmp_path: Path) -> None:
    router = FieldRouter(
        verified_answers={
            "sponsorship": "No",
            "variable_pay": "0",
            "current_ctc": "1200000",
            "work_authorized": "Yes",
            "government_official": "No",
            "government_family": "No (family)",
            "gender": "Decline to self-identify",
        }
    )

    # #14 PwC traps: specific negative / variable MUST beat generic positive / current CTC.
    d_spon = router.route(
        "Will you now or in the future need us to sponsor your work authorization?"
    )
    assert d_spon.rule_tier == RuleTier.LEGAL_SPECIFIC_NEGATIVE
    assert d_spon.intent == "sponsorship"
    assert d_spon.selected_value == "No"

    d_var = router.route("What is your current annual variable pay (INR)?")
    assert d_var.rule_tier == RuleTier.NUMERIC_COMP_SPLIT
    assert d_var.intent == "variable_pay"
    assert d_var.selected_value == "0"

    d_fix = router.route("What is your current annual fixed compensation (INR)?")
    assert d_fix.rule_tier == RuleTier.NUMERIC_COMP_SPLIT
    assert d_fix.intent == "current_ctc"
    assert d_fix.selected_value == "1200000"

    d_auth = router.route("Are you legally authorized to work in India?")
    assert d_auth.rule_tier == RuleTier.WORK_AUTH_POSITIVE
    assert d_auth.selected_value == "Yes"

    # Family government question beats broader government official question.
    d_fam = router.route("Do you have a family member who is a government official?")
    assert d_fam.intent == "government_family"
    assert d_fam.selected_value == "No (family)"

    # Tier 4 EEO without answer MUST pause (zero LLM).
    d_dob = router.route("Date of Birth*")
    assert d_dob.rule_tier == RuleTier.EEO_PERSONAL_VAULT
    assert d_dob.action == "NEEDS_USER"

    # Referral source avoids decoy boards.
    d_ref = router.route(
        "How did you hear about us?",
        options=["Bulldogjob.pl", "CareerBuilder", "Company Career Site"],
    )
    assert d_ref.selected_value == "Company Career Site"

    # Optional field skipped cleanly.
    d_opt = router.route("Portfolio notes", required=False)
    assert d_opt.action == "SKIP_OPTIONAL"

    # Unmatched required non-sensitive dropdown uses approved fallback.
    d_fb = router.route("University name", required=True, options=["MIT", "Other"])
    assert d_fb.selected_value == "Other"

    audit_path = write_fill_audit(tmp_path, [d_spon, d_var, d_fix, d_auth, d_dob])
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert len(audit) == 5
    assert audit[0]["intent"] == "sponsorship"
    assert audit[1]["selected_value"] == "0"


def test_checkpoint_resume_in_sqlite(tmp_path: Path) -> None:
    """Failure mode #10: OTP/SSO crash resumes from saved step checkpoint."""
    db_path = tmp_path / "tracker.db"
    initialize_db(db_path)
    conn = connect_db(db_path)
    adapter = BaseAdapter()
    try:
        job = normalize_job(
            {
                "source": "workday",
                "company": "Acme",
                "title": "Engineer",
                "location": "Pune, India",
                "canonical_apply_url": "https://acme.wd5.myworkdayjobs.com/jobs/1",
                "jd_text": "Python and Linux.",
            }
        )
        upsert_jobs(conn, [job])
        adapter.checkpoint(
            conn,
            job_id=1,
            step_name="application_questions",
            url="https://acme.wd5.myworkdayjobs.com/jobs/1/apply",
        )
        saved = adapter.resume_step(conn, job_id=1)
        assert saved is not None
        assert saved["step_name"] == "application_questions"
        assert "jobs/1/apply" in saved["url"]
    finally:
        conn.close()


def test_base_helpers_cover_invariants(tmp_path: Path) -> None:
    adapter = BaseAdapter()
    assert adapter.verify_host("https://acme.example/apply", {"acme.example"})[0] == (
        AdapterStatus.OK
    )
    assert adapter.verify_host("https://evil.example/apply", {"acme.example"})[0] == (
        AdapterStatus.UNTRUSTED_HOST
    )
    assert fold_unicode("Mahārāshtra") == "maharashtra"
    assert sanitize_numeric_salary("₹14,00,000") == "1400000"
    with pytest.raises(ValueError, match="range"):
        sanitize_numeric_salary("12-16 LPA")
    assert normalize_indian_phone("+91 98765-43210", has_country_code_prefix=True) == "9876543210"
    assert is_honeypot_label("Website (for robots only - leave blank)")
    assert not is_honeypot_label("Email*")
    assert has_errors_found_banner("Errors Found: fix postal code")
    assert is_captcha_iframe_visible(
        {"width": 300, "height": 200, "visibility": "visible", "display": "block", "opacity": 1}
    )
    assert not is_captcha_iframe_visible(
        {"width": 733, "height": 150, "visibility": "hidden", "display": "block", "opacity": 1}
    )
    assert (
        detect_step_from_snapshot(
            active_step_text="",
            h1_h2_texts=[],
            h3_texts=["My Information", "Review"],
        )
        == "review"
    )

    # #11 upload validation: rejects failed QA, >2 MB, and unsafe filenames when requested.
    good_pdf = tmp_path / "resume_tailored.pdf"
    good_pdf.write_bytes(b"%PDF-1.4\n" + (b"x" * 100))
    validate_upload_pdf(good_pdf, qa_passed=True, reject_unsafe_filename=True)
    with pytest.raises(ValueError, match="QA flag"):
        validate_upload_pdf(good_pdf, qa_passed=False)
    big_pdf = tmp_path / "huge.pdf"
    big_pdf.write_bytes(b"%PDF" + (b"0" * (2 * 1024 * 1024 + 10)))
    with pytest.raises(ValueError, match="cap"):
        validate_upload_pdf(big_pdf, qa_passed=True)
    spaced_pdf = tmp_path / "My Resume (1).pdf"
    spaced_pdf.write_bytes(b"%PDF-1.4 ok")
    with pytest.raises(ValueError, match="spaces"):
        validate_upload_pdf(spaced_pdf, qa_passed=True, reject_unsafe_filename=True)


# --- Real headless Chromium tests across all 19 HTML fixtures (127.0.0.1 only) ---


def _find_cached_chromium() -> str | None:
    cache = Path.home() / "Library" / "Caches" / "ms-playwright"
    if not cache.is_dir():
        return None
    for pattern in (
        "chromium_headless_shell-*/**/chrome-headless-shell",
        "chromium-*/**/Google Chrome for Testing",
        "chromium-*/**/chrome",
    ):
        matches = sorted(cache.glob(pattern), reverse=True)
        if matches:
            return str(matches[0])
    return None


def test_all_19_html_fixtures_in_local_chromium(ats_server_url: str, tmp_path: Path) -> None:
    pw_async = pytest.importorskip("playwright.async_api")
    cached_bin = _find_cached_chromium()
    adapter = BaseAdapter(allow_loopback_http=True)
    router = FieldRouter(
        verified_answers={
            "sponsorship": "No",
            "variable_pay": "0",
            "current_ctc": "1200000",
            "work_authorized": "Yes",
        }
    )
    prefs = Preferences.model_validate(
        yaml.safe_load((FIXTURES / "fake_preferences.yaml").read_text(encoding="utf-8"))
    )
    yoe_prefs = prefs.model_copy(
        update={"hard_gates": prefs.hard_gates.model_copy(update={"max_required_years_exp": 5})}
    )
    good_pdf = tmp_path / "resume_tailored.pdf"
    good_pdf.write_bytes(b"%PDF-1.4 synthetic test pdf")

    async def _run_all() -> None:
        async with pw_async.async_playwright() as pw:
            launch_kwargs = {"headless": True}
            if cached_bin:
                launch_kwargs["executable_path"] = cached_bin
            browser = await pw.chromium.launch(**launch_kwargs)
            page = await browser.new_page()
            try:
                # 1. Modal overlay dismissal
                await page.goto(f"{ats_server_url}/workday_modal_overlay.html")
                assert await adapter.dismiss_overlays(page) == 1
                assert (
                    await adapter.fill_text_verified(
                        page, "#first-name", "Asha", field_id="first_name"
                    )
                ).verified

                # 2. Virtualized / decoy listbox — exact match only
                await page.goto(f"{ats_server_url}/workday_prompt_listbox.html")
                dd = await adapter.select_dropdown_option(
                    page, "#source-btn", "Company Career Site", field_id="source", exact_only=True
                )
                assert dd.verified and dd.observed == "Company Career Site"
                assert (await page.inner_text("#picked")).strip() == "Company Career Site"

                # 3. Numeric salary stripping
                await page.goto(f"{ats_server_url}/numeric_salary_input.html")
                bad_sal = await adapter.fill_numeric_verified(
                    page, "#ctc", "12-16 LPA", field_id="ctc"
                )
                assert not bad_sal.verified
                good_sal = await adapter.fill_numeric_verified(
                    page, "#ctc", "1400000", field_id="ctc"
                )
                assert good_sal.verified and good_sal.observed == "1400000"

                # 4. Date spinbutton reset (25 -> 26)
                await page.goto(f"{ats_server_url}/workday_date_spinbutton.html")
                dt = await adapter.fill_date_spinbutton_verified(
                    page, "#mm", "#dd", "#yyyy", month="12", day="26", year="2026", field_id="date"
                )
                assert dt.verified and dt.observed == "12/26/2026"

                # 5. Double +91 phone prefix
                await page.goto(f"{ats_server_url}/gh_phone_country_code.html")
                body5 = await page.inner_text("body")
                norm_phone = normalize_indian_phone(
                    "+91 98765-43210", has_country_code_prefix=("+91" in body5)
                )
                ph = await adapter.fill_text_verified(page, "#phone", norm_phone, field_id="phone")
                assert ph.verified and ph.observed == "9876543210"

                # 6. Already applied detection
                await page.goto(f"{ats_server_url}/workday_already_applied.html")
                assert await adapter.is_already_applied(page)

                # 7. Delayed SPA hydration
                await page.goto(f"{ats_server_url}/spa_delayed_hydration.html")
                assert await adapter.wait_for_hydration(page, timeout_ms=3000)
                assert (await page.input_value("#hydrated-input")) == "ready"

                # 8. Legal SOE question never auto-guessed
                await page.goto(f"{ats_server_url}/legal_soe_question.html")
                lbl8 = (await page.inner_text("label")).strip()
                dec8 = router.route(lbl8, required=True)
                assert dec8.rule_tier == RuleTier.LEGAL_SPECIFIC_NEGATIVE
                assert dec8.action == "NEEDS_USER"

                # 9. Ashby autofill vs #_systemfield_resume
                await page.goto(f"{ats_server_url}/ashby_autofill_vs_resume.html")
                up9 = await adapter.upload_resume_verified(
                    page, "#_systemfield_resume", good_pdf, qa_passed=True
                )
                assert up9.verified
                autofill_count = await page.eval_on_selector(
                    "#autofill", "el => el.files ? el.files.length : 0"
                )
                assert autofill_count == 0

                # 11. Hidden file input dispatches change event (and handles unmount gracefully)
                await page.goto(f"{ats_server_url}/hidden_file_input.html")
                up11 = await adapter.upload_resume_verified(
                    page, "#hidden-resume", good_pdf, qa_passed=True
                )
                assert up11.verified
                assert (await page.inner_text("#change-flag")) == f"changed:{good_pdf.name}"

                # 12. Review h3 heading collision
                await page.goto(f"{ats_server_url}/workday_review_h3.html")
                assert (await adapter.detect_step(page)) == "review"

                # 13. Plain-text Errors Found stops immediately in 1 attempt
                await page.goto(f"{ats_server_url}/workday_errors_found.html")
                visited: set[str] = set()
                adv = await adapter.advance_step_guarded(
                    page,
                    "[data-automation-id='pageFooterNextButton']",
                    step_before="my_information",
                    visited_steps=visited,
                )
                assert adv == AdapterStatus.VALIDATION_ERROR
                assert visited == set()

                # 14. PwC precedence traps
                await page.goto(f"{ats_server_url}/pwc_precedence_traps.html")
                lbls14 = await page.eval_on_selector_all(
                    "label", "els => els.map(e => e.innerText.trim())"
                )
                decs14 = [router.route(x) for x in lbls14]
                assert [d.selected_value for d in decs14] == ["No", "0", "1200000", "Yes"]

                # 15. Hidden reCAPTCHA bframe must NOT trigger false pause
                await page.goto(f"{ats_server_url}/ashby_hidden_bframe.html")
                assert not await adapter.has_visible_captcha(page)

                # 16. click_filter overlay bypass via center-coordinate click
                await page.goto(f"{ats_server_url}/workday_click_filter.html")
                assert await adapter.click_with_overlay_fallback(page, "#real-btn")
                assert (await page.inner_text("#status")).strip() == "clicked"

                # 17. Unicode diacritics (Mahārāshtra -> Maharashtra)
                await page.goto(f"{ats_server_url}/cisco_diacritic_state.html")
                st17 = await adapter.select_dropdown_option(
                    page, "#state-btn", "Maharashtra", field_id="state", exact_only=True
                )
                assert st17.verified and st17.observed == "Mahārāshtra"

                # 18. Portal maintenance & exact First Name* selector
                await page.goto(f"{ats_server_url}/workday_quirks_and_maint.html")
                assert await adapter.is_portal_maintenance(page)
                assert (
                    await adapter.fill_text_verified(
                        page, "#first-name", "Asha", field_id="first_name", label="First Name*"
                    )
                ).verified
                assert (await page.input_value("#local-given")) == ""

                # 19. Honeypot left blank while email is filled
                await page.goto(f"{ats_server_url}/intel_honeypot_input.html")
                hp_lbl = await page.inner_text("label[for='hp']")
                hp_res = await adapter.fill_text_verified(
                    page, "#hp", "https://spam.invalid", field_id="hp", label=hp_lbl
                )
                assert hp_res.verified and hp_res.note == "skipped_honeypot"
                assert (await page.input_value("#hp")) == ""
                em_res = await adapter.fill_text_verified(
                    page, "#email", "asha@example.invalid", field_id="email", label="Email*"
                )
                assert em_res.verified

                # 20. Live-JD YoE re-gate blocks 7-9 / 10+ yrs posting
                await page.goto(f"{ats_server_url}/live_jd_yoe_mismatch.html")
                live_jd = await page.inner_text("#jd")
                stub_job = normalize_job(
                    {
                        "source": "workday",
                        "company": "Acme",
                        "title": "Software Engineer",
                        "location": "Pune, India",
                        "canonical_apply_url": "https://acme.wd5.myworkdayjobs.com/jobs/20",
                        "jd_text": "One-line cached summary.",
                    }
                )
                gate = check_live_jd_eligibility(stub_job, live_jd, yoe_prefs)
                assert not gate.passed
                assert any(g.startswith("yoe_above_cap:") for g in gate.failed_gates)
            finally:
                await browser.close()

    asyncio.run(_run_all())
