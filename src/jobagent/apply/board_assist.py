"""Ban-safe assisted workflow for LinkedIn, Naukri, Indeed, and Wellfound (Keychain + clip import).

COMPLIANCE BOUNDARY:
- Credentials stay strictly inside OS Keychain via `keyring` (never plaintext/YAML/Git/LLM).
- `blind_login` runs ONLY on explicit user command in visible isolated Chromium.
- Zero scraping, zero headless login bots, zero bulk Easy Apply / chatbot click loops.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote_plus

import keyring

from jobagent.apply.base import AdapterStatus, BaseAdapter
from jobagent.apply.blind_login import blind_login
from jobagent.apply.greenhouse_adapter import verify_localhost_cdp
from jobagent.match.normalize import detect_ats, normalize_job
from jobagent.models import AtsType, JobSource
from jobagent.pipeline import UpsertStats, upsert_jobs

BoardName = Literal["linkedin", "naukri", "indeed", "wellfound"]
CredentialStatus = Literal["SET", "MISSING"]
DirectRoute = Literal["DIRECT_ATS", "ASSISTED_BOARD_APPLY"]

_DIRECT_ATS_TYPES = frozenset(
    {
        AtsType.GREENHOUSE,
        AtsType.LEVER,
        AtsType.ASHBY,
        AtsType.SMARTRECRUITERS,
        AtsType.WORKDAY,
    }
)
_APPLIED_STATUSES = ("APPLIED", "OA", "SCREEN", "SUBMITTED_PENDING", "INTERVIEW", "OFFER")


@dataclass(frozen=True, slots=True)
class BoardSpec:
    name: BoardName
    service_name: str
    allowed_hosts: frozenset[str]
    login_url: str
    email_sel: str
    pass_sel: str
    submit_sel: str


BOARD_SPECS: dict[str, BoardSpec] = {
    "linkedin": BoardSpec(
        name="linkedin",
        service_name="jobagent_board_linkedin",
        allowed_hosts=frozenset({"www.linkedin.com", "linkedin.com"}),
        login_url="https://www.linkedin.com/login",
        email_sel="#username",
        pass_sel="#password",  # noqa: S106 — CSS selector, not a secret
        submit_sel="button[type='submit']",
    ),
    "naukri": BoardSpec(
        name="naukri",
        service_name="jobagent_board_naukri",
        allowed_hosts=frozenset({"www.naukri.com", "login.naukri.com"}),
        login_url="https://www.naukri.com/nlogin/login",
        email_sel="#usernameField",
        pass_sel="#passwordField",  # noqa: S106 — CSS selector, not a secret
        submit_sel="button[type='submit']",
    ),
    "indeed": BoardSpec(
        name="indeed",
        service_name="jobagent_board_indeed",
        allowed_hosts=frozenset({"in.indeed.com", "secure.indeed.com"}),
        login_url="https://secure.indeed.com/auth",
        email_sel="input[type='email']",
        pass_sel="input[type='password']",  # noqa: S106 — CSS selector, not a secret
        submit_sel="button[type='submit']",
    ),
    "wellfound": BoardSpec(
        name="wellfound",
        service_name="jobagent_board_wellfound",
        allowed_hosts=frozenset({"wellfound.com", "www.wellfound.com"}),
        login_url="https://wellfound.com/login",
        email_sel="#user_email",
        pass_sel="#user_password",  # noqa: S106 — CSS selector, not a secret
        submit_sel="input[type='submit'], button[type='submit']",
    ),
}

# Zero-prompt local-only bookmarklet: auto-extracts JobPosting JSON-LD / DOM + external ATS link.
CLIP_BOOKMARKLET = (
    "javascript:(()=>{const q=s=>document.querySelector(s)?.innerText?.trim()||'';"
    "let ld=null;for(const s of document.querySelectorAll('script[type=\"application/ld+json\"]'))"
    "{try{const j=JSON.parse(s.textContent);const a=Array.isArray(j)?j:[j];"
    "const h=a.find(x=>x&&String(x['@type']).includes('JobPosting'));if(h){ld=h;break}}"
    "catch(e){}}"
    "const ldLoc=ld?.jobLocation?"
    "(Array.isArray(ld.jobLocation)?ld.jobLocation[0]:ld.jobLocation):null;"
    "const addr=ldLoc?.address;"
    "const title=ld?.title||q('h1')||document.title;"
    "const company=ld?.hiringOrganization?.name"
    "||q('.job-details-jobs-unified-top-card__company-name')"
    "||q('[class*=\"jd-header-comp-name\"],[class*=\"company-name\"]')"
    "||q('[data-testid=\"inlineHeader-companyName\"]')"
    "||q('a[href*=\"/company/\"] h2, [class*=\"styles_startupHeader\"] a')||'Unknown';"
    "const location=[addr?.addressLocality,addr?.addressRegion,addr?.addressCountry]"
    ".filter(Boolean).join(', ')"
    "||q('.job-details-jobs-unified-top-card__primary-description-container')"
    "||q('[class*=\"jd-header-loc\"],[data-testid=\"inlineHeader-companyLocation\"]')"
    "||q('[class*=\"styles_location\"]')||'unknown';"
    "const ext=[...document.querySelectorAll('a[href]')].map(a=>a.href)"
    ".find(h=>/boards\\.greenhouse\\.io|job-boards\\.greenhouse\\.io|jobs\\.lever\\.co|"
    "jobs\\.ashbyhq\\.com|myworkdayjobs\\.com|jobs\\.smartrecruiters\\.com/i.test(h))||'';"
    "const jd=(ld?.description?ld.description.replace(/<[^>]+>/g,' '):"
    "(q('#job-details')||q('[class*=\"job-desc\"]')||q('#jobDescriptionText')"
    "||q('[class*=\"styles_description\"]')||document.body.innerText||'')).slice(0,25000);"
    "const d={url:location.href,title,company,location:location.slice(0,120),"
    "external_apply_url:ext,jd_text:jd};"
    "navigator.clipboard.writeText(JSON.stringify(d,null,2))"
    ".then(()=>alert('Copied: '+company+' — '+title+(ext?' [DIRECT ATS]':'')))})();"
)


def build_board_search_url(
    board: str,
    *,
    query: str = "Python OR Rust OR Backend OR Distributed Systems",
    location: str = "India",
    exp_years: int = 4,
) -> str:
    """Return a clean pre-filtered search URL for visible manual browsing (zero scraping)."""
    spec = get_board_spec(board)
    q = quote_plus(query.strip() or "Software Engineer")
    loc = quote_plus(location.strip() or "India")
    if spec.name == "linkedin":
        # f_WT=1,3 -> On-site + Hybrid; f_E=3,4 -> Associate + Mid-Senior; f_TPR=r604800 -> past 7d.
        return (
            f"https://www.linkedin.com/jobs/search/?keywords={q}&location={loc}"
            "&f_WT=1%2C3&f_E=3%2C4&f_TPR=r604800&sortBy=DD"
        )
    if spec.name == "naukri":
        slug_raw = query.lower().strip().replace(" or ", "-").replace(" ", "-")
        slug = "".join(c for c in slug_raw if c.isalnum() or c == "-").strip("-")
        slug = slug or "software-engineer"
        loc_raw = location.lower().strip().replace(" ", "-")
        loc_slug = "".join(c for c in loc_raw if c.isalnum() or c == "-").strip("-") or "india"
        return (
            f"https://www.naukri.com/{slug}-jobs-in-{loc_slug}"
            f"?experience={max(0, min(exp_years, 20))}&jobAge=7&wfhType=0&wfhType=2"
        )
    if spec.name == "indeed":
        return f"https://in.indeed.com/jobs?q={q}&l={loc}&fromage=7&sort=date"
    # Wellfound India engineering roles URL (clean user browsing, zero automation).
    return f"https://wellfound.com/role/l/software-engineer/{loc.lower()}"


def get_board_spec(board: str) -> BoardSpec:
    """Return validated BoardSpec for linkedin | naukri | indeed | wellfound."""
    key = board.strip().lower()
    if key not in BOARD_SPECS:
        allowed = ", ".join(sorted(BOARD_SPECS))
        raise ValueError(f"Unsupported board {board!r} (expected one of: {allowed}).")
    return BOARD_SPECS[key]


def set_board_credential(
    board: str,
    username: str,
    password: str,
    *,
    secret_setter: Callable[[str, str, str], None] = keyring.set_password,
) -> str:
    """Persist board password strictly into OS Keychain; never returns or logs secret."""
    spec = get_board_spec(board)
    clean_user = username.strip()
    if not clean_user:
        raise ValueError("Username/email cannot be empty.")
    if not password:
        raise ValueError("Password cannot be empty.")
    secret_setter(spec.service_name, clean_user, password)
    del password
    return spec.service_name


def get_board_credential_status(
    board: str,
    username: str,
    *,
    secret_getter: Callable[[str, str], str | None] = keyring.get_password,
) -> CredentialStatus:
    """Return ONLY 'SET' or 'MISSING' — never leaks or retains the secret."""
    spec = get_board_spec(board)
    clean_user = username.strip()
    if not clean_user:
        return "MISSING"
    present = bool(secret_getter(spec.service_name, clean_user))
    return "SET" if present else "MISSING"


async def open_board_session(
    board: str,
    *,
    cdp_url: str = "http://127.0.0.1:9222",
) -> dict[str, str]:
    """Open the board login/home page in the visible isolated Chromium session."""
    spec = get_board_spec(board)
    safe_cdp = verify_localhost_cdp(cdp_url)
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Run `uv sync --extra dev --extra browser` first."
        ) from exc

    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(safe_cdp)
        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = await context.new_page()
        await page.goto(spec.login_url, wait_until="domcontentloaded", timeout=30_000)
        return {"board": spec.name, "url": str(page.url), "mode": "visible_manual"}


async def login_board_session(
    board: str,
    *,
    username: str,
    cdp_url: str = "http://127.0.0.1:9222",
    secret_getter: Callable[[str, str], str | None] = keyring.get_password,
) -> dict[str, object]:
    """Explicit user-invoked origin-allowlisted login in visible Chromium (pauses on CAPTCHA/OTP).

    Never invoked in background jobs, scan, rank, or prepare.
    """
    spec = get_board_spec(board)
    safe_cdp = verify_localhost_cdp(cdp_url)
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Run `uv sync --extra dev --extra browser` first."
        ) from exc

    adapter = BaseAdapter()
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(safe_cdp)
        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = await context.new_page()
        await page.goto(spec.login_url, wait_until="domcontentloaded", timeout=30_000)

        # Verify origin and CAPTCHA visibility before reading anything from Keychain.
        host_status, host = adapter.verify_host(str(page.url), set(spec.allowed_hosts))
        if host_status != AdapterStatus.OK:
            return {
                "login_attempted": False,
                "status": AdapterStatus.UNTRUSTED_HOST.value,
                "host": host,
                "next_action": "Unexpected redirect origin — sign in manually.",
            }
        if await adapter.has_visible_captcha(page):
            return {
                "login_attempted": False,
                "status": AdapterStatus.VISIBLE_CAPTCHA.value,
                "host": host,
                "next_action": "Visible CAPTCHA detected — complete login/OTP manually.",
            }

        res = await blind_login(
            page,
            service_name=spec.service_name,
            email=username.strip(),
            allowed_hosts=set(spec.allowed_hosts),
            email_sel=spec.email_sel,
            pass_sel=spec.pass_sel,
            submit_sel=spec.submit_sel,
            secret_getter=secret_getter,
        )
        return {
            **res,
            "status": AdapterStatus.OK.value,
            "next_action": "Complete any 2FA/OTP/CAPTCHA in the visible window if prompted.",
        }


@dataclass(frozen=True, slots=True)
class ClipImportResult:
    company: str
    title: str
    canonical_apply_url: str
    ats_type: AtsType
    preferred_route: DirectRoute
    upsert_stats: UpsertStats
    already_applied_match_id: int | None
    job_id: int | None


def parse_clipped_payload(raw_json: str) -> dict[str, Any]:
    """Parse and validate minimal JSON payload copied by bookmarklet or extension."""
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid clipped JSON payload: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ValueError("Clipped payload must be a JSON object.")
    for required in ("url", "company", "title", "jd_text"):
        val = str(data.get(required, "")).strip()
        if not val:
            raise ValueError(f"Missing required clipped field: {required!r}")
    return data


def import_clipped_job(conn: sqlite3.Connection, raw_json: str) -> ClipImportResult:
    """Import a clipped LinkedIn/Naukri/Indeed tab with dedup and direct-ATS preference."""
    data = parse_clipped_payload(raw_json)
    board_url = str(data["url"]).strip()
    external_url = str(data.get("external_apply_url") or "").strip()

    preferred_route: DirectRoute = "ASSISTED_BOARD_APPLY"
    apply_url = board_url
    if external_url:
        ext_ats = detect_ats(external_url)
        if ext_ats in _DIRECT_ATS_TYPES:
            apply_url = external_url
            preferred_route = "DIRECT_ATS"

    posting = normalize_job(
        {
            "source": JobSource.MANUAL.value,
            "source_url": board_url,
            "canonical_apply_url": apply_url,
            "company": str(data["company"]).strip(),
            "title": str(data["title"]).strip(),
            "location": str(data.get("location") or "unknown").strip(),
            "work_mode": str(data.get("work_mode") or "unknown").strip(),
            "employment_type": str(data.get("employment_type") or "unknown").strip(),
            "jd_text": str(data["jd_text"]).strip(),
        }
    )

    stats = upsert_jobs(conn, [posting])
    placeholders = ", ".join("?" for _ in _APPLIED_STATUSES)
    applied_match = conn.execute(
        f"""
        SELECT id FROM jobs
        WHERE (job_key = ? OR canonical_apply_url = ? OR soft_dup_hash = ?)
          AND status IN ({placeholders})
        ORDER BY id ASC LIMIT 1
        """,  # noqa: S608 — fixed internal status placeholders
        (
            posting.job_key,
            str(posting.canonical_apply_url),
            posting.soft_dup_hash,
            *_APPLIED_STATUSES,
        ),
    ).fetchone()
    row = conn.execute(
        "SELECT id FROM jobs WHERE job_key = ? OR canonical_apply_url = ? LIMIT 1",
        (posting.job_key, str(posting.canonical_apply_url)),
    ).fetchone()

    return ClipImportResult(
        company=posting.company,
        title=posting.title,
        canonical_apply_url=str(posting.canonical_apply_url),
        ats_type=posting.ats_type,
        preferred_route=preferred_route,
        upsert_stats=stats,
        already_applied_match_id=int(applied_match["id"]) if applied_match else None,
        job_id=int(row["id"]) if row else None,
    )
