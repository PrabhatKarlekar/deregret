"""Job normalization, canonical URL handling, ATS detection, and two-tier deduplication."""

from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from jobagent.models import AtsType, JobPosting, JobSource

TRACKING_PARAM_PREFIXES = ("utm_", "mc_")
TRACKING_PARAM_EXACT = frozenset(
    {
        "gh_src",
        "ref",
        "referrer",
        "source",
        "src",
        "trk",
        "trkinfo",
        "fbclid",
        "gclid",
        "li_fat_id",
        "lever-origin",
        "lever-source",
    }
)

_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^a-z0-9\s]")
_GH_ID_RE = re.compile(r"/jobs/(\d+)")
_LEVER_ID_RE = re.compile(r"/([0-9a-f]{8}-[0-9a-f-]{27,})", re.IGNORECASE)
_ASHBY_ID_RE = re.compile(r"/([0-9a-f]{8}-[0-9a-f-]{27,})", re.IGNORECASE)
_WORKDAY_ID_RE = re.compile(r"_([A-Z0-9-]+)$")


def normalize_text(value: str) -> str:
    """Lowercase, strip punctuation, and collapse whitespace for stable hashing."""
    lowered = _PUNCT_RE.sub(" ", value.lower())
    return _WS_RE.sub(" ", lowered).strip()


def canonicalize_url(raw_url: str) -> str:
    """Strip fragments and harmless tracking params while keeping meaningful req params."""
    parsed = urlparse(raw_url.strip())
    scheme = parsed.scheme.lower() or "https"
    netloc = parsed.netloc.lower()
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    if netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]

    path = re.sub(r"/{2,}", "/", parsed.path)
    if len(path) > 1:
        path = path.rstrip("/")

    kept_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith(TRACKING_PARAM_PREFIXES)
        and k.lower() not in TRACKING_PARAM_EXACT
    ]
    kept_params.sort()
    query = urlencode(kept_params, doseq=True)
    return urlunparse((scheme, netloc, path, "", query, ""))


def detect_ats(url: str) -> AtsType:
    """Classify employer ATS provider from a job posting URL (including embedded ?gh_jid=)."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    query_keys = {k.lower() for k, _ in parse_qsl(parsed.query)}
    if "greenhouse.io" in host or "gh_jid" in query_keys:
        return AtsType.GREENHOUSE
    if "lever.co" in host:
        return AtsType.LEVER
    if "ashbyhq.com" in host:
        return AtsType.ASHBY
    if "smartrecruiters.com" in host:
        return AtsType.SMARTRECRUITERS
    if "myworkdayjobs.com" in host:
        return AtsType.WORKDAY
    if "linkedin.com" in host:
        return AtsType.LINKEDIN
    if "naukri.com" in host:
        return AtsType.NAUKRI
    return AtsType.CUSTOM if host else AtsType.UNKNOWN


def extract_ats_req_id(
    canonical_url: str,
    ats_type: AtsType,
    explicit_id: str | None = None,
) -> str | None:
    """Extract a stable ATS requisition ID when available."""
    if explicit_id and explicit_id.strip():
        return explicit_id.strip()
    path = urlparse(canonical_url).path
    pattern = {
        AtsType.GREENHOUSE: _GH_ID_RE,
        AtsType.LEVER: _LEVER_ID_RE,
        AtsType.ASHBY: _ASHBY_ID_RE,
        AtsType.WORKDAY: _WORKDAY_ID_RE,
    }.get(ats_type)
    if pattern is None:
        return None
    match = pattern.search(path)
    return match.group(1) if match else None


def compute_job_key(canonical_url: str, ats_req_id: str | None = None) -> str:
    """Primary dedup key combining canonical apply URL and optional ATS req ID."""
    if ats_req_id:
        return f"{canonical_url}#{ats_req_id}"
    return canonical_url


def compute_soft_dup_hash(company: str, title: str, location: str, jd_text: str) -> str:
    """Secondary soft-duplicate digest (flagged for review, never silently merged)."""
    desc_prefix = normalize_text(jd_text)[:1000]
    material = "|".join(
        (
            normalize_text(company),
            normalize_text(title),
            normalize_text(location),
            hashlib.sha256(desc_prefix.encode("utf-8")).hexdigest()[:16],
        )
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def source_priority(source: JobSource) -> int:
    """Higher number wins when duplicate job_key arrives from multiple discovery sources."""
    return {
        JobSource.GREENHOUSE: 100,
        JobSource.LEVER: 100,
        JobSource.ASHBY: 100,
        JobSource.AMAZON_JOBS: 100,
        JobSource.WORKDAY: 95,
        JobSource.SMARTRECRUITERS: 90,
        JobSource.MANUAL: 80,
        JobSource.HIRINGCAFE_MCP: 70,
        JobSource.ARBEITNOW: 60,
        JobSource.REMOTIVE: 60,
        JobSource.JOBSPY: 50,
    }.get(source, 0)


def normalize_job(raw: dict[str, Any]) -> JobPosting:
    """Convert a raw dictionary into a validated, deduplication-ready JobPosting."""
    raw_apply = str(raw.get("canonical_apply_url") or raw.get("apply_url") or raw["source_url"])
    canonical_apply = canonicalize_url(raw_apply)
    source_url = raw.get("source_url") or raw_apply
    ats_raw = raw.get("ats_type")
    ats_type = AtsType(ats_raw) if ats_raw else detect_ats(canonical_apply)
    ats_req_id = extract_ats_req_id(canonical_apply, ats_type, raw.get("ats_req_id"))
    company = str(raw["company"]).strip()
    title = str(raw["title"]).strip()
    location = str(raw.get("location") or "unknown").strip()
    jd_text = str(raw["jd_text"]).strip()

    return JobPosting(
        job_key=compute_job_key(canonical_apply, ats_req_id),
        soft_dup_hash=compute_soft_dup_hash(company, title, location, jd_text),
        source=JobSource(raw["source"]),
        source_url=str(source_url),
        canonical_apply_url=canonical_apply,
        ats_type=ats_type,
        ats_req_id=ats_req_id,
        company=company,
        title=title,
        location=location,
        work_mode=raw.get("work_mode", "unknown"),
        employment_type=raw.get("employment_type", "unknown"),
        seniority=raw.get("seniority", "unknown"),
        salary_min=raw.get("salary_min"),
        salary_max=raw.get("salary_max"),
        currency=raw.get("currency"),
        jd_text=jd_text,
        posted_at=raw.get("posted_at"),
        first_seen_at=raw.get("first_seen_at"),
        last_verified_at=raw.get("last_verified_at"),
    )
