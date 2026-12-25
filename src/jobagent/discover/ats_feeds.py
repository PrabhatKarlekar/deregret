"""Public read-only ATS JSON feed collectors (Greenhouse, Lever, Ashby)."""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from typing import Any

import httpx

from jobagent.match.normalize import normalize_job
from jobagent.models import JobPosting, JobSource

HttpGetJson = Callable[[str], Any]
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def strip_html(raw: str) -> str:
    """Convert ATS HTML job descriptions to clean plain text."""
    unescaped = html.unescape(raw)
    no_tags = _HTML_TAG_RE.sub(" ", unescaped)
    return _WS_RE.sub(" ", no_tags).strip()


def default_http_get_json(url: str, timeout: float = 15.0) -> Any:
    """Perform a single respectful GET request (no retry storm or proxy evasion)."""
    resp = httpx.get(
        url,
        headers={"User-Agent": "JobAgentLocal/0.1 (personal job search)"},
        timeout=timeout,
        follow_redirects=True,
    )
    if resp.status_code == 429:
        retry_after = resp.headers.get("Retry-After", "unspecified")
        raise RuntimeError(f"HTTP 429 rate-limited on {url} (Retry-After: {retry_after})")
    resp.raise_for_status()
    return resp.json()


def fetch_greenhouse(
    company: str,
    board_token: str,
    *,
    http_get: HttpGetJson = default_http_get_json,
) -> list[JobPosting]:
    url = f"https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true"
    data = http_get(url)
    jobs: list[JobPosting] = []
    for item in data.get("jobs", []):
        apply_url = item.get("absolute_url")
        if not apply_url:
            continue
        loc = (item.get("location") or {}).get("name") or "unknown"
        jd = strip_html(str(item.get("content") or "")) or str(item.get("title") or "")
        jobs.append(
            normalize_job(
                {
                    "source": JobSource.GREENHOUSE.value,
                    "source_url": apply_url,
                    "canonical_apply_url": apply_url,
                    "ats_req_id": str(item.get("id") or ""),
                    "company": company,
                    "title": str(item.get("title") or "Untitled"),
                    "location": str(loc),
                    "jd_text": jd,
                }
            )
        )
    return jobs


def fetch_lever(
    company: str,
    board_token: str,
    *,
    http_get: HttpGetJson = default_http_get_json,
) -> list[JobPosting]:
    url = f"https://api.lever.co/v0/postings/{board_token}?mode=json"
    data = http_get(url)
    jobs: list[JobPosting] = []
    for item in data if isinstance(data, list) else []:
        apply_url = item.get("hostedUrl") or item.get("applyUrl")
        if not apply_url:
            continue
        categories = item.get("categories") or {}
        loc = categories.get("location") or "unknown"
        jd = str(item.get("descriptionPlain") or "").strip()
        if not jd:
            jd = strip_html(str(item.get("description") or "")) or str(item.get("text") or "")
        work_mode = str(item.get("workplaceType") or "unknown").lower()
        if work_mode not in {"remote", "hybrid", "onsite"}:
            work_mode = "unknown"
        jobs.append(
            normalize_job(
                {
                    "source": JobSource.LEVER.value,
                    "source_url": apply_url,
                    "canonical_apply_url": apply_url,
                    "ats_req_id": str(item.get("id") or ""),
                    "company": company,
                    "title": str(item.get("text") or "Untitled"),
                    "location": str(loc),
                    "work_mode": work_mode,
                    "jd_text": jd,
                }
            )
        )
    return jobs


def fetch_ashby(
    company: str,
    board_token: str,
    *,
    http_get: HttpGetJson = default_http_get_json,
) -> list[JobPosting]:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{board_token}?includeCompensation=true"
    data = http_get(url)
    jobs: list[JobPosting] = []
    for item in data.get("jobs", []):
        apply_url = item.get("applyUrl") or item.get("jobUrl")
        if not apply_url:
            continue
        loc = item.get("location") or "unknown"
        jd = str(item.get("descriptionPlain") or "").strip()
        if not jd:
            jd = strip_html(str(item.get("descriptionHtml") or "")) or str(item.get("title") or "")
        is_remote = bool(item.get("isRemote"))
        jobs.append(
            normalize_job(
                {
                    "source": JobSource.ASHBY.value,
                    "source_url": apply_url,
                    "canonical_apply_url": apply_url,
                    "ats_req_id": str(item.get("id") or ""),
                    "company": company,
                    "title": str(item.get("title") or "Untitled"),
                    "location": str(loc),
                    "work_mode": "remote" if is_remote else "unknown",
                    "jd_text": jd,
                }
            )
        )
    return jobs


def fetch_watchlist(
    companies: list[dict[str, Any]],
    *,
    http_get: HttpGetJson = default_http_get_json,
) -> tuple[list[JobPosting], list[str]]:
    """Fetch all supported public ATS boards in target_companies.yaml; isolate failures."""
    collected: list[JobPosting] = []
    errors: list[str] = []
    dispatch = {
        "greenhouse": fetch_greenhouse,
        "lever": fetch_lever,
        "ashby": fetch_ashby,
    }
    for entry in companies:
        company = str(entry.get("company") or "").strip()
        ats = str(entry.get("ats_type") or "").strip().lower()
        token = str(entry.get("board_token") or "").strip()
        if not company or not token:
            errors.append(f"Skipped incomplete watchlist entry: {entry!r}")
            continue
        fetcher = dispatch.get(ats)
        if fetcher is None:
            errors.append(f"Skipped {company}: unsupported public JSON ATS '{ats}'")
            continue
        try:
            collected.extend(fetcher(company, token, http_get=http_get))
        except Exception as exc:
            errors.append(f"Failed {company} ({ats}/{token}): {exc}")
    return collected, errors
