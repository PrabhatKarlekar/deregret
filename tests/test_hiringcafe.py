"""Offline tests for HiringCafe MCP parsing, rate-limit stop, and deterministic skill diff."""

from __future__ import annotations

from pathlib import Path

import yaml

from jobagent.discover.hiringcafe_mcp import search_hiringcafe
from jobagent.match.llm_scorer import compute_deterministic_skill_diff
from jobagent.models import AtsType, JobSource, MasterProfile

FIXTURES = Path(__file__).parent / "fixtures"


def test_deterministic_skill_diff_prevents_hallucinated_gaps() -> None:
    profile = MasterProfile.model_validate(
        yaml.safe_load((FIXTURES / "fake_profile.yaml").read_text(encoding="utf-8"))
    )
    # Candidate ALREADY has Python, PostgreSQL, Linux, Docker, Go, Redis, Kubernetes, Terraform.
    jd = (
        "We need Python, PostgreSQL, Kubernetes, and eBPF experience. "
        "Please go apply if you love Rust and Kafka!"
    )
    matched, missing = compute_deterministic_skill_diff(jd, profile)
    assert "Python" in matched
    assert "PostgreSQL" in matched
    assert "Kubernetes" in matched
    assert "Kubernetes" not in missing
    assert "Go" not in matched  # lowercase verb "go" must NOT match Go language
    assert "eBPF" in missing
    assert "Rust" in missing
    assert "Kafka" in missing


def test_hiringcafe_mcp_parses_cards_skips_known_and_stops_on_429() -> None:
    calls: list[str] = []

    def fake_mcp(payload: dict):
        name = payload["params"]["name"]
        calls.append(name)
        if name == "search_jobs":
            if payload["params"]["arguments"].get("search") == "rate_limited":
                raise RuntimeError("HiringCafe MCP HTTP 429 rate-limit (Retry-After: 60)")
            return {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "_meta": {
                        "hiringcafe.com/job-cards": {
                            "jobs": [
                                {
                                    "id": "known1",
                                    "title": "Old Job",
                                    "company": "OldCorp",
                                    "url": "https://hiringcafe.com/job/old-known1",
                                },
                                {
                                    "id": "new1",
                                    "title": "Rust Engineer",
                                    "company": "AcmeLabs",
                                    "url": "https://hiringcafe.com/job/rust-new1?utm_source=claude",
                                },
                            ]
                        }
                    }
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "# [Rust Engineer](https://hiringcafe.com/job/rust-new1)\n"
                            "- **Location:** India\n"
                            "- **Workplace:** Remote\n"
                            "- **Employment type:** Full Time\n"
                            "- **Seniority:** Mid Level\n"
                            "- **Posted:** 2026-12-20\n"
                            "- **Job ID:** new1\n"
                            "- **View & apply:** https://hiringcafe.com/job/rust-new1\n\n"
                            "## Full description\nBuild async Rust distributed systems on Linux.\n"
                        ),
                    }
                ]
            },
        }

    jobs, errors = search_hiringcafe(
        queries=[
            {"search": "Rust", "location": "India", "limit": 5},
            {"search": "rate_limited", "location": "India", "limit": 5},
            {"search": "never_called", "location": "India", "limit": 5},
        ],
        known_req_ids={"known1"},
        mcp_post=fake_mcp,
        pause_seconds=0.0,
    )
    assert len(jobs) == 1
    assert jobs[0].source == JobSource.HIRINGCAFE_MCP
    assert jobs[0].ats_type == AtsType.CUSTOM
    assert jobs[0].ats_req_id == "new1"
    assert jobs[0].work_mode == "remote"
    assert jobs[0].employment_type == "full-time"
    assert "async Rust" in jobs[0].jd_text
    assert calls == ["search_jobs", "get_job_details", "search_jobs"]
    assert len(errors) == 1 and "429" in errors[0]
