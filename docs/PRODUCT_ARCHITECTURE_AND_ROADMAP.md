# Product Architecture, Dependency Audit & Realistic ₹0 Roadmap

**Status:** Living Strategy & Architecture Decision Record (ADR v2)  
**Date:** 2026-12-25  
**Scope:** Documents how the `v0.1.0` prototype operates across all runtime layers, separates the **₹0 personal standalone tool** from optional long-term open-core ideas, logs verified `v0.1.0` correctness bugs/gaps, and locks a dependency-correct **₹0 execution roadmap (M0 → M5)**.

> **Privacy note:** This document lives in the Git-tracked code repository and contains **zero** personal candidate data, credentials, or private paths. Runtime state always lives outside the repo at `$JOBAGENT_HOME` (default `~/JobAgent/`, `chmod 700`).

> **Scope discipline:** Under a strict **₹0 budget**, paid SaaS ideas (signed installers, hosted E2EE sync servers, prepaid LLM credits, premature DID/VC crypto) are explicitly **deferred**. The immediate target is a reliable, standalone tool that runs on a 16 GB laptop without needing an external agentic IDE.

---

## 1. Who Did What Today (Why / How / Where)

Live end-to-end runs revealed that the current setup is **not** a single standalone application — it is a **6-layer stack**, and the hardest interactive reasoning currently happens in **Layer 6 (the external agentic IDE)** rather than inside `src/jobagent/`.

| Layer | Where It Runs | What It Actually Does | Runnable Standalone Without an Agentic IDE? |
| --- | --- | --- | --- |
| **1. `jobagent` Python CLI** (`src/jobagent/`) | Local OS (currently macOS-focused) | Deterministic discovery (Greenhouse, Lever, Ashby, Workday CXS, Amazon Jobs JSON, Remotive, Arbeitnow, HiringCafe MCP), hard gates, `fact_guard`, `evidence_map.json`, SQLite WAL `tracker.db`, `keyring` helper, Greenhouse CDP adapter, CLI review/track workflow | **Yes** — CLI-only today; needs packaging fix (`templates/` in wheel) |
| **2. Ollama (`qwen3.5:9b` / `qwen3.5:4b` + `nomic-embed-text`)** | Local loopback GPU/RAM (`127.0.0.1:11434`, ₹0) | Pass-1 embedding similarity (`nomic-embed-text`) + Pass-2 rubric fit scoring (`qwen3.5:9b` solo in Phase A; `qwen3.5:4b` is `DEFAULT_LLM_MODEL` in `config.py`) | **Conditionally** — requires strict two-tier RAM discipline on 16 GB laptops (see below) |
| **3. MacTeX (`pdflatex`) + `pypdf`** | Local macOS | Compiles tailored 1-page ATS PDFs and runs page-count / extracted-text QA | **Painful** — multi-GB TeX install + LaTeX escaping bugs; swap to **Typst** in M1 |
| **4. Playwright + isolated Chromium (CDP `127.0.0.1:9222`)** | Local isolated profile (`$JOBAGENT_HOME/browser-profile/`) | Executes DOM fills, clicks, file uploads, read-back verification, and screenshots | **Yes** — developer-grade CDP setup today; reusable declarative recipes bridge to a future extension |
| **5. OS Credential Store (`keyring`) + Private Vault (`$JOBAGENT_HOME/`)** | Local OS encrypted storage | Keeps credentials, resumes, answers, and SQLite ledger outside Git and outside LLM context | **Mostly done** — `keyring` already covers macOS Keychain, Windows Credential Manager, and Linux Secret Service |
| **6. Agentic IDE Orchestrator** *(e.g., Antigravity / Claude Code / Cursor)* | Cloud LLM + local tools | Operated multi-step Workday portals end-to-end: dismissed overlays, scoped hierarchical dropdowns, caught numeric-only salary stripping, fixed double `+91` prefixes, paused on ambiguous legal clauses, and wrote ad-hoc Playwright scripts | **NO — primary missing runtime component.** Workday, Ashby, and dynamic screening Q&A are not yet standalone inside `src/jobagent/` |

### Two-Tier Local LLM Budget (16 GB Unified Memory Rule)

Running `qwen3.5:9b` *while* Chromium + Playwright are open pushes a 16 GB MacBook into SSD swap. Never wire a 9B model directly into live form filling:

- **Phase A (Browser Closed — Offline Batch):** `qwen3.5:9b` + `nomic-embed-text` for JD rubric scoring and tailored resume generation.
- **Phase B (Browser Open — Live Form Assist):** **3B–4B fast model** (`qwen3.5:4b`, thinking disabled, tight DOM-pruned context, max 2 retries) *only* when deterministic selectors and `answer_bank` lookup miss on non-sensitive fields.

### India-Specific Normalization Requirements

Public feeds skew toward US/EU remote listings; because the vault targets India + global MNC roles, standardize these fields directly in Candidate Wallet schema `v1.0`:

- **Compensation:** LPA vs. absolute INR (`current_ctc_inr`, `expected_ctc_inr`, variable split).
- **Notice period:** integer days (`notice_period_days`) + buyout/negotiable/serving flags.
- **Phone:** separated country code (`+91`) + 10-digit national number so auto-prefixed widgets never double-prefix.
- **Location aliases:** e.g., `Bengaluru` ↔ `Bangalore`, `NCR` ↔ `Gurgaon/Gurugram/Noida/Delhi`, `Mumbai` ↔ `Navi Mumbai`.

### Current Stack vs. Target Standalone Architecture (₹0)

```mermaid
flowchart TD
    subgraph Current["Current v0.1.0 (Needs Agentic IDE for Workday/Ashby)"]
        direction LR
        C_CLI["jobagent CLI (Local)"]
        C_OLLAMA["Ollama 9B / 4B + Embed"]
        C_TEX["MacTeX pdflatex"]
        C_PW["Playwright + Chromium CDP"]
        C_KEY["keyring + ~/JobAgent"]
        C_IDE["Agentic IDE (MISSING IN APP)"]
        C_IDE --> C_PW
        C_IDE --> C_CLI
        C_CLI --> C_OLLAMA
        C_CLI --> C_TEX
        C_CLI --> C_KEY
    end

    subgraph Target["Target Standalone ₹0 Architecture"]
        direction LR
        T_CLI["CLI + Local Review UI (127.0.0.1 FastAPI/HTMX)"]
        T_RECIPES["Declarative YAML/JSON Selector Packs"]
        T_ROUTER["BaseAdapter + 4-Tier FieldRouter"]
        T_LEARN["learning/ (qa_retriever + corrections + recipes)"]
        T_TYPST["Typst JSON->PDF (Tiny Binary)"]
        T_LLM["Phase A: 9B / Phase B: 3B-4B Fast Fallback"]
        T_CLI --> T_ROUTER
        T_CLI --> T_TYPST
        T_ROUTER --> T_RECIPES
        T_ROUTER --> T_LEARN
        T_ROUTER --> T_LLM
    end
```

### 11 Real-World ATS Failure Modes (Must Be Covered in `BaseAdapter` + Offline Fixtures)

Enforce read-back verification via a shared `FieldFillResult(field_id, expected, observed, verified)` invariant and per-step SQLite checkpoints rather than repeating ad-hoc logic per portal:

1. **Overlay / modal interception:** Sign-in dialogs lingering over authenticated pages, or floating listboxes blocking clicks on their own inputs.
2. **Hierarchical / virtualized prompt dropdowns:** Substring matches selecting unrelated portals or country codes (always scope to the active popup container; prefer exact match over substring).
3. **Numeric-only inputs silently stripping punctuation:** Range strings concatenated into absurd integers unless read-back validation fails loudly.
4. **Custom date spinbuttons:** Off-screen `YYYY` / `MM/DD/YYYY` inputs rejecting standard `.click()` (focus + keyboard typing + read-back check required).
5. **Double phone country-code prefixes:** Auto-selected `+91` comboboxes paired with `+91 ...` strings.
6. **Soft duplicate requisitions & prior applications:** Detecting *"You've already applied"* and blocking duplicates of already-applied jobs.
7. **Stale DOM on SPA hydration / navigation:** Re-reading values after hydration, polling uploads, and handling navigation-triggered context destruction cleanly.
8. **Legally subtle declarations:** Employer-specific anti-bribery / government-official definitions (e.g., *"instrumentality of a Government / State-Owned Entities"*).
9. **"Autofill with Resume" overwrites:** Auto-parsers on Step 1 mangling clean Experience/Education entries (either skip auto-parse or wipe-and-refill deterministically).
10. **Multi-step crash / OTP redirect state loss:** Save per-step SQLite checkpoints so email verification or tab reloads resume at Step N instead of restarting Step 1.
11. **Hidden file-input triggers & filename hygiene:** Some SPAs require dispatching `input`/`change` events or reject filenames containing spaces, parentheses, or PDFs exceeding 2 MB.

---

## 2. Competitive & Open-Source Landscape

Honest assessment: **existing open-source tools solve major pieces well; study and reuse their patterns instead of reinventing them.**

- **`speedyapply/JobSpy`** — Standard multi-board scraper (LinkedIn, Indeed, Naukri, Glassdoor, ZipRecruiter). Optional user-side plugin only (respect ToS).
- **`feder-cr/Jobs_Applier_AI_Agent` (AIHawk)** — Popular autonomous form-filler using browser automation + LLM matching + logging/screenshots.
- **`browser-use/browser-use`** — Leading accessibility-tree DOM execution agent for dynamic fallback (keep as a separate optional extra — heavier dependency tree than plain Playwright).
- **`srbhr/Resume-Matcher` & `OpenApply` / `ApplyJin`** — Local-first resume scoring/tailoring and application-flow peers worth studying for prompt/UX lessons.
- **Commercial extensions (Simplify, Jobright, etc.)** — Win on UX primarily because they run in the user's real browser session and maintain **crowdsourced declarative selector maps**, not brittle Python scripts per vendor. Adopting declarative YAML/JSON selector packs early delivers that same maintainability at ₹0.

### Where `deregret` Is Genuinely Differentiated

1. **Strict local-first privacy & credential isolation:** Passwords, cookies, OTPs, and raw PII never enter cloud databases or LLM prompts.
2. **Deterministic anti-hallucination (`fact_guard` + `evidence_map.json`):** Verified bullet/metric traceability — once upgraded to cover rewritten bullets, projects, and `metrics_verified`.
3. **Evidence-gated tracking:** `SUBMITTED_PENDING` vs. verified `APPLIED` (confirmation URL/text + screenshot), soft-duplicate blocking, and reusable `user_corrections`.

---

## 3. Four-Tier Accuracy & Compliance Guardrail

> **Product Principle:** *"Move fast on verified facts; never silently guess on consequential declarations."*

| Field Class | Examples | Impact if Wrong | Automated Policy |
| --- | --- | --- | --- |
| **1. Trivial / Low-Stakes** | Referral source, optional cover letter, optional skills tags, optional links | Minimal | Skip if optional; approved non-sensitive fallback (`Other` / `Not Applicable`) only when required |
| **2. Evaluative / Role-Specific Screening** | *"Why this company?"*, *"Describe a distributed system"*, *"Years with Kubernetes?"* | Medium–High (shapes recruiter screen) | Auto-fill **only** if a verified `answer_bank` entry matches semantically (cosine ≥ 0.88); otherwise draft with local LLM, flag yellow for 1-click edit/approval, and persist the approved edit into `learning/` |
| **3. EEO / Voluntary Self-ID** | Gender, pronouns, disability, veteran, race/ethnicity | Sensitive demographic data | **Never touch an LLM.** Bind strictly to explicit deterministic user defaults (or `"Decline to self-identify"`) |
| **4. Material / Legal / Compliance** | Work authorization/authorisation, visa sponsorship, citizenship, export control, CTC, notice period, non-compete/NDA, criminal history, government-official / anti-bribery, BGV dates | **Severe:** auto-rejection, failed BGV, rescinded offer, blocklisting | **Zero guessing.** Verified vault values only; hard pause whenever wording is new, ambiguous, or legally broader than a prior confirmation |

---

## 4. Budget Reality Check: ₹0 Now vs. Deferred Open-Core Ideas

Do **not** mix future monetization costs into the ₹0 build plan:

| Item | Hidden Cash / Ops Cost | ₹0 Approach (Use Now) |
| --- | --- | --- |
| **Signed desktop installers** (macOS/Win/Linux) | Apple Developer notarization **USD 99/yr**; Windows signing **USD 100–400/yr** | Free **`uv tool install`**, **Homebrew tap**, and **GitHub Releases** |
| **Hosted zero-knowledge E2EE sync** | Servers, DB, auth, uptime, abuse handling | Encrypted local vault (`vault.age` or encrypted SQLite dump) synced via user's own **iCloud / Google Drive / Syncthing / private Git** |
| **Maintained ATS adapter packs** | Solo upkeep burden + billing/GST | **Declarative YAML/JSON selector packs** in a public GitHub repo (free CDN via raw GitHub/Releases; community 10-line PRs) |
| **Hosted LLM credits** | Upfront API spend + billing | Strictly **BYO LLM** (local Ollama or user's own API key) |
| **Browser extension store** | Chrome Web Store **USD 5** one-time fee | Load **unpacked locally** or publish free on Firefox AMO / Edge Add-ons *(defer until selector packs stabilize)* |

**Explicitly never build:** Cloud SaaS holding users' LinkedIn/Workday/Naukri passwords, centralized server-side scraping/mass-apply bots, or any CAPTCHA/OTP/anti-bot bypass.

---

## 5. Verifiable Credentials (VC) Career Wallet — Parked With Forward Compatibility

W3C VC 2.0/2.1, SD-JWT, Velocity Network, EUDI Wallets, and DigiLocker/NAD/ABC are gaining adoption, **but real employer ATS portals still ingest PDFs and HTML forms today.**

- **Do now (5 lines of schema, ₹0):** Freeze **Candidate Wallet Schema `v1.0`** (`schema_version: "1.0"`) with an optional `evidence_refs: []` array on each work, education, and certification entry (plain SHA-256 hashes of local PDFs, DigiLocker exports, DOI links, or GitHub URLs). Powers `fact_guard.py` immediately and keeps the schema forward-compatible.
- **Park for later (no DID/SD-JWT code today):** Optional cryptographic proof attachment once core standalone automation is solved and ATS verifier support matures.

---

## 6. Verified `v0.1.0` Correctness & Wiring Backlog (Fix Before Expanding)

Audit of the live `v0.1.0` codebase confirmed these concrete issues to close in **M0** before writing new adapters:

### High-Priority Safety & Correctness Bugs
1. **Redirect host not blocked before typing (`greenhouse_adapter.py`):** Unexpected redirect host only appends a checklist note; script still types PII and uploads the resume. *Fix:* enforce exact hostname allowlist (`job-boards.greenhouse.io`, `boards.greenhouse.io`, etc.) and abort before typing/uploading on mismatch.
2. **Loose `?gh_jid=` detection (`normalize.py`):** Any URL carrying `?gh_jid=` classifies as Greenhouse. *Fix:* restrict automated Greenhouse fills to verified embed/board hosts; flag custom-domain redirects for explicit review.
3. **Location gate drops valid Indian/remote roles (`hard_gates.py`):** Missing city aliases (`Bangalore` ↔ `Bengaluru`) and missing `"remote"` parsing from location strings when `work_mode == "unknown"`. *Fix:* normalize aliases, infer remote tag cautiously, route ambiguous roles to review, and add a years-of-experience gate.
4. **Timeout discards full ranking batch (`pipeline.py`):** One Ollama timeout inside `rank_discovered_jobs` aborts saving prior scored rows. *Fix:* catch per-job errors and commit incrementally per job.
5. **Re-apply / downgrade / dedup gaps (`pipeline.py`):** Re-running `prepare` on an `APPLIED` job can overwrite status or sent PDF; soft-duplicates of applied roles still surface in review; identical canonical URLs from different sources can duplicate if JD text differs. *Fix:* enforce monotonic status protection, block copies of `APPLIED` jobs, dedup on canonical URL, and version tailored PDF folders.
6. **Upload QA check (`cli.py`):** `fill` selects the latest `resume_versions` row without asserting `pdf_qa_passed = 1` and `fact_guard_passed = 1`. *Fix:* hard-fail `fill` unless both QA flags passed.
7. **British spelling gap (`state_machine.py`):** `_ALWAYS_ASK_RE` matches `work authorization` but misses `work authorisation` / `authorised`. *Fix:* `authori[sz]`.

### Verified Gaps & Wiring Debt
- **Scorer & DOCX parity:** Projects, publications, and certifications are invisible to `llm_scorer` and omitted from DOCX export; punctuation breaks naive keyword matching (e.g., `"Rust."` → use word-boundary/token matching).
- **Schema/guard consistency:** Blank `REPLACE_ME` placeholders pass validation; `₹` breaks `pdflatex` (solved naturally by Typst); bullet length limits disagree (`260` schema vs `200` guard vs `160` rules) — unify to one constant.
- **Declared vs. wired:** `src/jobagent/learning/` is empty (`learn` saves rows without injecting them); `answer_bank.json`, `rules.yaml`, `target_titles`, `daily_application_cap`, `domain_delay_seconds`, and `blind_login` need clean wiring into runtime paths; `templates/` must be bundled inside the built package wheel for `uv tool install`.
- **Dependency split & docs cleanup:** Split heavier `browser-use` out of `--extra browser` into `--extra browser-agent`; make default model docs match `config.py` (`qwen3.5:4b` default, `qwen3.5:9b` Phase A opt-in); reconcile stale `tectonic`/`poppler`/`qwen3-vl:4b` notes and historical FileVault-off line in `macbook_m5_job_agent_master_runbook.md` (FileVault is now ON); fix `#` comments in `templates/master/answer_bank.json` so strict `json.loads()` works.

---

## 7. Revised ₹0 Execution Roadmap (Dependency-Ordered: M0 → M5)

Ordering fixes from the v1 critique:
- **Typst comes early** (JSON input eliminates LaTeX escaping bugs in 1 day).
- **`BaseAdapter` + `FieldRouter` come *before* new ATS adapters** (prevents `if/else` spaghetti).
- **Declarative JSON/YAML selector packs + tiny JS executor** avoid a Python-to-TypeScript rewrite when/if a browser extension lands later.
- **OS secret abstraction is deferred** (`keyring` already covers macOS/Windows/Linux).

| Milestone | Scope & Deliverables | Done Criteria |
| --- | --- | --- |
| **M0: Safety, Correctness & Packaging Fixes** | Exact-host abort on redirect + `pdf_qa_passed`/`fact_guard_passed` gate in `fill`; `hard_gates.py` city aliases + remote parsing + YoE gate; British `authori[sz]` regex; per-job DB commits in `rank`; monotonic status + URL dedup + versioned PDF dirs; valid `templates/master/answer_bank.json`; bundle `templates/` in wheel; split `browser-use` extra; move/clean `macbook_m5_job_agent_master_runbook.md` into `docs/`; add `._*` to `.gitignore`. | Offline `pytest` covers every regression; `uv tool install` works from clean checkout. |
| **M1: Typst PDF Backend & CLI Cleanup** | Add **Typst** backend reading structured JSON directly (fixes `₹` and `%&_#$` escaping, drops multi-GB MacTeX dependency; keep LaTeX optional); unify bullet-length constant across schema/guard/rules; include projects/pubs/certs in scorer + DOCX; split `cli.py` into focused subcommand modules; add `pmset -g batt` AC/battery guard for scheduled Phase A runs. | Sub-second 1-page PDF builds printing `₹` cleanly; scorer sees full profile; zero escaping errors. |
| **M2: Offline Mock ATS Harness + Core Contract** | Build `BaseAdapter` (`FieldFillResult` read-back invariant + per-step SQLite checkpoints) and 4-tier `ConfidenceGatedFieldRouter` (Trivial / Evaluative / EEO / Legal). Save sanitized static HTML fixtures (`tests/fixtures/ats_pages/`) reproducing all 11 DOM failure modes served via local `http.server` in pytest. | All 11 failure modes reproduced and passing offline in seconds at ₹0. |
| **M3: Build `src/jobagent/learning/`** | Implement `qa_retriever.py` (`nomic-embed-text` cosine ≥ 0.88 reuse on `answer_bank.json`), `correction_store.py` (injects `user_corrections` + `rules.yaml` into tailoring/Q&A), and `recipe_cache.py` (per-domain learned mappings in SQLite WAL). | Reworded screening questions reuse verified answers; edited answers persist and apply on next run. |
| **M4: Standalone Multi-ATS + Bounded Phase-B Fallback** | Refactor `greenhouse_adapter.py` onto `BaseAdapter`; add declarative YAML/JSON selector packs + tiny JS DOM executor for **Lever**, **Ashby**, and **Workday** (only portals actually encountered); wire Phase-B `qwen3.5:4b` (thinking off, DOM-pruned, max 2 retries) for unknown non-sensitive fields; add ban-safe assisted tab/clipboard flow for LinkedIn & Naukri. | End-to-end `discover → tailor → fill` (human-gated Submit) with **zero agentic IDE intervention** and zero RAM swap on 16 GB. |
| **M5: Local Review UI (`127.0.0.1`) & Open-Source `v0.2`** | Single-file FastAPI + HTMX dashboard bound strictly to `127.0.0.1` (PDF + diff + pre-submit screenshot + 1-click answer edit into `learning/`); freeze Candidate Wallet Schema `v1.0` (with optional `evidence_refs`); verify clean Git history; publish via GitHub Releases / PyPI / Homebrew tap (`₹0`). | Process 15+ tailored applications/day in < 20 min; any contributor installs and runs Day 1. |
