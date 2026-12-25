# Product Architecture, Dependency Audit & Open-Core Roadmap

**Status:** Living Strategy & Architecture Decision Record (ADR)  
**Date:** 2026-12-25  
**Scope:** Documenting how the current prototype actually operates across all runtime layers, what is missing to run standalone on any user's device, how it compares to existing open-source tools, accuracy/compliance guardrails, open-core monetization options, and a two-phase Verifiable Credentials (VC) Career Wallet design.

> **Privacy note:** This document lives in the Git-tracked code repository and contains **zero** personal candidate data, credentials, or private paths. Runtime state always lives outside the repo at `$JOBAGENT_HOME` (default `~/JobAgent/`, `chmod 700`).

---

## 1. Who Did What Today (Why / How / Where)

A critical architectural finding from live end-to-end runs is that the current setup is **not** a single standalone application. It is a **6-layer stack**, and the hardest interactive reasoning currently happens in **Layer 6 (the external agentic IDE)** rather than inside `src/jobagent/`.

| Layer | Where It Runs | What It Actually Does | Runnable on Any User's Device Without an Agentic IDE? |
| --- | --- | --- | --- |
| **1. `jobagent` Python CLI** (`src/jobagent/`) | Local OS (currently macOS-focused) | Deterministic discovery (Greenhouse, Lever, Ashby, Workday CXS, Amazon Jobs JSON, Remotive, Arbeitnow, HiringCafe MCP), hard gates, `fact_guard`, `evidence_map.json`, SQLite WAL `tracker.db`, `keyring` helper, Greenhouse CDP adapter, CLI review/track workflow | **Yes** — CLI-only today; needs packaging for non-developers |
| **2. Ollama (`qwen3.5:9b` + `nomic-embed-text`)** | Local loopback GPU/RAM (`127.0.0.1:11434`, zero API cost) | Pass-1 embedding similarity (`nomic-embed-text`) and Pass-2 rubric fit scoring (`qwen3.5:9b`) during **Phase A only** (browser closed on 16 GB RAM machines) | **Conditionally** — requires ~16 GB RAM for 9B models; weaker/slower on 8 GB laptops; cloud BYO-key fallback needed for low-RAM devices |
| **3. MacTeX (`pdflatex`) + `pypdf`** | Local macOS | Compiles tailored 1-page ATS PDFs and runs deterministic page-count / extracted-text QA | **Poor UX for consumers** — full TeX distributions are multi-GB; a shipped product should replace `pdflatex` with **Typst** or lightweight HTML-to-PDF |
| **4. Playwright + isolated Chromium (CDP `127.0.0.1:9222`)** | Local isolated browser profile (`$JOBAGENT_HOME/browser-profile/`) | Executes DOM fills, clicks, file uploads, read-back verification, and review/confirmation screenshots | **Yes** — but launching browsers with CDP flags is developer-grade; a browser extension is far smoother for end users |
| **5. OS Credential Store (`keyring`) + Private Vault (`$JOBAGENT_HOME/`)** | Local OS encrypted storage | Keeps credentials, resumes, answers, and SQLite ledger outside Git and outside LLM context | **Needs OS abstraction** — macOS Keychain today; add Windows Credential Manager, Linux Secret Service, and/or an encrypted portable vault file |
| **6. Agentic IDE Orchestrator** *(e.g., Antigravity / Claude Code / Cursor)* | Cloud LLM + local tool execution | **Actually drove complex multi-step portals end-to-end.** Diagnosed modal overlays, handled custom/hierarchical dropdowns, caught unintended option matches, detected numeric-only inputs stripping punctuation from salary ranges, fixed double country-code phone prefixes, paused on ambiguous legal wording, and wrote portal-specific Playwright scripts | **NO — primary missing runtime component.** Without an agentic IDE, `src/jobagent/` today only automates discovery → ranking → PDF tailoring → partial Greenhouse autofill. Workday, Ashby, and custom screening Q&A are **not** yet standalone inside the codebase |

### Current Stack vs. Target Standalone Architecture

```mermaid
flowchart TD
    subgraph Current["Current Prototype (Requires Agentic IDE for Workday/Ashby)"]
        direction LR
        C_CLI["jobagent CLI (Local)"]
        C_OLLAMA["Ollama 9B + Embed (Phase A)"]
        C_TEX["MacTeX pdflatex (Multi-GB)"]
        C_PW["Playwright + Chromium CDP"]
        C_KEY["macOS Keychain + ~/JobAgent"]
        C_IDE["Agentic IDE (Cloud Reasoning — MISSING IN APP)"]
        C_IDE --> C_PW
        C_IDE --> C_CLI
        C_CLI --> C_OLLAMA
        C_CLI --> C_TEX
        C_CLI --> C_KEY
    end

    subgraph Target["Target Standalone Cross-Platform Product"]
        direction LR
        T_EXT["Browser Extension (Real Profile)"]
        T_APP["Local Core / Desktop App (Tauri/Python)"]
        T_VAULT["Encrypted Career Wallet (v1 JSON / v2 W3C VC)"]
        T_TYPST["Typst PDF Engine (Tiny Binary)"]
        T_ADAPT["ATS Adapter Registry (Deterministic First)"]
        T_LLM["Pluggable LLM Fallback (Ollama or BYO API)"]
        T_EXT <--> T_APP
        T_APP --> T_VAULT
        T_APP --> T_TYPST
        T_APP --> T_ADAPT
        T_ADAPT --> T_LLM
    end
```

### Real-World Failure Modes Caught During Live Portal Runs

Moving the "Layer 6 brain" into deterministic code + gated fallback logic must explicitly handle the failure classes already observed on live ATS portals:

1. **Overlay / modal interception:** Sign-in dialogs staying visually mounted above an already authenticated page, or floating listboxes intercepting clicks on their own inputs.
2. **Hierarchical / virtualized prompt dropdowns:** Substring matches picking irrelevant third-party job boards (e.g., matching `"career"` or `"no"` against unrelated list entries like country codes or foreign portals). Always scope to the active popup container and prefer exact matches before substring matches.
3. **Numeric-only inputs silently stripping text:** Entering a range string (e.g., `"12-16 LPA ..."`) into a digit-only salary box concatenates digits into an absurd number unless read-back value validation catches it immediately.
4. **Custom date spinbuttons:** Workday-style `YYYY` / `MM/DD/YYYY` inputs reject standard `.click()` when styled off-screen inside a wrapper; focus + keyboard typing + read-back verification is required.
5. **Double phone country-code prefixes:** Auto-selected `+91` dropdowns paired with `+91 ...` strings from the profile vault.
6. **Soft duplicate requisitions & prior applications:** Detecting portals that show *"You've already applied"* and tracking duplicate requisition hashes so applications are never spammed.
7. **Stale DOM on SPA navigation:** Re-reading input values after hydration, polling uploads until the filename appears, and handling navigation-triggered context destruction cleanly during confirmation checks.
8. **Legally subtle declarations:** Anti-bribery / government-official definitions that vary by employer (e.g., autonomous R&D organizations vs. explicit *"instrumentality of a Government / State-Owned Entities"* clauses).

---

## 2. Competitive & Open-Source Landscape Check

Honest assessment: **existing open-source tools already cover individual pieces, but few combine privacy, grounding, and verification cleanly.**

### Existing Notable Projects

- **`speedyapply/JobSpy`** — The de facto open-source multi-board scraping library (LinkedIn, Indeed, ZipRecruiter, Glassdoor, Naukri, etc.). Do **not** reinvent generic job-board scraping; treat it strictly as an optional user-side plugin with clear Terms-of-Service notices.
- **`feder-cr/Jobs_Applier_AI_Agent` (AIHawk)** — Prominent open-source AI auto-apply agent combining matching, LLM form-filling, browser automation, and logging/screenshots.
- **Commercial browser extensions** (e.g., Simplify, Jobright, LazyApply) — Already own polished consumer autofill UX inside Chrome.

### Where This Architecture Is Genuinely Differentiated

1. **Strict local-first privacy & credential isolation:** Passwords, cookies, OTPs, and raw PII never enter cloud databases or LLM prompts.
2. **Deterministic anti-hallucination (`fact_guard` + `evidence_map.json`):** Every tailored bullet traces back to a verified source record with immutable metrics — preventing fabricated claims that collapse in technical interviews.
3. **Evidence-gated application tracking:** Distinguishes `SUBMITTED_PENDING` from verified `APPLIED` (backed by confirmation URL/text and screenshot), paired with soft-duplicate hashing and reusable, user-confirmed `user_corrections`.
4. **Honest current gap:** Strong engineering prototype for developers on macOS, **not** yet a zero-setup cross-platform consumer app.

---

## 3. Critical Accuracy & Compliance Guardrail

> **Product Principle:** *"Move fast on verified facts; never guess on consequential declarations."*

A tempting shortcut in job-application automation is assuming *"getting major or minor fields slightly wrong is fine because they can be fixed later."* In practice, those two categories behave very differently:

| Field Class | Examples | Impact if Wrong | Policy |
| --- | --- | --- | --- |
| **Trivial / low-stakes** | Referral source dropdown, optional cover letter, optional skills tags, optional website extras | Minimal; rarely affects hiring decisions | Skip if optional; safe approved fallback (`Other` / `Not Applicable`) only when required and non-sensitive |
| **Material / legal / compliance** | Work authorization, visa sponsorship, citizenship/export control, years of experience, compensation/CTC, notice period, non-compete/NDA restrictions, criminal history, government-official / anti-bribery declarations, BGV dates | **Severe:** automatic rejection, failed background verification (BGV), rescinded offer, or employer blocklisting | **Zero guessing.** Fill strictly from user-verified vault entries; pause and prompt the user whenever wording is new, ambiguous, or legally broader than a prior answer |

Positioning a product around **"verified ground truth, zero fabricated claims, zero silent legal guesses"** is also a stronger differentiator in a market flooded with low-quality spam bots.

---

## 4. Open-Core Business Model Evaluation

### What to Explicitly Avoid (High Ban, Security & Legal Risk)

- **Never** run a centralized cloud SaaS that holds users' LinkedIn, Workday, Naukri, or Indeed passwords.
- **Never** run centralized server-side scraping or mass auto-apply bots through third-party job boards (ToS violations, IP bans, CAPTCHA arms race, legal risk, and high breach liability).
- **Never** bypass, solve, or automate CAPTCHAs, Turnstile, OTPs, or email-verification gates.

### Recommended Open-Core Split

| Tier | Features | Rationale |
| --- | --- | --- |
| **Free / Open Source** *(MIT or Apache-2.0)* | Standardized local **Candidate Vault** schema; public ATS-feed collectors (Greenhouse, Lever, Ashby, Workday CXS, etc.); optional user-side `JobSpy` plugin with ToS notice; deterministic `fact_guard` & `evidence_map.json`; **Typst**/LaTeX/DOCX 1-page resume tailoring; SQLite tracker; bring-your-own LLM (Ollama **or** user's own API key); assisted Playwright / browser-extension autofill with confidence gates | Builds developer trust, privacy credibility, GitHub adoption, and community-maintained ATS bug reports |
| **Minimal Paid Tier** *(low-cost, e.g., USD 3–9/month)* | 1. **Signed one-click desktop installers** (macOS / Windows / Linux) bundling runtime + Typst + browser bridge.<br>2. **Maintained ATS adapter packs & self-healing selectors** (Workday, Greenhouse, Ashby, iCIMS, SmartRecruiters change DOMs constantly).<br>3. **End-to-end encrypted (zero-knowledge) cross-device sync** + local/IMAP email confirmation parsing (`APPLIED` → `INTERVIEW` → `REJECTED`).<br>4. **Optional stateless LLM credits** for users on 8 GB devices without local GPU headroom (zero data retention) | Monetizes ongoing maintenance, UX convenience, and compute — without credential custody or ToS abuse |

**Sequencing rule:** Ship a clean, zero-PII open-source `v0.1` + browser extension/bridge and gather real-world ATS failure telemetry from users **before** building accounts, billing, or sync infrastructure.

---

## 5. Verifiable Credentials (VC) Career Wallet Strategy

Using **W3C Verifiable Credentials (VCs)** is a strong long-term architectural instinct as AI-generated resumes erode recruiter trust across the industry:

- **Relevant standards & ecosystems:** W3C VC Data Model 2.0/2.1, DIDs, SD-JWT, **Velocity Network**, **EUDI Wallets** (Europe), and **DigiLocker / NAD / ABC** (India).
- **Cold-start reality:** Most employer ATS portals today still ingest PDF resumes and multi-step HTML forms rather than cryptographic credential presentations. Therefore, **do not block v1 on VC issuer/verifier adoption.**

### Two-Phase Design

1. **Phase 1 — Portable Encrypted Candidate Career Wallet (Works Everywhere Today)**
   - Define a strict, open JSON schema (identity, contact links, verified employment history with immutable facts/metrics, education, certifications, publications, global/scoped Q&A bank, user correction rules, and sensitivity tags).
   - Encrypted at rest locally with OS keychain/passphrase abstraction; works across every ATS today via the browser extension and adapter engine.
2. **Phase 2 — Optional Cryptographic Proof Layer (Defensible Moat)**
   - Allow attaching signed W3C VCs, SD-JWTs, or government-issued exports (e.g., DigiLocker academic records, Velocity employment proofs, signed open-source/cert attestations) directly to claims inside the wallet.
   - Positions the project above *"another auto-applier"* as a **"privacy-first, verifiable career wallet"** that counters AI resume spam with cryptographic proof.

---

## 6. Concrete Roadmap to Decouple From the Agentic IDE

Execute in order so every milestone ships independently and stays testable offline:

1. **Extract a standalone ATS Adapter Registry (`src/jobagent/apply/`):**
   - Formalize `greenhouse_adapter.py` alongside first-class `workday_adapter.py` and `ashby_adapter.py` encapsulating every DOM lesson from Section 1 (modal dismissal, scoped popup matching, accent-insensitive state matching, spinbutton date typing, phone prefix normalization, upload polling, and read-back verification).
2. **Add a Confidence-Gated Field Router:**
   - Route each discovered field deterministically: `VERIFIED_EXACT` → auto-fill; `OPTIONAL_NON_CORE` → skip; `NON_SENSITIVE_FALLBACK` → `Other` / `N/A`; `UNKNOWN_NON_SENSITIVE` → optional BYO-LLM suggestion flagged for review; `SENSITIVE_OR_LEGAL` / `CAPTCHA` / `NEW_LEGAL_WORDING` → hard pause for human confirmation.
3. **Replace `pdflatex` with `typst` (keep LaTeX optional):**
   - Cuts multi-GB TeX install friction down to a single cross-platform binary compiling sub-second 1-page PDFs on macOS, Windows, and Linux.
4. **Abstract OS Secret Storage:**
   - Wrap `keyring` cleanly across macOS Keychain, Windows Credential Manager, Linux Secret Service, and an encrypted local fallback (e.g., age/libsodium) for headless environments.
5. **Ship a Thin Browser Extension + Local Native-Messaging Bridge:**
   - Eliminates CDP launch flags and isolated-profile friction so non-engineers can run autofill in their regular browser in minutes while keeping candidate data strictly local.
6. **Package `v0.1` Open Source Before Monetizing:**
   - Verify zero PII across repo history, publish a clean schema spec for the Candidate Wallet (Phase 1), record a short demo on sample/mock ATS pages, and validate user retention before adding paid installers, maintained adapter packs, E2EE sync, or Phase 2 VC attachments.
