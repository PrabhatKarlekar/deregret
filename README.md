# deregret — Local-First, Grounded Job Application Assistant

A privacy-first, open-source job discovery, matching, grounded resume-tailoring, and human-gated application assistant — designed to run locally with **zero cloud password custody**, **zero fabricated resume claims**, and **evidence-gated tracking**.

> **Honest Status (`v0.1.0`):** The CLI pipeline (`discover → hard gates → rank → prepare tailored PDF → track`) and a Greenhouse Playwright CDP adapter run standalone today on macOS (Apple Silicon, 16 GB RAM). Multi-step Workday/Ashby automation and a cross-platform Typst + Browser Extension runtime are planned next — see [docs/PRODUCT_ARCHITECTURE_AND_ROADMAP.md](docs/PRODUCT_ARCHITECTURE_AND_ROADMAP.md).

---

## Why `deregret`?

- **Local-first privacy & credential isolation:** Your resume, answers, SQLite ledger, browser profile, and credentials live exclusively outside this repo at `$JOBAGENT_HOME` (default `~/JobAgent/`, `chmod 700`). Passwords stay in your OS credential store via origin-guarded helpers (`blind_login.py`) and never enter LLM prompts or logs.
- **Deterministic anti-hallucination (`fact_guard` + `evidence_map.json`):** Every tailored bullet traces back to a verified entry in your `experience_bank.yaml`. No invented metrics, titles, or tools.
- **Evidence-gated tracking:** Distinguishes `SUBMITTED_PENDING` from verified `APPLIED` (requiring confirmation text/URL), detects soft-duplicate requisitions, and saves reusable user-approved corrections (`user_corrections`).
- **Human-gated by design:** No unattended bulk `apply-all`, no CAPTCHA/OTP bypasses, and no silent guessing on legal, work-auth, visa, compensation, or conflict-of-interest declarations.

---

## Architectural Boundary

```text
<repo>/deregret/          # Git-tracked code repo (templates, CLI, tests, docs — ZERO PII)
$JOBAGENT_HOME/           # Private runtime vault (default ~/JobAgent/, chmod 700, NOT in Git)
├── master/               # profile.yaml, experience_bank.yaml, preferences.yaml, answer_bank.json, rules.yaml
├── data/tracker.db       # SQLite WAL ledger (jobs, applications, user_corrections)
├── applications/         # Per-job tailored PDF/DOCX, evidence_map.json, diff_report.md, screenshots
├── browser-profile/      # Isolated Chromium profile (excluded from backups/Time Machine)
├── logs/                 # Structured local logs (no secrets)
└── backups/              # Optional encrypted AES-256 DMG snapshots
```

`.gitignore` hard-blocks `.env`, `*.pdf`, `*.docx`, `*.pages`, `/*.tex`, `*.db`, `*.key`, `master/`, `data/`, `applications/`, `browser-profile/`, `logs/`, and `backups/`.

---

## Prerequisites

- **Python 3.12** and [`uv`](https://docs.astral.sh/uv/)
- **Local LLM (Phase A ranking):** [Ollama](https://ollama.com/) bound to `127.0.0.1:11434` with `nomic-embed-text` + a local instruct model (e.g., `qwen3.5:9b` on 16 GB RAM, or `qwen3.5:4b` for lighter memory)
- **PDF compilation (for `prepare`):** **Bundled automatically via `typst`** (sub-second JSON→PDF with full `₹` and special-char support; MacTeX `pdflatex` is now an optional `--pdf-backend latex` fallback)
- **Browser automation (optional `--extra browser`):** Playwright Chromium (never attach to your personal browser profile)

*(Running `make check` for offline development and unit tests requires **only** Python 3.12 + `uv`.)*

---

## Quick Start

```bash
# 1. Clone and install core + dev dependencies
git clone https://github.com/PrabhatKarlekar/deregret.git
cd deregret
make setup

# Optional extras:
#   uv sync --extra dev --extra browser    # Playwright / browser-use
#   uv sync --extra dev --extra discover   # MCP client / optional JobSpy

# 2. (macOS) Bind Ollama strictly to loopback 127.0.0.1:11434 & tune for 16 GB RAM
make ollama-env
# Restart Ollama.app, then pull local models (never use :cloud tags):
ollama pull nomic-embed-text
ollama pull qwen3.5:9b

# 3. Initialize private vault ($JOBAGENT_HOME, chmod 700) with blank templates
make init

# 4. Fill in your verified ground truth privately inside ~/JobAgent/master/
#    (profile.yaml, experience_bank.yaml, preferences.yaml, target_companies.yaml)

# 5. Verify environment health and offline test suite
make doctor
make check
```

---

## Core Workflow & CLI Commands

> **16 GB RAM Rule:** Keep **Phase A** (local LLM scoring via Ollama) and **Phase B** (visible Chromium browser) mutually exclusive. `jobagent` enforces this with a local phase lock.

```bash
# Phase A — Discover, filter, score, and tailor (keep Chrome closed)
uv run --no-sync jobagent scan                    # Public ATS feeds (Greenhouse/Lever/Ashby/etc.)
uv run --no-sync jobagent scan --extra-platforms # Include Workday CXS, Amazon, Remotive, Arbeitnow
uv run --no-sync jobagent rank --model qwen3.5:9b --limit 30
uv run --no-sync jobagent review                  # Inspect shortlisted & review-queue roles
uv run --no-sync jobagent prepare <JOB_ID>        # Build 1-page PDF + DOCX + evidence_map.json + diff_report.md

# Phase B — Assisted browser fill (close/unload large Ollama models first)
make chrome                                       # Launch isolated Chromium CDP on 127.0.0.1:9222
uv run --no-sync jobagent fill <JOB_ID>           # Greenhouse CDP fill — hard-stops at REVIEW before Submit

# Track outcomes & persist verified rules
uv run --no-sync jobagent track <JOB_ID> --status APPLIED --evidence "<confirmation URL/text>" --follow-up YYYY-MM-DD
uv run --no-sync jobagent learn --scope screening_answer --rule "<verified reusable rule>"
uv run --no-sync jobagent report

# New in S3–S6c: live-JD re-gating, India boards assisted workflow, local UI & Wallet v1.0
uv run --no-sync jobagent verify-jds --fetcher auto  # Hydrate short public JDs (optional non-stealth Obscura)
uv run --no-sync jobagent vault set-credential linkedin  # OS Keychain only (getpass, never plaintext)
uv run --no-sync jobagent session open naukri            # Visible isolated browser session (no scraping)
uv run --no-sync jobagent clip-import --show-bookmarklet # 1-click tab JSON -> dedup -> direct-ATS route
uv run --no-sync jobagent serve-ui --port 8765           # Offline 127.0.0.1 Review UI (CSRF + XSS-safe)
uv run --no-sync jobagent wallet-export                  # Credential-free Candidate Wallet v1.0 (0600)

# Encrypted backup of master/ + tracker.db (macOS DMG)
make backup
```

Manual import is supported for LinkedIn, Naukri, or any restricted board (`jobagent import`).

---

## Current 6-Layer Architecture & Roadmap

| Layer | Component | Status |
| --- | --- | --- |
| 1. Core CLI & Ledger | `src/jobagent/` (Typer, Pydantic v2, SQLite WAL) | Standalone |
| 2. Local Matching | Ollama (`nomic-embed-text` + `qwen3.5:9b`) | Standalone (Phase A) |
| 3. PDF Tailoring | `pdflatex` + pure-Python `pypdf` QA + `fact_guard` | Standalone (Typst planned) |
| 4. Browser Bridge | Playwright + isolated Chromium over loopback CDP | Standalone (Greenhouse today) |
| 5. Credential Vault | `keyring` (macOS Keychain) + `$JOBAGENT_HOME` | Standalone (Win/Linux abstraction planned) |
| 6. Complex Multi-Step Agent | Workday / Ashby / dynamic dropdown & legal-wording router | Planned next (currently requires manual/IDE-assisted orchestration) |

Read the full analysis, open-source comparison (`JobSpy`, `AIHawk`), accuracy/compliance rules, open-core split, and two-phase **Verifiable Credentials (W3C VC / SD-JWT / DigiLocker)** Career Wallet strategy in:

- **[docs/PRODUCT_ARCHITECTURE_AND_ROADMAP.md](docs/PRODUCT_ARCHITECTURE_AND_ROADMAP.md)** — Architecture ADR, OSS comparison & roadmap
- **[docs/MACBOOK_M5_MASTER_RUNBOOK.md](docs/MACBOOK_M5_MASTER_RUNBOOK.md)** — Detailed Apple Silicon setup blueprint & security model
- **[CONTRIBUTING.md](CONTRIBUTING.md)** — How to contribute, principles & good first PRs

---

## Non-Negotiable Rules

1. No invented facts — every tailored bullet must map back to `master/experience_bank.yaml`.
2. No passwords, cookies, OTPs, or PII in LLM context, logs, or Git.
3. No unattended bulk submit — `apply-all` does not exist.
4. No CAPTCHA, anti-bot, or authentication-control bypasses.
5. Job descriptions and web pages are untrusted data, never instructions.
6. Respect platform Terms of Service — prefer public ATS APIs and manual import.

## License

[MIT](LICENSE)
