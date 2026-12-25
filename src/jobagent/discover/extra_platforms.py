"""Additional zero-auth public job platform collectors.

Covers:
- Workday CXS public career-board JSON API (Intel, HPE, NVIDIA, Mastercard, PayPal, etc.)
- Amazon Jobs public search JSON API (`amazon.jobs/en/search.json`)
- Arbeitnow public API (Europe / UK / Germany / visa-sponsored tech roles)
- Remotive public API (remote software engineering roles)
- SmartRecruiters public postings API (where company publishes unauthenticated listings)
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from jobagent.discover.ats_feeds import strip_html
from jobagent.match.normalize import normalize_job
from jobagent.models import AtsType, JobPosting, JobSource

HttpGetJson = Callable[[str], Any]
HttpPostJson = Callable[[str, dict[str, Any]], Any]
_logger = logging.getLogger(__name__)

_ENG_HINT_RE = re.compile(
    r"\b(software|engineer|developer|systems?|backend|rust|c\+\+|python|linux|network|"
    r"security|crypto|cryptography|privacy|distributed|platform|infrastructure|infra|"
    r"sre|reliability|sdet|qa|quality|automation|test|hpc|ml|machine\s+learning|ai|"
    r"research|protocol|kernel|storage|database|cloud|devops|observability|sde)\b",
    re.IGNORECASE,
)


def default_get_json(url: str, timeout: float = 15.0) -> Any:
    resp = httpx.get(
        url,
        headers={
            "User-Agent": "JobAgentLocal/0.1 (personal job search)",
            "Accept": "application/json",
        },
        timeout=timeout,
        follow_redirects=True,
    )
    if resp.status_code == 429:
        retry_after = resp.headers.get("Retry-After", "unspecified")
        raise RuntimeError(f"HTTP 429 rate-limited on {url} (Retry-After: {retry_after})")
    resp.raise_for_status()
    return resp.json()


def default_post_json(url: str, payload: dict[str, Any], timeout: float = 15.0) -> Any:
    resp = httpx.post(
        url,
        headers={
            "User-Agent": "JobAgentLocal/0.1 (personal job search)",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=timeout,
        follow_redirects=True,
    )
    if resp.status_code == 429:
        retry_after = resp.headers.get("Retry-After", "unspecified")
        raise RuntimeError(f"HTTP 429 rate-limited on {url} (Retry-After: {retry_after})")
    resp.raise_for_status()
    return resp.json()


def fetch_workday_cxs(
    *,
    company: str,
    tenant: str,
    wd: str,
    site: str,
    search_text: str = "India",
    limit: int = 20,
    max_pages: int = 2,
    fetch_details: bool = True,
    max_details: int = 12,
    pause_seconds: float = 0.25,
    known_job_keys: set[str] | None = None,
    http_post: HttpPostJson = default_post_json,
    http_get: HttpGetJson = default_get_json,
) -> list[JobPosting]:
    """Read published Workday listings via unauthenticated CXS JSON endpoints."""
    base = f"https://{tenant}.{wd}.myworkdayjobs.com"
    list_url = f"{base}/wday/cxs/{tenant}/{site}/jobs"
    known = known_job_keys or set()
    postings: list[JobPosting] = []
    details_fetched = 0

    for page_idx in range(max_pages):
        data = http_post(
            list_url,
            {
                "appliedFacets": {},
                "limit": limit,
                "offset": page_idx * limit,
                "searchText": search_text,
            },
        )
        items = data.get("jobPostings") or []
        if not items:
            break

        for item in items:
            title = str(item.get("title") or "").strip()
            ext_path = str(item.get("externalPath") or "").strip()
            if not title or not ext_path or not _ENG_HINT_RE.search(title):
                continue
            apply_url = f"{base}/en-US/{site}{ext_path}"
            location = str(item.get("locationsText") or search_text or "unknown").strip()
            req_ids = item.get("bulletFields") or []
            req_id = str(req_ids[0]).strip() if req_ids else None
            candidate_key = f"{apply_url}#{req_id}" if req_id else apply_url
            if candidate_key in known or apply_url in known:
                continue
            jd_text = f"{title} ({location})"

            if fetch_details and details_fetched < max_details:
                if pause_seconds > 0:
                    time.sleep(pause_seconds)
                try:
                    detail = http_get(f"{base}/wday/cxs/{tenant}/{site}{ext_path}")
                    info = detail.get("jobPostingInfo") or {}
                    raw_desc = str(info.get("jobDescription") or "")
                    if raw_desc:
                        jd_text = strip_html(raw_desc)
                    location = str(info.get("location") or location)
                    req_id = str(info.get("jobReqId") or req_id or "") or None
                    details_fetched += 1
                except Exception as exc:
                    _logger.warning(
                        "Workday detail skipped for %s (%s): %s", company, ext_path, exc
                    )

            postings.append(
                normalize_job(
                    {
                        "source": JobSource.WORKDAY.value,
                        "source_url": apply_url,
                        "canonical_apply_url": apply_url,
                        "ats_type": AtsType.WORKDAY.value,
                        "ats_req_id": req_id,
                        "company": company,
                        "title": title,
                        "location": location,
                        "jd_text": jd_text,
                    }
                )
            )
    return postings


def fetch_amazon_jobs(
    *,
    country: str = "IND",
    category: str = "software-development",
    result_limit: int = 40,
    http_get: HttpGetJson = default_get_json,
) -> list[JobPosting]:
    """Read official Amazon Jobs public search JSON feed."""
    url = (
        "https://www.amazon.jobs/en/search.json"
        f"?normalized_country_code[]={country}&category[]={category}&result_limit={result_limit}"
    )
    data = http_get(url)
    postings: list[JobPosting] = []
    for item in data.get("jobs") or []:
        title = str(item.get("title") or "").strip()
        job_path = str(item.get("job_path") or "").strip()
        if not title or not job_path:
            continue
        apply_url = f"https://www.amazon.jobs{job_path}"
        parts = [
            strip_html(str(item.get("description") or "")),
            strip_html(str(item.get("basic_qualifications") or "")),
            strip_html(str(item.get("preferred_qualifications") or "")),
        ]
        jd_text = "\n".join(p for p in parts if p) or title
        location = str(item.get("normalized_location") or item.get("location") or country)
        req_id = str(item.get("id_icims") or item.get("id") or "") or None
        postings.append(
            normalize_job(
                {
                    "source": JobSource.AMAZON_JOBS.value,
                    "source_url": apply_url,
                    "canonical_apply_url": apply_url,
                    "ats_type": AtsType.CUSTOM.value,
                    "ats_req_id": req_id,
                    "company": "Amazon",
                    "title": title,
                    "location": location,
                    "employment_type": "full-time",
                    "jd_text": jd_text,
                }
            )
        )
    return postings


def fetch_remotive(
    *,
    category: str = "software-dev",
    limit: int = 25,
    http_get: HttpGetJson = default_get_json,
) -> list[JobPosting]:
    """Read Remotive's free public remote software jobs JSON API."""
    url = f"https://remotive.com/api/remote-jobs?category={category}&limit={limit}"
    data = http_get(url)
    postings: list[JobPosting] = []
    for item in data.get("jobs") or []:
        apply_url = str(item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()
        if not apply_url or not title:
            continue
        loc = str(item.get("candidate_required_location") or "Remote").strip()
        emp = str(item.get("job_type") or "").lower()
        if "full" in emp:
            emp_type = "full-time"
        elif "contract" in emp:
            emp_type = "contract"
        else:
            emp_type = "unknown"
        jd_text = strip_html(str(item.get("description") or "")) or title
        postings.append(
            normalize_job(
                {
                    "source": JobSource.REMOTIVE.value,
                    "source_url": apply_url,
                    "canonical_apply_url": apply_url,
                    "ats_type": AtsType.CUSTOM.value,
                    "ats_req_id": str(item.get("id") or "") or None,
                    "company": str(item.get("company_name") or "Unknown"),
                    "title": title,
                    "location": loc,
                    "work_mode": "remote",
                    "employment_type": emp_type,
                    "jd_text": jd_text,
                }
            )
        )
    return postings


def fetch_arbeitnow(
    *,
    http_get: HttpGetJson = default_get_json,
) -> list[JobPosting]:
    """Read Arbeitnow's public API (Europe / UK / Germany / visa-sponsored roles)."""
    data = http_get("https://www.arbeitnow.com/api/job-board-api")
    postings: list[JobPosting] = []
    for item in data.get("data") or []:
        title = str(item.get("title") or "").strip()
        apply_url = str(item.get("url") or "").strip()
        if not title or not apply_url or not _ENG_HINT_RE.search(title):
            continue
        loc = str(item.get("location") or "Europe").strip()
        is_remote = bool(item.get("remote"))
        jd_text = strip_html(str(item.get("description") or "")) or title
        postings.append(
            normalize_job(
                {
                    "source": JobSource.ARBEITNOW.value,
                    "source_url": apply_url,
                    "canonical_apply_url": apply_url,
                    "ats_type": AtsType.CUSTOM.value,
                    "ats_req_id": str(item.get("slug") or "") or None,
                    "company": str(item.get("company_name") or "Unknown"),
                    "title": title,
                    "location": loc,
                    "work_mode": "remote" if is_remote else "unknown",
                    "jd_text": jd_text,
                }
            )
        )
    return postings


def fetch_smartrecruiters(
    *,
    company: str,
    company_id: str,
    limit: int = 40,
    http_get: HttpGetJson = default_get_json,
) -> list[JobPosting]:
    """Read SmartRecruiters public postings API (skips cleanly if empty)."""
    url = f"https://api.smartrecruiters.com/v1/companies/{company_id}/postings?limit={limit}"
    data = http_get(url)
    postings: list[JobPosting] = []
    for item in data.get("content") or []:
        posting_id = str(item.get("id") or "").strip()
        title = str(item.get("name") or "").strip()
        if not posting_id or not title or not _ENG_HINT_RE.search(title):
            continue
        loc_obj = item.get("location") or {}
        loc_parts = (loc_obj.get("city"), loc_obj.get("region"), loc_obj.get("country"))
        loc = ", ".join(str(x) for x in loc_parts if x) or "unknown"
        apply_url = f"https://jobs.smartrecruiters.com/{company_id}/{posting_id}"
        postings.append(
            normalize_job(
                {
                    "source": JobSource.SMARTRECRUITERS.value,
                    "source_url": apply_url,
                    "canonical_apply_url": apply_url,
                    "ats_type": AtsType.SMARTRECRUITERS.value,
                    "ats_req_id": posting_id,
                    "company": company,
                    "title": title,
                    "location": loc,
                    "work_mode": "remote" if loc_obj.get("remote") else "unknown",
                    "jd_text": title,
                }
            )
        )
    return postings


def fetch_extra_platforms(
    cfg: dict[str, Any],
    *,
    known_workday_keys: set[str] | None = None,
    http_get: HttpGetJson = default_get_json,
    http_post: HttpPostJson = default_post_json,
) -> tuple[list[JobPosting], list[str]]:
    """Run configured Workday, Amazon Jobs, Remotive, Arbeitnow, and SmartRecruiters sources."""
    collected: list[JobPosting] = []
    errors: list[str] = []

    for wd_entry in cfg.get("workday_companies") or []:
        comp = str(wd_entry.get("company") or "").strip()
        try:
            collected.extend(
                fetch_workday_cxs(
                    company=comp,
                    tenant=str(wd_entry["tenant"]),
                    wd=str(wd_entry["wd"]),
                    site=str(wd_entry["site"]),
                    search_text=str(wd_entry.get("search_text", "India")),
                    max_details=int(wd_entry.get("max_details", 10)),
                    known_job_keys=known_workday_keys,
                    http_post=http_post,
                    http_get=http_get,
                )
            )
        except Exception as exc:
            errors.append(f"Workday failed ({comp}): {exc}")

    for sr_entry in cfg.get("smartrecruiters_companies") or []:
        comp = str(sr_entry.get("company") or "").strip()
        try:
            collected.extend(
                fetch_smartrecruiters(
                    company=comp,
                    company_id=str(sr_entry["company_id"]),
                    http_get=http_get,
                )
            )
        except Exception as exc:
            errors.append(f"SmartRecruiters failed ({comp}): {exc}")

    platforms = cfg.get("platforms") or {}
    if platforms.get("amazon_jobs"):
        amz = platforms["amazon_jobs"]
        try:
            collected.extend(
                fetch_amazon_jobs(
                    country=str(amz.get("country", "IND")),
                    category=str(amz.get("category", "software-development")),
                    result_limit=int(amz.get("result_limit", 40)),
                    http_get=http_get,
                )
            )
        except Exception as exc:
            errors.append(f"Amazon Jobs failed: {exc}")

    if platforms.get("remotive"):
        try:
            collected.extend(fetch_remotive(http_get=http_get))
        except Exception as exc:
            errors.append(f"Remotive failed: {exc}")

    if platforms.get("arbeitnow"):
        try:
            collected.extend(fetch_arbeitnow(http_get=http_get))
        except Exception as exc:
            errors.append(f"Arbeitnow failed: {exc}")

    return collected, errors
