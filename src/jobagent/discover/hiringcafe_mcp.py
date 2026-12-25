"""Official HiringCafe public MCP client (https://hiringcafe.com/api/mcp, zero-auth)."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from jobagent.match.normalize import normalize_job
from jobagent.models import AtsType, JobPosting, JobSource

HIRINGCAFE_MCP_URL = "https://hiringcafe.com/api/mcp"
McpPostFn = Callable[[dict[str, Any]], dict[str, Any]]

_FIELD_RE = re.compile(r"^- \*\*([^:]+):\*\*\s*(.+)$", re.MULTILINE)
_FULL_DESC_RE = re.compile(r"## Full description\s*\n(.*)", re.DOTALL | re.IGNORECASE)
_REQ_SUMMARY_RE = re.compile(
    r"## Requirements summary\s*\n(.*?)(?:\n## |\Z)",
    re.DOTALL | re.IGNORECASE,
)


def default_mcp_post(payload: dict[str, Any], timeout: float = 20.0) -> dict[str, Any]:
    """Send a single JSON-RPC request to HiringCafe's public MCP endpoint."""
    resp = httpx.post(
        HIRINGCAFE_MCP_URL,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "JobAgentLocal/0.1 (personal job search)",
        },
        json=payload,
        timeout=timeout,
    )
    if resp.status_code == 429:
        retry_after = resp.headers.get("Retry-After", "unspecified")
        raise RuntimeError(f"HiringCafe MCP HTTP 429 rate-limit (Retry-After: {retry_after})")
    resp.raise_for_status()
    data = resp.json()
    if "error" in data:
        raise RuntimeError(f"HiringCafe MCP error: {json.dumps(data['error'])}")
    return data


def _extract_markdown_text(rpc_response: dict[str, Any]) -> str:
    content = (rpc_response.get("result") or {}).get("content") or []
    parts = [str(item.get("text", "")) for item in content if item.get("type") == "text"]
    return "\n".join(parts)


def parse_search_cards(rpc_response: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract structured job cards from HiringCafe `search_jobs` MCP response."""
    result = rpc_response.get("result") or {}
    meta = result.get("_meta") or {}
    cards_obj = meta.get("hiringcafe.com/job-cards") or {}
    jobs = cards_obj.get("jobs")
    if isinstance(jobs, list):
        return [j for j in jobs if isinstance(j, dict) and j.get("id")]
    return []


def parse_job_details(
    rpc_response: dict[str, Any],
    *,
    fallback_card: dict[str, Any],
) -> JobPosting:
    """Parse markdown returned by `get_job_details` into a normalized JobPosting."""
    md = _extract_markdown_text(rpc_response)
    fields = {k.strip().lower(): v.strip() for k, v in _FIELD_RE.findall(md)}

    full_match = _FULL_DESC_RE.search(md)
    req_match = _REQ_SUMMARY_RE.search(md)
    jd_text = (
        full_match.group(1).strip()
        if full_match
        else (req_match.group(1).strip() if req_match else md.strip())
    )

    job_id = str(fields.get("job id") or fallback_card["id"]).strip()
    view_url = str(fields.get("view & apply") or fallback_card.get("url") or "").strip()
    company = str(fallback_card.get("company") or "Unknown").strip()
    title = str(fallback_card.get("title") or "Untitled").strip()
    location = str(fields.get("location") or "unknown").strip()

    wp = str(fields.get("workplace") or "").lower()
    work_mode = wp if wp in {"remote", "hybrid", "onsite"} else "unknown"

    emp_raw = str(fields.get("employment type") or "").lower()
    if "full" in emp_raw:
        employment_type = "full-time"
    elif "contract" in emp_raw:
        employment_type = "contract"
    elif "intern" in emp_raw:
        employment_type = "internship"
    else:
        employment_type = "unknown"

    seniority = str(fields.get("seniority") or "unknown").strip()
    posted_at = fields.get("posted")

    return normalize_job(
        {
            "source": JobSource.HIRINGCAFE_MCP.value,
            "source_url": view_url,
            "canonical_apply_url": view_url,
            "ats_type": AtsType.CUSTOM.value,
            "ats_req_id": job_id,
            "company": company,
            "title": title,
            "location": location,
            "work_mode": work_mode,
            "employment_type": employment_type,
            "seniority": seniority,
            "jd_text": jd_text or title,
            "posted_at": posted_at,
        }
    )


def search_hiringcafe(
    *,
    queries: list[dict[str, Any]],
    known_req_ids: set[str] | None = None,
    mcp_post: McpPostFn = default_mcp_post,
    pause_seconds: float = 2.0,
    fetch_details: bool = True,
) -> tuple[list[JobPosting], list[str]]:
    """Run polite batched HiringCafe searches and fetch full details only for unseen IDs."""
    known = set(known_req_ids or ())
    seen_this_run: set[str] = set()
    postings: list[JobPosting] = []
    errors: list[str] = []
    req_id_counter = 1

    for idx, q in enumerate(queries):
        if idx > 0 and pause_seconds > 0:
            time.sleep(pause_seconds)
        try:
            search_resp = mcp_post(
                {
                    "jsonrpc": "2.0",
                    "id": req_id_counter,
                    "method": "tools/call",
                    "params": {"name": "search_jobs", "arguments": q},
                }
            )
            req_id_counter += 1
        except Exception as exc:
            errors.append(f"HiringCafe search failed ({q.get('search', '')}): {exc}")
            # Stop immediately on 429 rate limits.
            if "429" in str(exc):
                break
            continue

        for card in parse_search_cards(search_resp):
            job_id = str(card["id"])
            if job_id in known or job_id in seen_this_run:
                continue
            seen_this_run.add(job_id)

            if not fetch_details:
                url = str(card.get("url") or "")
                if not url:
                    continue
                postings.append(
                    normalize_job(
                        {
                            "source": JobSource.HIRINGCAFE_MCP.value,
                            "source_url": url,
                            "canonical_apply_url": url,
                            "ats_type": AtsType.CUSTOM.value,
                            "ats_req_id": job_id,
                            "company": str(card.get("company") or "Unknown"),
                            "title": str(card.get("title") or "Untitled"),
                            "jd_text": " | ".join(str(m) for m in card.get("meta", []))
                            or str(card.get("title") or ""),
                        }
                    )
                )
                continue

            if pause_seconds > 0:
                time.sleep(pause_seconds)
            try:
                detail_resp = mcp_post(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id_counter,
                        "method": "tools/call",
                        "params": {"name": "get_job_details", "arguments": {"job_id": job_id}},
                    }
                )
                req_id_counter += 1
                postings.append(parse_job_details(detail_resp, fallback_card=card))
            except Exception as exc:
                errors.append(f"HiringCafe get_job_details failed ({job_id}): {exc}")
                if "429" in str(exc):
                    return postings, errors

    return postings, errors
