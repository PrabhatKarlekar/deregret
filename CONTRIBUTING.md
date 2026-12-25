# Contributing to JobAgent (`deregret`)

Thank you for helping build a local-first, privacy-respecting, human-gated job application assistant!

## Non-Negotiable Principles

Every pull request must preserve these invariants:

1. **Zero PII, credentials, or personal artifacts in Git.** Never commit real resumes (`.pdf`, `.tex`, `.docx`), SQLite DBs, browser profiles, cookies, API keys, or personal paths (`/Users/<you>/...`). All runtime state lives outside the repo at `$JOBAGENT_HOME` (default `~/JobAgent/`).
2. **No invented facts.** Resume tailoring and screening helpers must trace claims back to verified user records (`master/experience_bank.yaml`, `answer_bank.json`).
3. **No unattended bulk submit.** Do not add `apply-all` commands or auto-submit loops that bypass human review on sensitive/legal fields or unknown wording.
4. **No CAPTCHA / anti-bot / auth-control bypasses.** Always pause cleanly for the user on CAPTCHAs, Turnstile, OTPs, MFA, and email verifications.
5. **No secrets in LLM context or logs.** Use OS credential storage (`keyring`) via origin-guarded helpers (`src/jobagent/apply/blind_login.py`).
6. **Respect platform Terms of Service.** Prefer public ATS APIs (Greenhouse, Lever, Ashby, Workday CXS) and manual import over aggressive scraping.

## Local Development Setup

Requirements: Python 3.12 and [`uv`](https://docs.astral.sh/uv/).

```bash
# Install core + dev dependencies (offline tests do not need Ollama, Chrome, or TeX)
uv sync --extra dev

# Optional extras
uv sync --extra dev --extra browser   # Playwright / browser-use
uv sync --extra dev --extra discover  # MCP client / optional JobSpy

# Run lint and offline test suite
make check
```

## Repository Structure

```text
src/jobagent/
├── cli.py              # Typer CLI entry point (`jobagent`)
├── config.py           # Environment + `$JOBAGENT_HOME` path resolution
├── db.py               # SQLite WAL schema & idempotent migrations
├── doctor.py           # Fail-fast environment diagnostics
├── lock.py             # Phase A / Phase B mutual-exclusion lock (16 GB RAM safety)
├── models.py           # Strict Pydantic v2 domain contracts
├── pipeline.py         # Discovery → rank → prepare orchestration
├── tracker.py          # Evidence-gated status tracking & user corrections
├── discover/           # Public ATS feeds, HiringCafe MCP, manual import, extra platforms
├── match/              # Normalization, hard gates, embeddings, local LLM rubric scorer
├── tailor/             # Fact guard, PDF QA (pypdf), resume builder (LaTeX/DOCX)
└── apply/              # Origin-guarded blind_login, state machine, Greenhouse CDP adapter
templates/              # Blank master vault templates & ATS LaTeX template
scripts/                # Ollama env tuning, isolated Chromium launcher, encrypted backup
tests/                  # Offline pytest suite using synthetic fixtures only
docs/                   # Architecture ADR, OSS comparison & open-core roadmap
```

## High-Impact Areas to Contribute

See [docs/PRODUCT_ARCHITECTURE_AND_ROADMAP.md](docs/PRODUCT_ARCHITECTURE_AND_ROADMAP.md) for the full roadmap. Great first PRs:

- **Standalone ATS adapters:** Add `workday_adapter.py` and `ashby_adapter.py` under `src/jobagent/apply/` with offline HTML fixture tests.
- **Cross-platform PDF backend:** Add a **Typst** backend alongside `pdflatex` so users do not need a multi-GB TeX install.
- **OS secret-store abstraction:** Extend `blind_login.py` and docs cleanly for Windows Credential Manager and Linux Secret Service.
- **Confidence-gated field router:** Deterministically route verified exact matches, safe non-sensitive fallbacks, optional skips, and mandatory human pauses.
- **Portable Candidate Wallet schema:** Formalize JSON Schema for Phase 1 encrypted wallet (+ optional Phase 2 W3C Verifiable Credentials).

## Pull Request Checklist

- [ ] `uv run --no-sync ruff check src tests` passes with zero warnings/errors.
- [ ] `uv run --no-sync pytest` passes offline using synthetic fixtures under `tests/fixtures/`.
- [ ] No real candidate data, credentials, private URLs, or absolute home-directory paths added.
- [ ] Changes are scoped, documented, and accompanied by targeted unit tests.

## Reporting Security Issues

If you discover a vulnerability that could expose candidate credentials, PII, or allow unintended form submissions, please open a private GitHub Security Advisory on the repository rather than posting exploit details publicly.
