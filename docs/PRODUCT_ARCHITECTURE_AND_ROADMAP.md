# Product Architecture, Dependency Audit & Realistic ₹0 Roadmap

**Status:** Living Strategy & Architecture Decision Record (ADR v3)  
**Date:** 2026-12-27  
**Scope:** Documents how the prototype operates across all runtime layers (incorporating lessons from **63 verified live applications** across Greenhouse, Ashby, Lever, Amazon, and 7 Workday tenants), evaluates **`h4ckf0r0day/obscura`** as an optional Phase-A engine, separates the **₹0 personal standalone tool** from deferred open-core ideas, logs remaining `v0.1.x` gaps, and locks a dependency-correct **₹0 execution roadmap (M0 → M5)**.

> **Privacy note:** This document lives in the Git-tracked code repository and contains **zero** personal candidate data, credentials, or private paths. Runtime state always lives outside the repo at `$JOBAGENT_HOME` (default `~/JobAgent/`, `chmod 700`).

> **Scope & compliance discipline:** Under a strict **₹0 budget**, paid SaaS ideas (signed installers, hosted E2EE sync servers, prepaid LLM credits, premature DID/VC crypto) remain **deferred**. All tooling uses standard, non-stealth, ToS-respectful paths — **never** CAPTCHA/OTP bypasses, stealth fingerprint evasion, or scraping gated job boards.

---

## 1. Who Did What (Why / How / Where) — Updated After 63 Live Runs

Live end-to-end runs confirmed that the setup is a **6-layer stack** (soon **7** with optional Phase-A **`Obscura`**), and the main missing piece inside `src/jobagent/` is still **Layer 6** — though those 63 live runs proved **~90% of Layer 6 is deterministic rules + growing local memory**, *not* a giant LLM on every click.

| Layer | Where It Runs | What It Actually Does | Runnable Standalone Without an Agentic IDE? |
| --- | --- | --- | --- |
| **1. `jobagent` Python CLI** (`src/jobagent/`) | Local OS (macOS reference) | Deterministic discovery (Greenhouse, Lever, Ashby, Workday CXS, Amazon Jobs JSON, Remotive, Arbeitnow, HiringCafe MCP), strict location/remote/YoE/intern gates + `sweep-gates`, `fact_guard`, `evidence_map.json`, SQLite WAL `tracker.db`, `keyring` helper, Greenhouse CDP adapter, CLI review/track workflow | **Yes** — CLI-only today; still needs `templates/` bundled in wheel |
| **2. Ollama (`qwen3.5:9b` / `qwen3.5:4b` + `nomic-embed-text`)** | Local loopback GPU/RAM (`127.0.0.1:11434`, ₹0) | Contiguous Pass-1 embeddings (`nomic-embed-text`) + Pass-2 rubric scoring (`qwen3.5:9b` solo in Phase A with cooldown; `qwen3.5:4b` default in `config.py`) | **Conditionally** — requires strict two-tier RAM discipline on 16 GB laptops |
| **3. MacTeX (`pdflatex`) + `pypdf`** | Local macOS | Compiles tailored 1-page ATS PDFs and checks page count / extracted text QA | **Painful** — multi-GB TeX install + LaTeX escaping bugs; swap to **Typst** in M1 |
| **4. Playwright + isolated Chromium (CDP `127.0.0.1:9222`)** | Local isolated profile (`$JOBAGENT_HOME/browser-profile/`) | **Phase B:** Executes visible DOM fills, clicks, file uploads, read-back checks, screenshots, and human handoffs (OTP/CAPTCHA/Review/Submit) | **Yes** — developer-grade CDP setup today; reusable declarative recipes bridge to a future extension |
| **5. `Obscura` *(Proposed Optional, Standard Non-Stealth)*** (`h4ckf0r0day/obscura`, Apache-2.0) | Local Rust+V8 binary (macOS `aarch64` available; ₹0) | **Phase A only:** Lightweight headless JS rendering (`fetch` / CDP / MCP) to hydrate full live JDs for YoE re-gating and scan JS-only public career pages without launching Chromium | **Yes (optional binary)** — zero hard dependency; falls back cleanly to `httpx` / Playwright |
| **6. OS Credential Store (`keyring`) + Private Vault (`$JOBAGENT_HOME/`)** | Local OS encrypted storage | Keeps credentials, resumes, answers, corrections, and SQLite ledger outside Git and outside LLM context | **Mostly done** — `keyring` covers macOS Keychain, Windows Credential Manager, and Linux Secret Service |
| **7. Agentic IDE Orchestrator** *(e.g., Antigravity / Claude Code / Cursor)* | Cloud LLM + local tools | Operated multi-step Workday, Ashby, Lever, and Amazon flows, diagnosed live DOM failures, and wrote reusable batch scripts | **NO — primary missing runtime component.** Proven rules from Workday/Ashby/Amazon must migrate into `src/jobagent/apply/` (M2–M4) |

### Two-Tier Local Memory Budget (16 GB Unified Memory Rule)

Running `qwen3.5:9b` *while* full Chromium + Playwright are open pushes a 16 GB laptop into SSD swap. Keep Phase A and Phase B strictly separated:

- **Phase A (Full Browser Closed — Offline Batch):** `qwen3.5:9b` + `nomic-embed-text` (via `scripts/run_phase_a.sh`, AC-power guarded) for JD rubric scoring and tailored resume builds — plus optional lightweight **`Obscura` (non-stealth)** for read-only live-JD hydration (low hundreds of MBs, vastly lighter than Chromium).
- **Phase B (Visible Browser Open — Live Assisted Apply):** **3B–4B fast model** (`qwen3.5:4b`, thinking disabled, tight DOM-pruned context, max 2 retries) *only* when deterministic selectors and `answer_bank` lookup miss on non-sensitive fields.

### India-Specific Normalization & Discovery Reality

Across **9,753** ingested public postings, only **~0.7% (~71 roles)** passed strict India non-remote + YoE ≤ 5 + rubric gates — US/EU-skewed Greenhouse/Ashby/Lever feeds miss much of Indian mid-level hiring. Standardize these fields directly in Candidate Wallet schema `v1.0` and prioritize India-first discovery in M4:

- **Compensation:** LPA vs. absolute INR (`current_ctc_inr`, `expected_ctc_inr`, variable split).
- **Notice period:** integer days (`notice_period_days`) + buyout/negotiable/serving flags.
- **Phone:** separated country code (`+91`) + 10-digit national number so auto-prefixed widgets never double-prefix.
- **Location & diacritics:** `Bengaluru` ↔ `Bangalore`, `NCR` ↔ `Gurgaon/Gurugram/Noida/Delhi`, `Mumbai` ↔ `Navi Mumbai`, plus **NFKD accent-folding** for dropdown options (e.g., `Mahārāshtra` → `Maharashtra`).

### Current Stack vs. Target Standalone Architecture (₹0)

```mermaid
flowchart TD
    subgraph Current["Current v0.1.x (M0 Complete; Workday Logic Still in Batch Scripts)"]
        direction LR
        C_CLI["jobagent CLI (Local)"]
        C_OLLAMA["Ollama 9B / 4B + Embed"]
        C_TEX["MacTeX pdflatex"]
        C_PW["Playwright + Chromium CDP"]
        C_KEY["keyring + Vault"]
        C_IDE["Agentic IDE + Batch Scripts"]
        C_IDE --> C_PW
        C_IDE --> C_CLI
        C_CLI --> C_OLLAMA
        C_CLI --> C_TEX
        C_CLI --> C_KEY
    end

    subgraph Target["Target Standalone ₹0 Architecture (Phase A / Phase B Split)"]
        direction LR
        T_CLI["CLI + Local Review UI (127.0.0.1 FastAPI/HTMX)"]
        T_OBS["Optional Obscura (Non-Stealth Phase A Fetch/Re-Gate)"]
        T_RECIPES["Declarative YAML/JSON Selector Packs"]
        T_ROUTER["BaseAdapter + Precedence-Ordered FieldRouter"]
        T_LEARN["learning/ (qa_retriever + corrections + recipes)"]
        T_TYPST["Typst JSON to PDF (Tiny Binary)"]
        T_PW["Visible Chromium CDP (or Unpacked Extension)"]
        T_LLM["Phase A: 9B / Phase B: 3B-4B Fast Fallback"]
        T_CLI --> T_OBS
        T_CLI --> T_ROUTER
        T_CLI --> T_TYPST
        T_ROUTER --> T_RECIPES
        T_ROUTER --> T_LEARN
        T_ROUTER --> T_LLM
        T_ROUTER --> T_PW
    end
```

### 20 Real-World ATS Failure Modes (Must Be Covered in `BaseAdapter` + Offline Fixtures)

Enforce read-back verification via a shared `FieldFillResult(field_id, expected, observed, verified)` invariant and per-step SQLite checkpoints rather than repeating ad-hoc logic per portal:

#### Original 11 Failure Modes
1. **Overlay / modal interception:** Sign-in dialogs lingering over authenticated pages, or floating listboxes blocking clicks on their own inputs.
2. **Hierarchical / virtualized prompt dropdowns:** Substring matches selecting unrelated portals or country codes (always scope to the active popup container; prefer exact match over substring).
3. **Numeric-only inputs silently stripping punctuation:** Range strings concatenated into absurd integers unless read-back validation fails loudly.
4. **Custom date spinbuttons:** Off-screen `YYYY` / `MM/DD/YYYY` inputs rejecting standard `.click()` (JS focus + keyboard typing + `Tab` + read-back check required).
5. **Double phone country-code prefixes:** Auto-selected `+91` comboboxes paired with `+91 ...` strings.
6. **Soft duplicate requisitions & prior applications:** Detecting *"You've already applied"* and blocking duplicates of already-applied jobs.
7. **Stale DOM on SPA hydration / navigation:** Waiting out loading spinners, polling uploads, and handling navigation-triggered context destruction cleanly.
8. **Legally subtle declarations:** Employer-specific anti-bribery / government-official definitions (e.g., *"instrumentality of a Government / State-Owned Entities"*).
9. **"Autofill with Resume" overwrites:** Auto-parsers on Step 1 mangling clean Experience/Education entries (skip auto-parse or upload strictly to the resume field).
10. **Multi-step crash / OTP redirect state loss:** Save per-step SQLite checkpoints so email verification or tab reloads resume at Step N instead of restarting Step 1.
11. **Hidden file-input triggers & filename hygiene:** Some SPAs require dispatching `input`/`change` events, hide `#resume` after upload, or reject spaces/parentheses or PDFs > 2 MB.

#### 9 Newly Proven Failure Modes (From 63 Live Runs)
12. **Summary-page heading collision (caused a 72-click Workday loop):** `Review` renders all prior `<h3>` section titles on one page. `progressBarActiveStep` must outrank `h1/h2/h3`, and `review` must match *before* `my_information`.
13. **Silent retry loops on plain-text errors:** Workday renders `"Errors Found"` in plain text (not `[role="alert"]`). Require `step_after != step_before` + `visited_steps` + full-body `"errors found"` check so retry loops are structurally impossible.
14. **Rule-precedence substring collisions:** Generic positive rules hijack specific negative questions (e.g., *"need sponsor for work authorization"* matching `work authorization → Yes` instead of `sponsorship → No`; *"current annual variable pay"* matching `current → <fixed_ctc>` instead of `variable → 0`). **Fix:** evaluate *specific/negative* intents strictly before *generic/positive* intents + log pre-submit summary.
15. **Hidden CAPTCHA iframe false positives:** Ashby mounts a `733×150` reCAPTCHA `bframe` with `visibility: hidden`. Check `getComputedStyle` (`visibility !== 'hidden'`, `display !== 'none'`, `opacity > 0.1`) before pausing for a human.
16. **Click-interceptor `click_filter` overlays:** Workday places `div[data-automation-id="click_filter"]` over `Create Account` — `.click(force=True)` silently fails while a real bounding-box center click succeeds.
17. **Unicode diacritics in option lists:** Indian state dropdowns may list `Mahārāshtra` instead of ASCII `Maharashtra`. Apply NFKD accent-folding when matching options.
18. **Tenant label quirks, multi-part steps & stale React dates:** Abbreviated labels (`Pers Mobile`), non-boolean choices (`Opt-In` / `Opt-Out`), `Local Given Name(s)` shadowing `First Name*`, multi-step `Application Questions 1 of 2` / `2 of 2` sharing headings, stale React date pickers needing a reset (`25 → 26`) to emit `onChange`, and **scheduled Workday maintenance windows** (requires a `PORTAL_MAINTENANCE` retry state).
19. **Honeypot inputs:** Hidden/labeled traps such as *"Enter website. This input is for robots only"* must be explicitly skipped.
20. **Summary-feed vs. live-JD YoE mismatch:** Feed endpoints sometimes return 1-line JDs while the live posting specifies `5+`, `7–9`, or `10+ yrs`. Re-run `hard_gates` on the **hydrated live JD** (ideal Phase-A **`Obscura`** task) before opening Phase B.

---

## 2. Engine Evaluation: `h4ckf0r0day/obscura` (Apache-2.0)

**What it is:** An independent, open-source (**Apache-2.0**) headless browser engine written in **Rust** embedding Google's **V8** JS engine. Exposes a **Chrome DevTools Protocol (CDP)** WebSocket endpoint (works with Playwright/Puppeteer), a **CLI** (`obscura fetch`, `obscura scrape`), and a built-in **MCP server** (stdio/HTTP) exposing browser tools (`browser_navigate`, `browser_snapshot`, `browser_click`, `browser_fill`, `browser_evaluate`). Native prebuilt macOS Apple Silicon (`aarch64`) binaries are published on GitHub Releases alongside Docker images.

### Runtime Comparison: `httpx` vs. `Obscura` vs. Real Chromium / Extension

| Dimension | `httpx` / JSON APIs | **`Obscura` (Standard, Non-Stealth)** | Isolated Playwright Chromium / Unpacked Extension |
| --- | --- | --- | --- |
| **Memory Footprint (16 GB M5)** | ~20–50 MB | **Low hundreds of MBs** (fits beside `qwen3.5:9b`) | **1–3+ GB** (Phase B only; browser solo) |
| **JS-Rendered SPAs** | No | **Yes (V8)** | **Yes (Full Blink + V8)** |
| **Visible UI for OTP / CAPTCHA / Review** | No | **No (headless-only)** | **Yes** |
| **Complex Authenticated Flows (Workday 6-step)** | No | **Not recommended** (feature parity gaps vs. Chrome, iframe/state edge cases, strict opt-in file uploads) | **Yes (proven across 63 live runs)** |
| **Best Role in `deregret`** | Primary ATS feeds (GH, Lever, Ashby, Workday CXS, Amazon JSON) | **Optional Phase-A live-JD hydration, YoE re-gating & JS-only public career pages** | **Phase-B human-gated `fill` + visual proof + Review** |

### Strict Adoption Rules for `Obscura` in `deregret`

**Approved Uses (Optional, Phase A Only):**
1. **Live-JD Hydration & YoE Re-Gating (`verify_live_jd`):** After Pass-0/Pass-1 narrows candidates, fetch JS-rendered public posting pages via `obscura fetch --dump text` (or `connect_over_cdp` on loopback) to extract full live descriptions and re-run `hard_gates` (`max_required_years_exp`, dealbreakers) *before* spending 9B scoring calls, resume builds, or Phase-B browser time.
2. **Optional Discovery Backend for Public JS-Only Career Pages:** Extend `src/jobagent/discover/` with an opt-in adapter for public company career portals that lack clean JSON APIs, using polite `domain_delay_seconds` rate limits.
3. **Optional MCP / Smoke-Test Helper:** Local loopback inspection of public posting DOMs for building offline `tests/fixtures/ats_pages/` snapshots without opening Chromium.

**Explicit Non-Goals & Exclusions (Never Enable):**
- **NO `--features stealth` / TLS mimicry / fingerprint spoofing builds:** `deregret` does not use stealth or anti-bot evasion builds. Use standard, non-stealth release binaries only.
- **NO Phase-B authenticated applications:** Do not route Workday/Amazon/Lever/Greenhouse form filling, credential entry, file uploads, OTPs, or CAPTCHAs through Obscura. Early versions lack 100% Chrome parity on complex widgets, persistent cookie state, and iframe reads, and offer no visible UI for human handoffs.
- **NO scraping gated/ToS-restricted boards** (LinkedIn, Naukri, Indeed) — use the ban-safe 1-click clipper into `jobagent import` instead.
- **NO hard dependency:** Check `shutil.which("obscura")` optionally in `jobagent doctor` (`SKIP` / `INFO` when absent) and fall back cleanly to `httpx` or Playwright. No Docker requirement.

### Integration Contract (Small, Clean, Zero Lock-In)
- **Single thin adapter:** `src/jobagent/discover/obscura_fetcher.py` exposing `fetch_rendered_text(url, timeout_s=20) -> str | None` behind a `JSFetcher` protocol (so `obscura` CLI, loopback `connect_over_cdp`, or Playwright remain swappable in 1 line).
- **Security invariants:** Allow `https://` only, block private/loopback/link-local targets (SSRF guard), enforce timeout + max response bytes, strip scripts/styles before passing text into `llm_scorer` inside `<untrusted_job_data>...</untrusted_job_data>`.
- **Opt-in flag:** `jobagent scan --js-fetcher obscura` / `jobagent verify-jds --fetcher obscura` (never enabled silently on every run).

---

## 3. Competitive & Open-Source Landscape

Existing open-source tools solve major pieces well — study and reuse their patterns instead of reinventing them:

- **`h4ckf0r0day/obscura`** *(Apache-2.0)* — Lightweight Rust+V8 headless browser with CDP + CLI + MCP server; ideal optional **Phase-A** renderer (see Section 2).
- **`speedyapply/JobSpy`** — Standard multi-board scraper (LinkedIn, Indeed, Naukri, Glassdoor, ZipRecruiter). Optional user-side plugin only (respect ToS).
- **`feder-cr/Jobs_Applier_AI_Agent` (AIHawk)** — Popular autonomous form-filler using browser automation + LLM matching + logging/screenshots.
- **`browser-use/browser-use`** — Leading accessibility-tree DOM execution agent for dynamic fallback (kept as separate optional `--extra browser-agent` dependency).
- **`srbhr/Resume-Matcher` & `OpenApply` / `ApplyJin`** — Local-first resume scoring/tailoring and application-flow peers.
- **Commercial extensions (Simplify, Jobright, etc.)** — Win on UX because they run inside the user's **real logged-in browser** and maintain **declarative selector maps**, not brittle scripts per vendor.

### Where `deregret` Is Genuinely Differentiated
1. **Strict local-first privacy & credential isolation:** Passwords, cookies, OTPs, and raw PII never enter cloud databases or LLM prompts.
2. **Deterministic anti-hallucination (`fact_guard` + `evidence_map.json`):** Verified bullet/metric traceability.
3. **Compound learning loop:** *Ask once → save into `answer_bank.json` / `user_corrections` → apply deterministically on future portals* (proven across 7 Workday tenants).
4. **Evidence-gated tracking:** `SUBMITTED_PENDING` vs. verified `APPLIED` (live confirmation URL/text + screenshot), soft-duplicate blocking, and post-apply callback analytics.

---

## 4. Four-Tier Accuracy & Compliance Guardrail

> **Product Principle:** *"Move fast on verified facts; never silently guess on consequential declarations."*

| Field Class | Examples | Impact if Wrong | Automated Policy |
| --- | --- | --- | --- |
| **1. Trivial / Low-Stakes** | Referral source, optional cover letter, optional skills tags, optional links, comms channel (`Email`) | Minimal | Skip if optional; approved non-sensitive fallback (`Other` / `Not Applicable`) only when required |
| **2. Evaluative / Role-Specific Screening** | *"Why this company?"*, *"Describe a distributed system"*, *"Years with Kubernetes?"* | Medium–High (shapes recruiter screen) | Auto-fill **only** if a verified `answer_bank` entry matches semantically (cosine ≥ 0.88); otherwise draft with local LLM, flag yellow for 1-click approval, and persist the approved edit into `learning/` |
| **3. EEO / Voluntary Self-ID** | Gender, pronouns, disability, veteran, race/ethnicity, marital status | Sensitive demographic data | **Never touch an LLM.** Bind strictly to explicit deterministic user defaults (or `"Decline to self-identify"`) |
| **4. Material / Legal / Compliance** | Work authori[sz]ation, visa sponsorship, citizenship, export control, CTC/variable, notice period, non-compete/NDA, IP rights, government-official / anti-bribery, city of birth, BGV dates | **Severe:** auto-rejection, failed BGV, rescinded offer, blocklisting | **Zero guessing.** Verified vault values only; hard pause whenever wording is new, ambiguous, or legally broader than a prior confirmation |

---

## 5. Budget Reality Check: ₹0 Now vs. Deferred Open-Core Ideas

| Item | Hidden Cash / Ops Cost | ₹0 Approach (Use Now) |
| --- | --- | --- |
| **Signed desktop installers** | Apple notarization **USD 99/yr**; Windows signing **USD 100–400/yr** | Free **`uv tool install`**, **Homebrew tap**, and **GitHub Releases** |
| **Hosted zero-knowledge E2EE sync** | Servers, DB, auth, uptime, abuse handling | Encrypted local vault (`vault.age` or encrypted SQLite dump) synced via user's own **iCloud / Google Drive / Syncthing / private Git** |
| **Maintained ATS adapter packs** | Solo upkeep + billing/GST | **Declarative YAML/JSON selector packs** in a public GitHub repo (community 10-line PRs) |
| **Hosted LLM credits** | Upfront API spend + billing | Strictly **BYO LLM** (local Ollama or user's own API key) |
| **Browser extension store** | Chrome Web Store **USD 5** one-time fee | Load **unpacked locally** or publish free on Firefox AMO / Edge Add-ons |

**Explicitly never build:** Cloud SaaS holding users' LinkedIn/Workday/Naukri passwords, centralized server-side scraping/mass-apply bots, stealth/anti-bot evasion tooling, or any CAPTCHA/OTP bypass.

---

## 6. Verifiable Credentials (VC) Career Wallet — Parked With Forward Compatibility

W3C VC 2.0/2.1, SD-JWT, Velocity Network, EUDI Wallets, and DigiLocker/NAD/ABC are gaining adoption, **but real employer ATS portals still ingest PDFs and HTML forms today.**

- **Do now (5 lines of schema, ₹0):** Freeze **Candidate Wallet Schema `v1.0`** (`schema_version: "1.0"`) with an optional `evidence_refs: []` array on each work, education, and certification entry (SHA-256 hashes of local PDFs, DigiLocker exports, DOI links, or GitHub URLs).
- **Park for later (no DID/SD-JWT code today):** Optional cryptographic proof attachment once standalone automation and callback tracking mature.

---

## 7. Completed vs. Open `v0.1.x` Correctness & Wiring Backlog

### Completed in M0 / Early M1 (`cedc124`, `c9fed8d`, `678ea4b`, `72bc1bc` — `40/40 pytest`)
- [x] Exact-host redirect abort (`greenhouse_adapter.py`) & strict `?gh_jid=` allowlist (`normalize.py`).
- [x] British spelling `authori[sz]` in `state_machine.py`.
- [x] City aliases (`Bengaluru`↔`Bangalore`, etc.), strict remote scoping, `exclude_remote_roles`, `allow_unknown_visa_fallback`, YoE cap & intern gates (`hard_gates.py`).
- [x] Offline `jobagent sweep-gates` CLI command (`pipeline.py`, `cli.py`).
- [x] Two-pass contiguous embeddings → 9B rubric ranking with `--cooldown`, per-job DB commits, monotonic status protection, canonical URL dedup, and `v2/` versioned PDFs.
- [x] `fill` QA gate asserting `fact_guard_passed = 1` and `pdf_qa_passed = 1`.
- [x] Projects, publications, and certifications wired into `llm_scorer` and DOCX export.
- [x] Valid strict JSON `templates/master/answer_bank.json`; `browser-use` split into `--extra browser-agent`.
- [x] Reusable `scripts/run_phase_a.sh` (AC-power + Chromium-closed guards + `trap` model unload) — *pending commit*.

### Still Open Before Scaling Open-Source Release
- Bundle `templates/` inside the built package wheel for `uv tool install`.
- Unify bullet-length constants (`260` schema vs `200` guard vs `160` rules) and add `REPLACE_ME` placeholder validator.
- Punctuation-safe keyword matching (`"Rust."` → word-boundary tokens).
- Swap `pdflatex` → **Typst** (fixes `₹` and `%&_#$` escaping, drops multi-GB MacTeX).
- Split `cli.py` into focused subcommand modules; reconcile/move `macbook_m5_job_agent_master_runbook.md` into `docs/`.
- Wire `src/jobagent/learning/` (`answer_bank.json`, `user_corrections`, `rules.yaml`), `target_titles`, `daily_application_cap`, `domain_delay_seconds`, and `blind_login`.

---

## 8. Revised ₹0 Execution Roadmap (Dependency-Ordered: M0 → M5)

| Milestone | Scope & Deliverables | Done Criteria |
| --- | --- | --- |
| **M0: Safety, Correctness & Hardening** *(~90% Done)* | All completed items listed in Section 7; remaining wheel `templates/` bundling and `scripts/run_phase_a.sh` commit. | `uv tool install` works from clean checkout; `pytest` stays green. |
| **M1: Typst PDF Backend & CLI Cleanup** | Add **Typst** JSON→PDF backend (`₹` + zero escaping; LaTeX optional); unify bullet constant + `REPLACE_ME` guard; punctuation-safe matching; split `cli.py`; add optional `obscura` binary detection (`SKIP`/`INFO`) in `doctor.py`. | Sub-second 1-page PDF builds printing `₹` cleanly; zero escaping errors. |
| **M2: Offline Mock ATS Harness + Core Contract** | Build `BaseAdapter` (`FieldFillResult` read-back + per-step SQLite checkpoints + `PORTAL_MAINTENANCE` retry + zero-loop `step_after != step_before` + NFKD accent-folding + real visibility CAPTCHA check) and **precedence-ordered** 4-tier `ConfidenceGatedFieldRouter` (specific/negative rules before generic/positive). Save sanitized HTML fixtures reproducing **all 20 failure modes** served locally in pytest. | All 20 failure modes reproduced and passing offline in seconds at ₹0. |
| **M3: `learning/` + Optional Phase-A `Obscura` Live-JD Hydrator** | Implement `qa_retriever.py` (`nomic-embed-text` cosine ≥ 0.88 on `answer_bank.json`), `correction_store.py`, and `recipe_cache.py` in SQLite WAL. Add opt-in `src/jobagent/discover/obscura_fetcher.py` (standard non-stealth `obscura`, HTTPS + SSRF guard, `<untrusted_job_data>` wrapping) for Phase-A live-JD hydration & YoE re-gating (`jobagent verify-jds --fetcher obscura`). | Reworded screening questions auto-match verified answers; stale 1-line feed JDs are re-gated via Obscura with zero Chromium launch and low RAM. |
| **M4: Standalone Multi-ATS + India-First Discovery** | Refactor proven **Greenhouse, Ashby, Amazon, Lever, and Workday** logic into declarative YAML/JSON selector packs + tiny JS executor on top of `BaseAdapter`; wire Phase-B `qwen3.5:4b` fallback (thinking off, DOM-pruned, max 2 retries); add broader India Workday/Oracle/SuccessFactors feeds + ban-safe 1-click **browser clipper** into `jobagent import` for Naukri/LinkedIn/Instahyre/Cutshort. | End-to-end `discover → verify-jds → tailor → fill` (human-gated Submit) with **zero agentic IDE intervention** and zero RAM swap on 16 GB. |
| **M5: Outcome Tracking, Local UI / Thin Extension & `v0.2`** | Track real conversion funnel (`APPLIED → OA → SCREEN → INTERVIEW → REJECTED`) starting with the 63 sent applications; build single-file `127.0.0.1` FastAPI + HTMX review UI (PDF + diff + screenshot + 1-click edit into `learning/`); evaluate a **thin unpacked Chrome extension** (`127.0.0.1` bridge reusing the same JSON selector packs — eliminates CDP popups, cold logins & most hCaptchas); freeze Candidate Wallet Schema `v1.0` (`evidence_refs`); publish via GitHub Releases / PyPI / Homebrew tap (`₹0`). | 15+ high-signal applications/day in < 20 min with measurable interview conversion; clean Day-1 open-source install. |

---

## 9. Open Strategic Forks (To Lock Before Coding M2–M4)

1. **Phase-B runtime priority:** Build **Python Playwright `BaseAdapter`** first and add the **thin unpacked Chrome extension** (`127.0.0.1` bridge) in M5, *or* pull the extension forward right after M2 to eliminate cold logins, CDP popups, and Playwright-fingerprint hCaptchas sooner?
2. **India discovery mix:** Prioritize the **1-click clipper** (Naukri / LinkedIn / Instahyre / Cutshort → `jobagent import`) vs. expanding public Workday/Oracle/SuccessFactors feeds + optional `Obscura` JS-page fetcher?
3. **Personal search vs. OSS packaging:** Measure callbacks from the **63 sent applications** + finish `BaseAdapter`/`learning/` first, *or* finish Typst + `uv tool install` packaging immediately?
