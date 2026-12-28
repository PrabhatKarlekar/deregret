"""Shared BaseAdapter contract and 11 live-proven safety invariants for ATS adapters."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from contextlib import suppress
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jobagent.discover.obscura_fetcher import is_maintenance_page
from jobagent.match.hard_gates import Preferences, evaluate_hard_gates
from jobagent.models import GateResults, JobPosting

MAX_RESUME_BYTES = 2 * 1024 * 1024  # 2 MiB hard upload ceiling
_HONEYPOT_RE = re.compile(
    r"(robots?\s+only|do\s+not\s+fill|leave\s+(?:this\s+)?(?:field\s+)?blank|honeypot)",
    re.IGNORECASE,
)
_ALREADY_APPLIED_RE = re.compile(
    r"(you\s+(?:have\s+)?already\s+applied|you\s+applied\s+for\s+this\s+job|"
    r"application\s+(?:has\s+)?already\s+(?:been\s+)?submitted)",
    re.IGNORECASE,
)
_ERRORS_FOUND_RE = re.compile(r"\berrors?\s+found\b", re.IGNORECASE)
_BAD_SALARY_RANGE_RE = re.compile(
    r"\d\s*(?:-|\u2013|to)\s*\d|\blpa\b|\bcrore\b|\blakh\b", re.IGNORECASE
)
_STEP_PATTERNS: tuple[tuple[str, str], ...] = (
    ("review", r"\breview\b"),
    ("self_identify", r"(self[- ]?identify|voluntary\s+self)"),
    ("voluntary_disclosures", r"voluntary\s+disclosures?"),
    ("application_questions", r"application\s+questions?"),
    ("my_experience", r"my\s+experience"),
    ("my_information", r"my\s+information"),
)
_NON_SENSITIVE_FALLBACK_OPTIONS: tuple[str, ...] = (
    "Other",
    "Others",
    "Not Applicable",
    "Not Available",
    "N/A",
)


class AdapterStatus(StrEnum):
    OK = "OK"
    NEEDS_USER = "NEEDS_USER"
    PORTAL_MAINTENANCE = "PORTAL_MAINTENANCE"
    VISIBLE_CAPTCHA = "VISIBLE_CAPTCHA"
    ALREADY_APPLIED = "ALREADY_APPLIED"
    UNHANDLED_QUESTIONS = "UNHANDLED_QUESTIONS"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    STEP_DID_NOT_ADVANCE = "STEP_DID_NOT_ADVANCE"
    UNTRUSTED_HOST = "UNTRUSTED_HOST"


@dataclass(frozen=True, slots=True)
class FieldFillResult:
    field_id: str
    expected: str
    observed: str
    verified: bool
    note: str = ""


def fold_unicode(text: str) -> str:
    """NFKD accent-fold and normalize whitespace (e.g., 'Mahārāshtra' -> 'maharashtra')."""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_ish = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", ascii_ish).strip().lower()


def is_honeypot_label(label: str, aria: str = "", placeholder: str = "") -> bool:
    """Return True if an input appears to be a bot-trap honeypot field."""
    combined = f"{label} {aria} {placeholder}"
    return bool(_HONEYPOT_RE.search(combined))


def sanitize_numeric_salary(raw: str) -> str:
    """Validate and normalize integer salary strings; reject ranges like '12-16 LPA'."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Empty salary value.")
    if _BAD_SALARY_RANGE_RE.search(cleaned):
        raise ValueError(f"Non-numeric or range salary rejected: {raw!r}")
    digits = re.sub(r"[₹$,\s]", "", cleaned)
    if digits.endswith(".00"):
        digits = digits[:-3]
    if not digits.isdigit():
        raise ValueError(f"Salary must be digits only (got {raw!r}).")
    return digits


def normalize_indian_phone(phone: str, *, has_country_code_prefix: bool) -> str:
    """Strip +91 country code when the form already supplies a +91 prefix selector."""
    cleaned = phone.strip()
    if has_country_code_prefix and cleaned.startswith("+91"):
        national = re.sub(r"[\s\-()]+", "", cleaned[3:])
        return national
    return cleaned


def pick_fallback_option(options: list[str]) -> str | None:
    """Return first approved non-sensitive fallback option ('Other', 'N/A', etc.)."""
    for target in _NON_SENSITIVE_FALLBACK_OPTIONS:
        t_fold = fold_unicode(target)
        for opt in options:
            if fold_unicode(opt) == t_fold:
                return opt
    for target in _NON_SENSITIVE_FALLBACK_OPTIONS:
        t_fold = fold_unicode(target)
        for opt in options:
            if t_fold in fold_unicode(opt):
                return opt
    return None


def validate_upload_pdf(
    pdf_path: Path,
    *,
    qa_passed: bool = True,
    max_bytes: int = MAX_RESUME_BYTES,
    reject_unsafe_filename: bool = False,
) -> None:
    """Guard resume uploads against missing files, failed QA flags, >2 MB PDFs, or bad names."""
    if not qa_passed:
        raise ValueError(f"Refusing upload: PDF QA flag is False for {pdf_path.name!r}.")
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Resume PDF not found: {pdf_path}")
    size = pdf_path.stat().st_size
    if size == 0:
        raise ValueError(f"Resume PDF is empty: {pdf_path.name!r}")
    if size > max_bytes:
        raise ValueError(f"Resume PDF exceeds upload cap ({size} > {max_bytes} bytes).")
    if reject_unsafe_filename and re.search(r"[\s()]", pdf_path.name):
        raise ValueError(f"Unsafe spaces/parentheses in filename: {pdf_path.name!r}")


def _match_step_label(text: str) -> str | None:
    lower = fold_unicode(text)
    if not lower:
        return None
    for step_name, pattern in _STEP_PATTERNS:
        if re.search(pattern, lower):
            return step_name
    return None


def detect_step_from_snapshot(
    *,
    active_step_text: str = "",
    h1_h2_texts: list[str] | tuple[str, ...] = (),
    h3_texts: list[str] | tuple[str, ...] = (),
    body_text: str = "",
) -> str:
    """Determine active multi-step page using strict priority (Review outranks prior h3 titles)."""
    hit = _match_step_label(active_step_text)
    if hit:
        return hit
    for heading in h1_h2_texts:
        hit = _match_step_label(heading)
        if hit:
            return hit
    # Review page renders prior h3 titles ("My Information", etc.), so check Review first.
    if any(_match_step_label(h) == "review" for h in h3_texts):
        return "review"
    for heading in h3_texts:
        hit = _match_step_label(heading)
        if hit:
            return hit
    if re.search(
        r"\bsubmit\b.*\breview\b|\breview\s+your\s+application\b", fold_unicode(body_text)
    ):
        return "review"
    return "unknown"


def has_errors_found_banner(body_text: str) -> bool:
    """Detect Workday-style plain-text 'Errors Found' banners lacking role=alert."""
    return bool(_ERRORS_FOUND_RE.search(body_text))


def is_already_applied_text(body_text: str) -> bool:
    """Detect portals stating the candidate has already applied for this requisition."""
    return bool(_ALREADY_APPLIED_RE.search(body_text))


def is_captcha_iframe_visible(rect_style: dict[str, Any]) -> bool:
    """Return True only when a CAPTCHA iframe is genuinely visible (ignores hidden bframes)."""
    width = float(rect_style.get("width", 0) or 0)
    height = float(rect_style.get("height", 0) or 0)
    visibility = str(rect_style.get("visibility", "")).lower().strip()
    display = str(rect_style.get("display", "")).lower().strip()
    try:
        opacity = float(rect_style.get("opacity", 1) if rect_style.get("opacity") != "" else 1)
    except (TypeError, ValueError):
        opacity = 1.0
    if visibility == "hidden" or display == "none" or opacity <= 0.1:
        return False
    return width > 120 and height > 120


def check_live_jd_eligibility(
    job: JobPosting,
    live_jd_text: str,
    prefs: Preferences,
) -> GateResults:
    """Re-run Pass-0 hard gates against hydrated live JD text before Phase-B fills."""
    updated = job.model_copy(update={"jd_text": live_jd_text})
    return evaluate_hard_gates(updated, prefs)


def save_checkpoint(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    step_name: str,
    url: str,
) -> None:
    """Upsert per-step resume checkpoint so OTP/SSO redirects recover cleanly."""
    with conn:
        conn.execute(
            """
            INSERT INTO form_checkpoints (job_id, step_name, url, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(job_id) DO UPDATE SET
                step_name = excluded.step_name,
                url = excluded.url,
                updated_at = CURRENT_TIMESTAMP
            """,
            (job_id, step_name, url),
        )


def load_checkpoint(conn: sqlite3.Connection, *, job_id: int) -> dict[str, str] | None:
    """Return last saved checkpoint {step_name, url, updated_at} for a job, if any."""
    row = conn.execute(
        "SELECT step_name, url, updated_at FROM form_checkpoints WHERE job_id = ?",
        (job_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "step_name": str(row["step_name"]),
        "url": str(row["url"]),
        "updated_at": str(row["updated_at"]),
    }


def verify_host_allowlist(
    current_url: str,
    allowed_hosts: set[str],
    *,
    allow_loopback_http: bool = False,
) -> tuple[AdapterStatus, str]:
    """Check current URL scheme + exact hostname against allowlist before typing PII."""
    parsed = urlparse(current_url)
    host = (parsed.hostname or "").lower()
    scheme = parsed.scheme.lower()
    allowed = {h.lower() for h in allowed_hosts if h}
    if scheme == "https" and host in allowed:
        return AdapterStatus.OK, host
    if allow_loopback_http and scheme == "http" and host in {"127.0.0.1", "localhost"}:
        return AdapterStatus.OK, host
    return AdapterStatus.UNTRUSTED_HOST, host


class BaseAdapter:
    """Reusable Playwright async helpers enforcing all 11 live-run safety invariants."""

    def __init__(self, *, allow_loopback_http: bool = False) -> None:
        self.allow_loopback_http = allow_loopback_http

    def verify_host(self, current_url: str, allowed_hosts: set[str]) -> tuple[AdapterStatus, str]:
        return verify_host_allowlist(
            current_url,
            allowed_hosts,
            allow_loopback_http=self.allow_loopback_http,
        )

    async def wait_for_hydration(self, page: Any, *, timeout_ms: int = 10_000) -> bool:
        """Wait until common SPA loading spinners / aria-busy indicators clear."""
        script = """
        () => {
            const busy = document.querySelector('[aria-busy="true"]');
            const spinner = document.querySelector(
                '[data-automation-id="loadingSpinner"], .loading-spinner'
            );
            const isVis = (el) => {
                if (!el) return false;
                const s = getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return s.display !== 'none' && s.visibility !== 'hidden'
                    && r.width > 0 && r.height > 0;
            };
            return !isVis(busy) && !isVis(spinner);
        }
        """
        with suppress(Exception):
            await page.wait_for_function(script, timeout=timeout_ms)
            return True
        return False

    async def dismiss_overlays(self, page: Any) -> int:
        """Dismiss common cookie/info modals blocking form controls (never clicks Submit)."""
        dismissed = 0
        for sel in (
            "[data-automation-id='legalNoticeAcceptButton']",
            "button:has-text('Accept Cookies')",
            "button:has-text('Dismiss')",
            "button[aria-label='Close']",
        ):
            loc = page.locator(sel).first
            with suppress(Exception):
                if await loc.count() > 0 and await loc.is_visible():
                    await loc.click(timeout=2000)
                    dismissed += 1
        return dismissed

    async def detect_step(self, page: Any) -> str:
        snap = await page.evaluate(
            """() => ({
                active: (document.querySelector(
                    '[data-automation-id="progressBarActiveStep"]'
                )?.innerText || '').trim(),
                h12: [...document.querySelectorAll('h1, h2')]
                    .map(e => (e.innerText || '').trim()).filter(Boolean),
                h3: [...document.querySelectorAll('h3')]
                    .map(e => (e.innerText || '').trim()).filter(Boolean),
                body: (document.body?.innerText || '').slice(0, 6000)
            })"""
        )
        return detect_step_from_snapshot(
            active_step_text=snap["active"],
            h1_h2_texts=snap["h12"],
            h3_texts=snap["h3"],
            body_text=snap["body"],
        )

    async def has_visible_captcha(self, page: Any) -> bool:
        """Inspect CAPTCHA iframes using computed styles so hidden bframes do not pause."""
        frames = await page.evaluate(
            """() => [...document.querySelectorAll('iframe')]
                .filter(f => /recaptcha|hcaptcha|turnstile|captcha/i.test(
                    (f.src || '') + ' ' + (f.title || '')
                ))
                .map(f => {
                    const r = f.getBoundingClientRect();
                    const s = getComputedStyle(f);
                    return {
                        width: r.width,
                        height: r.height,
                        visibility: s.visibility,
                        display: s.display,
                        opacity: s.opacity,
                    };
                })"""
        )
        return any(is_captcha_iframe_visible(f) for f in frames)

    async def is_portal_maintenance(self, page: Any) -> bool:
        body = (await page.inner_text("body"))[:4000]
        return is_maintenance_page(body)

    async def is_already_applied(self, page: Any) -> bool:
        body = (await page.inner_text("body"))[:6000]
        return is_already_applied_text(body)

    async def fill_text_verified(
        self,
        page: Any,
        selector: str,
        value: str,
        *,
        field_id: str,
        label: str = "",
    ) -> FieldFillResult:
        """Skip honeypots, fill text input, and verify read-back value."""
        loc = page.locator(selector).first
        if await loc.count() == 0:
            return FieldFillResult(field_id, value, "", False, note="selector_not_found")
        aria = (await loc.get_attribute("aria-label")) or ""
        placeholder = (await loc.get_attribute("placeholder")) or ""
        if is_honeypot_label(label, aria, placeholder):
            return FieldFillResult(field_id, "", "", True, note="skipped_honeypot")
        await loc.fill(value)
        observed = (await loc.input_value()).strip()
        return FieldFillResult(
            field_id=field_id,
            expected=value.strip(),
            observed=observed,
            verified=observed == value.strip(),
        )

    async def fill_numeric_verified(
        self,
        page: Any,
        selector: str,
        raw_value: str,
        *,
        field_id: str,
    ) -> FieldFillResult:
        """Validate digits-only salary value before filling and verify read-back."""
        try:
            normalized = sanitize_numeric_salary(raw_value)
        except ValueError as exc:
            return FieldFillResult(field_id, raw_value, "", False, note=str(exc))
        return await self.fill_text_verified(page, selector, normalized, field_id=field_id)

    async def fill_date_spinbutton_verified(
        self,
        page: Any,
        month_sel: str,
        day_sel: str,
        year_sel: str,
        *,
        month: str,
        day: str,
        year: str,
        field_id: str,
    ) -> FieldFillResult:
        """Focus, clear/reset, type, Tab, and verify custom MM/DD/YYYY spinbutton fields."""
        expected = f"{month.zfill(2)}/{day.zfill(2)}/{year}"
        observed_parts: list[str] = []
        for sel, val in ((month_sel, month.zfill(2)), (day_sel, day.zfill(2)), (year_sel, year)):
            loc = page.locator(sel).first
            await loc.focus()
            await page.keyboard.press("Meta+A")
            await page.keyboard.press("Backspace")
            await page.keyboard.type(val)
            await page.keyboard.press("Tab")
            cur = (await loc.input_value()).strip()
            observed_parts.append(cur)
        observed = "/".join(observed_parts)
        return FieldFillResult(
            field_id=field_id,
            expected=expected,
            observed=observed,
            verified=observed == expected,
        )

    async def select_dropdown_option(
        self,
        page: Any,
        trigger_sel: str,
        target_text: str,
        *,
        field_id: str,
        options_sel: str = "[role='option']:visible",
        exact_only: bool = True,
    ) -> FieldFillResult:
        """Open listbox and select matching option using NFKD accent-folding (no decoys)."""
        trigger = page.locator(trigger_sel).first
        if await trigger.count() == 0:
            return FieldFillResult(field_id, target_text, "", False, note="trigger_not_found")
        await trigger.click()
        opts = page.locator(options_sel)
        count = await opts.count()
        target_fold = fold_unicode(target_text)
        chosen = ""
        for idx in range(count):
            text = (await opts.nth(idx).inner_text()).strip()
            if fold_unicode(text) == target_fold:
                await opts.nth(idx).click()
                chosen = text
                break
        if not chosen and not exact_only:
            for idx in range(count):
                text = (await opts.nth(idx).inner_text()).strip()
                if target_fold in fold_unicode(text):
                    await opts.nth(idx).click()
                    chosen = text
                    break
        verified = bool(chosen) and (
            fold_unicode(chosen) == target_fold
            if exact_only
            else target_fold in fold_unicode(chosen)
        )
        return FieldFillResult(
            field_id=field_id,
            expected=target_text,
            observed=chosen,
            verified=verified,
            note="" if verified else "option_not_matched",
        )

    async def click_with_overlay_fallback(self, page: Any, selector: str) -> bool:
        """Click normally, falling back to bounding-box center click for click_filter overlays."""
        loc = page.locator(selector).first
        if await loc.count() == 0:
            return False
        try:
            await loc.click(timeout=2000)
            return True
        except Exception:
            box = await loc.bounding_box()
            if not box:
                return False
            await page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            return True

    async def upload_resume_verified(
        self,
        page: Any,
        selector: str,
        pdf_path: Path,
        *,
        qa_passed: bool = True,
        reject_unsafe_filename: bool = False,
        field_id: str = "resume",
    ) -> FieldFillResult:
        """Validate PDF, attach via set_input_files, and fire input/change events."""
        try:
            validate_upload_pdf(
                pdf_path,
                qa_passed=qa_passed,
                reject_unsafe_filename=reject_unsafe_filename,
            )
        except (ValueError, FileNotFoundError) as exc:
            return FieldFillResult(field_id, pdf_path.name, "", False, note=str(exc))

        inp = page.locator(selector).first
        if await inp.count() == 0:
            return FieldFillResult(field_id, pdf_path.name, "", False, note="file_input_not_found")
        await inp.set_input_files(str(pdf_path))
        # Modern React ATS widgets (e.g., Greenhouse) may unmount input[type='file'] immediately
        # after set_input_files() triggers upload; dispatch events & read back safely.
        observed = ""
        with suppress(Exception):
            if await inp.count() > 0:
                await inp.dispatch_event("input", timeout=2000)
                await inp.dispatch_event("change", timeout=2000)
                observed = str(
                    await inp.evaluate(
                        "el => (el.files && el.files[0]) ? el.files[0].name : ''",
                        timeout=2000,
                    )
                )
        if not observed:
            with suppress(Exception):
                body_now = await page.inner_text("body")
                if pdf_path.name in body_now:
                    observed = pdf_path.name
        return FieldFillResult(
            field_id=field_id,
            expected=pdf_path.name,
            observed=observed,
            verified=observed == pdf_path.name,
        )

    async def advance_step_guarded(
        self,
        page: Any,
        next_selector: str,
        *,
        step_before: str,
        visited_steps: set[str],
        wait_ms: int = 150,
    ) -> AdapterStatus:
        """Click Next once after checking Errors Found; refuse loops if step does not advance."""
        body_before = (await page.inner_text("body"))[:6000]
        if has_errors_found_banner(body_before):
            return AdapterStatus.VALIDATION_ERROR
        clicked = await self.click_with_overlay_fallback(page, next_selector)
        if not clicked:
            return AdapterStatus.STEP_DID_NOT_ADVANCE
        if wait_ms > 0:
            await page.wait_for_timeout(wait_ms)
        body_after = (await page.inner_text("body"))[:6000]
        if has_errors_found_banner(body_after):
            return AdapterStatus.VALIDATION_ERROR
        step_after = await self.detect_step(page)
        if step_after == step_before:
            return AdapterStatus.STEP_DID_NOT_ADVANCE
        visited_steps.add(step_before)
        return AdapterStatus.OK

    def checkpoint(
        self,
        conn: sqlite3.Connection,
        *,
        job_id: int,
        step_name: str,
        url: str,
    ) -> None:
        save_checkpoint(conn, job_id=job_id, step_name=step_name, url=url)

    def resume_step(self, conn: sqlite3.Connection, *, job_id: int) -> dict[str, str] | None:
        return load_checkpoint(conn, job_id=job_id)

    def record_audit(self, out_dir: Path, entries: list[dict[str, Any]]) -> Path:
        out_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        path = out_dir / "fill_audit.json"
        path.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    @staticmethod
    def serialize_results(results: list[FieldFillResult]) -> list[dict[str, Any]]:
        return [asdict(r) for r in results]
