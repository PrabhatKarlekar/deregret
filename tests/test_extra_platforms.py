"""Offline tests for Workday CXS, Amazon Jobs, Remotive, Arbeitnow, and gh_jid detection."""

from __future__ import annotations

from jobagent.discover.extra_platforms import fetch_extra_platforms
from jobagent.match.normalize import detect_ats
from jobagent.models import AtsType, JobSource


def test_detect_ats_requires_trusted_greenhouse_host() -> None:
    # Arbitrary domains carrying ?gh_jid= must NOT auto-route to Greenhouse PII fill.
    assert (
        detect_ats("https://www.okta.com/company/careers/job-listing?gh_jid=8505863")
        == AtsType.CUSTOM
    )
    assert (
        detect_ats("https://job-boards.greenhouse.io/embed/job_app?for=okta&token=8505863")
        == AtsType.GREENHOUSE
    )
    assert (
        detect_ats("https://intel.wd1.myworkdayjobs.com/en-US/External/job/India/123")
        == AtsType.WORKDAY
    )


def test_fetch_extra_platforms_parses_all_sources_and_isolates_failures() -> None:
    def fake_post(url: str, payload: dict):
        if "broken.wd1" in url:
            raise RuntimeError("422")
        if payload.get("offset", 0) > 0:
            return {"jobPostings": []}
        return {
            "jobPostings": [
                {
                    "title": "Software Systems Engineer",
                    "externalPath": "/job/Pune/Sys_R123",
                    "locationsText": "Pune, India",
                    "bulletFields": ["R123"],
                },
                {
                    "title": "Account Executive",  # non-eng skipped
                    "externalPath": "/job/Pune/Sales_R999",
                    "locationsText": "Pune, India",
                },
            ]
        }

    def fake_get(url: str):
        if "myworkdayjobs.com" in url:
            return {
                "jobPostingInfo": {
                    "jobDescription": "<p>C++, Linux, and networking.</p>",
                    "location": "Pune, India",
                    "jobReqId": "R123",
                }
            }
        if "amazon.jobs" in url:
            return {
                "jobs": [
                    {
                        "id_icims": "AMZ-1",
                        "title": "SDE II - Distributed Systems",
                        "job_path": "/en/jobs/AMZ-1/sde-ii",
                        "normalized_location": "Bengaluru, IND",
                        "description": "<p>Build distributed services.</p>",
                        "basic_qualifications": "<p>Python or Rust or C++.</p>",
                        "preferred_qualifications": "",
                    }
                ]
            }
        if "remotive.com" in url:
            return {
                "jobs": [
                    {
                        "id": 77,
                        "title": "Backend Rust Engineer",
                        "company_name": "RemoteCo",
                        "url": "https://remotive.com/remote-jobs/77",
                        "candidate_required_location": "Worldwide",
                        "job_type": "full_time",
                        "description": "<p>Async Rust and Postgres.</p>",
                    }
                ]
            }
        if "arbeitnow.com" in url:
            return {
                "data": [
                    {
                        "slug": "sec-berlin-1",
                        "title": "Security Engineer",
                        "company_name": "EuroSec GmbH",
                        "url": "https://www.arbeitnow.com/jobs/sec-berlin-1",
                        "location": "Berlin, Germany",
                        "remote": False,
                        "description": "<p>Linux security and PKI.</p>",
                    }
                ]
            }
        return {"content": []}

    jobs, errors = fetch_extra_platforms(
        {
            "workday_companies": [
                {"company": "Intel", "tenant": "intel", "wd": "wd1", "site": "External"},
                {"company": "Broken", "tenant": "broken", "wd": "wd1", "site": "External"},
            ],
            "platforms": {
                "amazon_jobs": {"country": "IND", "result_limit": 10},
                "remotive": True,
                "arbeitnow": True,
            },
        },
        http_get=fake_get,
        http_post=fake_post,
    )
    sources = {j.source for j in jobs}
    assert JobSource.WORKDAY in sources
    assert JobSource.AMAZON_JOBS in sources
    assert JobSource.REMOTIVE in sources
    assert JobSource.ARBEITNOW in sources
    assert len(jobs) == 4
    assert len(errors) == 1 and "Broken" in errors[0]

    # Confirm cached Workday job_key skips re-fetching detail endpoint.
    detail_calls = 0

    def counting_get(url: str):
        nonlocal detail_calls
        if "myworkdayjobs.com" in url:
            detail_calls += 1
        return fake_get(url)

    cached_key = "https://intel.wd1.myworkdayjobs.com/en-US/External/job/Pune/Sys_R123#R123"
    cached_jobs, _ = fetch_extra_platforms(
        {
            "workday_companies": [
                {"company": "Intel", "tenant": "intel", "wd": "wd1", "site": "External"},
            ]
        },
        known_workday_keys={cached_key},
        http_get=counting_get,
        http_post=fake_post,
    )
    assert cached_jobs == []
    assert detail_calls == 0
