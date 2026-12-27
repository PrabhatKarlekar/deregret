# Deregret — Master Execution Tracker (Anti-Drift Checklist)

**Linked Strategy:** [PRODUCT_ARCHITECTURE_AND_ROADMAP.md](PRODUCT_ARCHITECTURE_AND_ROADMAP.md) (ADR v3)  
**Last Updated:** 2026-12-27  
**Golden Rule:** Work **one slice at a time**. Do not start Slice `N+1` until every **Exit Criterion** in Slice `N` passes and `ruff check src tests && pytest` is green.

---

## Active Slice Board

| Slice | Spec | Milestone | Status | Primary Deliverable |
| --- | --- | --- | --- | --- |
| **S0** | [ADR v3](PRODUCT_ARCHITECTURE_AND_ROADMAP.md) + `docs/specs/*` | Planning | **`[x]` Complete** | Tracker + 4 specs committed as single source of truth |
| **S1** | [01_M0_M1_FOUNDATION_CLOSEOUT.md](specs/01_M0_M1_FOUNDATION_CLOSEOUT.md) | M0/M1 Closeout | **`[x]` Complete** | Wheel `templates/` + `resume_ats.tex`, `MAX_BULLET_CHARS=200`, `REPLACE_ME` guard, `tokenize_skill_match`, `cli/` split (< 180 lines/file), runbook moved to `docs/` |
| **S2** | [01_M0_M1_FOUNDATION_CLOSEOUT.md](specs/01_M0_M1_FOUNDATION_CLOSEOUT.md) §5 | M1 Typst | **`[x]` Complete** | Typst JSON→PDF backend (`typst==0.15.2`, `default.typ`, `₹` + special chars verbatim, ~71 ms 1-page build, LaTeX optional) |
| **S3** | [03_OBSCURA_PHASE_A_INTEGRATION.md](specs/03_OBSCURA_PHASE_A_INTEGRATION.md) | M1/M3 Obscura | **`[x]` Complete** | Optional non-stealth `Obscura v0.2.9` (`170.3 MiB` RSS, `--obey-robots`, `--wait 6`, loading-shell guard) + SSRF-hardened `obscura_fetcher.py` + `doctor.py` check + `jobagent verify-jds` |
| **S4** | [02_BASE_ADAPTER_AND_20_FAILURE_MODES.md](specs/02_BASE_ADAPTER_AND_20_FAILURE_MODES.md) | M2 Contract | **`[x]` Complete** | `BaseAdapter` (11 invariants + `form_checkpoints` SQLite migration 2), 6-priority `FieldRouter` + `fill_audit.json`, refactored `greenhouse_adapter.py`, **19 HTML fixtures + checkpoint test = all 20 failure modes passing in 4.38s** |
| **S5** | [04_INDIA_BOARDS_ASSISTED_WORKFLOW.md](specs/04_INDIA_BOARDS_ASSISTED_WORKFLOW.md) | M4 India Boards | **`[x]` Complete** | Keychain `vault set-credential\|status` (`jobagent_board_{linkedin,naukri,indeed}`), explicit visible `session open\|login` (origin-allowlisted), `clip-import` (direct-ATS routing + already-applied dedup + zero-network bookmarklet) |
| **S6a** | [PRODUCT_ARCHITECTURE_AND_ROADMAP.md](PRODUCT_ARCHITECTURE_AND_ROADMAP.md) §8 (M3) | M3 Learning | **`[x]` Complete** | `src/jobagent/learning/` (`qa_retriever`, `correction_store`, `recipe_cache`) wired into `FieldRouter` Tier 5, `llm_scorer`, `resume_builder`, and `pipeline` |
| **S6b** | [PRODUCT_ARCHITECTURE_AND_ROADMAP.md](PRODUCT_ARCHITECTURE_AND_ROADMAP.md) §8 (M4) | M4 Packs/4B | **`[x]` Complete** | 4 declarative YAML selector packs (`greenhouse`, `lever`, `ashby`, `workday`, bundled in wheel) + strict `SelectorPack` loader + bounded Phase-B `qwen3.5:4b` drafter (refuses `>=7B`/`:cloud` and Tiers 1–4, max 2 retries, `requires_approval=True`) |
| **S6c** | [PRODUCT_ARCHITECTURE_AND_ROADMAP.md](PRODUCT_ARCHITECTURE_AND_ROADMAP.md) §8 (M5) | M5 UI/Funnel | **`[x]` Complete** | Loopback `127.0.0.1` Review UI (`serve-ui`, CSRF + XSS-escaped + path-contained), `OA`/`SCREEN` Outcome Funnel conversion rates, Candidate Wallet `v1.0` (`wallet-export`, `evidence_refs`, `0600`) |

---

## Anti-Drift Rules (Check Before Every PR / Commit)

1. **Zero PII / Zero Secrets in Git:** Run a pattern scan before every commit; all credentials stay exclusively in OS `keyring`, all candidate data in `$JOBAGENT_HOME` (`chmod 700`).
2. **No Scope Mixing:** Keep personal ₹0 runtime reliability strictly ahead of SaaS/signing/DID/VC features.
3. **Strict Phase A / Phase B Separation (16 GB RAM):** Never run `qwen3.5:9b` while Chromium is open. Only optional non-stealth `Obscura` (low hundreds of MBs) runs inside Phase A.
4. **Hard Compliance Boundaries (Never Violate):**
   - Never use `Obscura --features stealth`, TLS mimicry, or fingerprint spoofing.
   - Never scrape, run headless bots, or bulk-apply on LinkedIn, Naukri, or Indeed.
   - Never bypass/solve CAPTCHAs, Turnstile, hCaptcha, OTPs, or email verifications.
   - Never guess legal, compliance, government-official, anti-bribery, or personal EEO/BGV declarations.
5. **Verification Gate:** Every code slice ends with `uv run --no-sync ruff check src tests` + `uv run --no-sync pytest` passing and this table updated in the same commit.

---

## Current Baseline Snapshot (Verified 2026-12-27)

- **Codebase:** **ALL Slices S0–S6c COMPLETE** (`88/88 pytest` passing, Ruff clean, Typst `0.15.2` PDF ~71 ms, optional non-stealth `Obscura v0.2.9` verified at `170.3 MiB` RSS, 20 ATS failure fixtures, ban-safe India boards Keychain + clipper, `learning/` wired end-to-end, 4 declarative selector packs + bounded Phase-B `4b` drafter, `127.0.0.1` Review UI, Outcome Funnel, Candidate Wallet `v1.0`).
- **Next Operational Step:** Refill India pipeline via `jobagent scan --extra-platforms`, `jobagent verify-jds --fetcher obscura`, and `jobagent clip-import` on Naukri/LinkedIn/Indeed, then score via `./scripts/run_phase_a.sh`.
- **Live Funnel Milestone:** `63` verified `APPLIED` applications across Greenhouse, Ashby, Lever, Amazon A to Z, and 7 Workday tenants; `0` `DISCOVERED` remaining in the pure-India backlog.
