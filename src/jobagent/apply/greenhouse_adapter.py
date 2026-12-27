"""Human-gated Greenhouse Playwright CDP adapter (NEVER clicks final Submit)."""

from __future__ import annotations

import subprocess
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jobagent.apply.base import (
    AdapterStatus,
    BaseAdapter,
    fold_unicode,
    normalize_indian_phone,
    pick_fallback_option,
)
from jobagent.apply.field_router import FieldRouter, write_fill_audit
from jobagent.apply.state_machine import FormSession, FormState
from jobagent.match.normalize import is_trusted_greenhouse_host
from jobagent.models import JobPosting, MasterProfile

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
STANDARD_GREENHOUSE_SELECTORS: tuple[tuple[str, str, str], ...] = (
    ("first_name", "#first_name, input[name='first_name']", "First Name"),
    ("last_name", "#last_name, input[name='last_name']", "Last Name"),
    ("email", "#email, input[name='email'], input[type='email']", "Email"),
    ("phone", "#phone, input[name='phone'], input[type='tel']", "Phone"),
    ("linkedin", "input[aria-label*='LinkedIn' i], input[name*='linkedin' i]", "LinkedIn URL"),
    ("github", "input[aria-label*='GitHub' i], input[name*='github' i]", "GitHub URL"),
    ("portfolio", "input[aria-label*='Website' i], input[aria-label*='Portfolio' i]", "Portfolio"),
)


def verify_localhost_cdp(cdp_url: str) -> str:
    """Refuse connecting CDP to any non-loopback address."""
    parsed = urlparse(cdp_url)
    host = (parsed.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise RuntimeError(f"Refusing non-loopback CDP endpoint: {cdp_url!r}")
    return cdp_url.rstrip("/")


def map_greenhouse_values(profile: MasterProfile) -> dict[str, str]:
    """Derive deterministic non-sensitive Greenhouse field values from verified profile."""
    parts = profile.identity.full_name.strip().split()
    first = parts[0] if parts else ""
    last = parts[-1] if len(parts) > 1 else ""
    return {
        "first_name": first,
        "last_name": last,
        "email": profile.identity.email,
        "phone": profile.identity.phone,
        "linkedin": profile.identity.linkedin_url,
        "github": profile.identity.github_url,
        "portfolio": profile.identity.portfolio_url,
    }


def notify_human(message: str) -> None:
    """Send a local macOS notification without secrets or PII."""
    safe = message.replace('"', "'")
    script = (
        f'display notification "{safe}" with title "JobAgent Review" sound name "Ping"'
    )
    subprocess.run(["osascript", "-e", script], check=False, capture_output=True)


def write_review_checklist(
    out_dir: Path,
    *,
    job: JobPosting,
    filled_fields: list[str],
    flagged_fields: list[str],
    resume_uploaded: bool,
    screenshot_path: Path | None,
) -> Path:
    """Save a per-job review checklist right before the human Submit checkpoint."""
    out_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    lines = [
        f"# Application Review Checklist — {job.company} / {job.title}",
        "",
        f"- **Apply URL:** {job.canonical_apply_url}",
        f"- **Resume uploaded:** {'YES' if resume_uploaded else 'NO — upload manually'}",
        f"- **Screenshot:** `{screenshot_path}`" if screenshot_path else "- **Screenshot:** none",
        "",
        "## Pre-Filled Fields (Verify Before Submitting)",
        *[f"- [x] {f}" for f in (filled_fields or ["(none auto-filled)"])],
        "",
        "## Sensitive / Unknown Fields Left Blank (Must Answer Manually)",
        *[f"- [ ] {f}" for f in (flagged_fields or ["(none detected)"])],
        "",
        "## Mandatory Final Human Gate",
        "- [ ] Confirm job title, company, and hostname match this record.",
        "- [ ] Solve any CAPTCHA/OTP/MFA yourself.",
        "- [ ] Click **Submit** manually, then record evidence with `jobagent track`.",
    ]
    path = out_dir / "review_checklist.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


async def fill_greenhouse_cdp(
    *,
    job: JobPosting,
    profile: MasterProfile,
    pdf_path: Path,
    out_dir: Path,
    cdp_url: str = "http://127.0.0.1:9222",
    qa_passed: bool = True,
) -> dict[str, Any]:
    """Attach to isolated visible Chrome/Chromium via CDP, fill safe fields, hard-stop."""
    safe_cdp = verify_localhost_cdp(cdp_url)
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Run `uv sync --extra dev --extra browser` first."
        ) from exc

    adapter = BaseAdapter()
    router = FieldRouter()
    session = FormSession(job_key=job.job_key)
    values = map_greenhouse_values(profile)
    filled: list[str] = []
    resume_uploaded = False
    screenshot_path: Path | None = None
    audit_decisions = []

    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(safe_cdp)
        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = await context.new_page()
        await page.goto(str(job.canonical_apply_url), wait_until="load", timeout=45000)
        # Wait for Greenhouse's React SPA hydration before interacting with inputs/upload widget.
        with suppress(Exception):
            await page.wait_for_load_state("networkidle", timeout=15000)
        await adapter.wait_for_hydration(page, timeout_ms=5000)

        # OPEN -> INSPECT
        session.transition(FormState.INSPECT)
        expected_parsed = urlparse(str(job.canonical_apply_url))
        expected_host = (expected_parsed.hostname or "").lower()
        allowed_hosts = {expected_host} if expected_host else set()
        host_status, actual_host = adapter.verify_host(page.url, allowed_hosts)
        if host_status != AdapterStatus.OK and not is_trusted_greenhouse_host(actual_host):
            raise RuntimeError(
                f"Aborting form fill before typing PII: redirected to untrusted URL {page.url!r} "
                f"(expected https://{expected_host})."
            )
        if actual_host != expected_host:
            session.flagged_fields.append(f"Unexpected redirect host: {actual_host}")

        if await adapter.is_already_applied(page):
            return {
                "state": AdapterStatus.ALREADY_APPLIED.value,
                "filled": [],
                "flagged_count": 0,
                "resume_uploaded": False,
                "checklist": "",
            }
        if await adapter.has_visible_captcha(page):
            session.flagged_fields.append("Visible CAPTCHA detected — solve manually")

        labels = await page.eval_on_selector_all(
            "label",
            "els => els.map(e => (e.innerText || '').trim()).filter(Boolean)",
        )
        for label_text in labels:
            text_str = str(label_text)
            is_req = "*" in text_str
            decision = router.route(text_str, required=is_req)
            audit_decisions.append(decision)
            if is_req and decision.action == "NEEDS_USER":
                session.flagged_fields.append(text_str)

        # INSPECT -> MAP -> FILL
        session.transition(FormState.MAP)
        session.transition(FormState.FILL)

        # If Greenhouse auto-selected +91 country code, avoid double-prefixing "+91".
        page_text = await page.inner_text("body")
        values["phone"] = normalize_indian_phone(
            values.get("phone", ""),
            has_country_code_prefix=("+91" in page_text),
        )

        verified_results = []
        for key, selector, display_name in STANDARD_GREENHOUSE_SELECTORS:
            val = values.get(key, "")
            if not val:
                continue
            res = await adapter.fill_text_verified(
                page, selector, val, field_id=key, label=display_name
            )
            if res.note in {"selector_not_found", "skipped_honeypot"}:
                continue
            verified_results.append((display_name, selector, val, res))

        upload_res = await adapter.upload_resume_verified(
            page,
            "input[type='file']",
            pdf_path,
            qa_passed=qa_passed,
            field_id="resume",
        )
        if upload_res.verified:
            for _ in range(10):
                await page.wait_for_timeout(1000)
                text_now = await page.inner_text("body")
                if pdf_path.name in text_now or "reading 'uploadFile'" in text_now:
                    break

        # Select Country = India (+91) when a #country combobox is present and empty.
        country_inp = page.locator("#country").first
        if await country_inp.count() > 0 and not (await country_inp.input_value()).strip():
            with suppress(Exception):
                await country_inp.scroll_into_view_if_needed()
                await country_inp.click()
                await country_inp.fill(profile.identity.country)
                await page.wait_for_timeout(700)
                c_opts = page.locator("[role='option']:visible")
                country_fold = fold_unicode(profile.identity.country)
                for i in range(await c_opts.count()):
                    ct = (await c_opts.nth(i).inner_text()).strip()
                    if country_fold in fold_unicode(ct) and "+91" in ct:
                        await c_opts.nth(i).click()
                        filled.append("Country")
                        break

        # Fill only required fields + core contact/profile links; skip optional education/extras.
        city_parts = (profile.identity.city, profile.identity.state, profile.identity.country)
        city_loc = ", ".join(p for p in city_parts if p)
        loc_input = page.locator("#candidate-location, input[aria-label*='Location' i]").first
        if await loc_input.count() > 0:
            is_req = (
                await loc_input.get_attribute("aria-required") == "true"
                or await loc_input.get_attribute("required") is not None
                or "location (city)*" in page_text.lower()
                or "location (city) *" in page_text.lower()
            )
            if is_req and not (await loc_input.input_value()).strip():
                await loc_input.scroll_into_view_if_needed()
                await loc_input.click()
                await loc_input.fill(city_loc)
                await page.wait_for_timeout(1200)
                opts = page.locator("[role='option']:visible")
                cnt = await opts.count()
                city_fold = fold_unicode(profile.identity.city)
                selected_loc = False
                for i in range(cnt):
                    opt_text = (await opts.nth(i).inner_text()).strip()
                    if city_fold in fold_unicode(opt_text):
                        await opts.nth(i).click()
                        filled.append("Location (City)")
                        selected_loc = True
                        break
                if not selected_loc:
                    opt_texts = [(await opts.nth(i).inner_text()).strip() for i in range(cnt)]
                    fb = pick_fallback_option(opt_texts)
                    if fb:
                        for i, t in enumerate(opt_texts):
                            if t == fb:
                                await opts.nth(i).click()
                                filled.append(f"Location (City -> {fb})")
                                selected_loc = True
                                break
                if not selected_loc:
                    session.flagged_fields.append(f"Location (City)* — select {city_loc}")

        # FILL -> VERIFY_FIELDS (read-back enforced by BaseAdapter — never trust blind fill()!)
        session.transition(FormState.VERIFY_FIELDS)
        for display_name, selector, expected_val, res in verified_results:
            if res.verified:
                filled.append(display_name)
            else:
                retry = await adapter.fill_text_verified(
                    page, selector, expected_val, field_id=display_name, label=display_name
                )
                if retry.verified:
                    filled.append(display_name)
                else:
                    session.flagged_fields.append(f"{display_name} (did not persist after fill)")

        body_after = await page.inner_text("body")
        if (
            upload_res.verified
            and pdf_path.name in body_after
            and "reading 'uploadFile'" not in body_after
        ):
            resume_uploaded = True
        else:
            session.flagged_fields.append(
                f"Resume/CV upload ({pdf_path.name}) — verify/attach manually"
            )

        # VERIFY_FIELDS -> REVIEW (HARD STOP — NEVER CLICK SUBMIT)
        session.transition(FormState.REVIEW)

        shot_dir = out_dir / "screenshots"
        shot_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        screenshot_path = shot_dir / "final_review.png"
        await page.screenshot(path=str(screenshot_path), full_page=True)

    write_fill_audit(out_dir, audit_decisions)
    checklist = write_review_checklist(
        out_dir,
        job=job,
        filled_fields=filled,
        flagged_fields=session.flagged_fields,
        resume_uploaded=resume_uploaded,
        screenshot_path=screenshot_path,
    )
    notify_human(f"Form filled for {job.company}. Review and submit manually.")
    return {
        "state": session.state.value,
        "filled": filled,
        "flagged_count": len(session.flagged_fields),
        "resume_uploaded": resume_uploaded,
        "checklist": str(checklist),
    }
