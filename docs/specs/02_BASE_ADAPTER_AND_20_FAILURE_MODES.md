# Spec 02 — `BaseAdapter`, Precedence-Ordered `FieldRouter` & 20 Failure Modes (Slice S4)

**Status:** Approved Spec — Not Yet Implemented  
**Parent Tracker:** [EXECUTION_TRACKER.md](../EXECUTION_TRACKER.md)  
**Goal:** Move the proven automation & safety invariants from our 63 live runs into testable, standalone Python modules under `src/jobagent/apply/` — backed by sanitized offline HTML fixtures so **all 20 real-world failure modes** run in pytest in seconds at ₹0.

---

## 1. Core Contracts (`src/jobagent/apply/base.py`)

```python
@dataclass(frozen=True, slots=True)
class FieldFillResult:
    field_id: str
    expected: str
    observed: str
    verified: bool
    note: str = ""

class AdapterStatus(StrEnum):
    OK = "OK"
    NEEDS_USER = "NEEDS_USER"
    PORTAL_MAINTENANCE = "PORTAL_MAINTENANCE"
    VISIBLE_CAPTCHA = "VISIBLE_CAPTCHA"
    ALREADY_APPLIED = "ALREADY_APPLIED"
    UNHANDLED_QUESTIONS = "UNHANDLED_QUESTIONS"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    STEP_DID_NOT_ADVANCE = "STEP_DID_NOT_ADVANCE"
    UNTRUSTED_HOST = "UNTRUSTED_HOST"
```

### Mandatory `BaseAdapter` Invariants
1. **Exact-host allowlist before typing/uploading:** Re-check `page.url` after navigation and every redirect.
2. **Read-back verification on every write:** Text, numeric, date, phone, dropdown, radio, checkbox, and file upload return `FieldFillResult`; fail loudly on any mismatch.
3. **Active-step priority (`detect_step`):** Query `[data-automation-id="progressBarActiveStep"]` **first**, then `h1`/`h2`, then `h3` — matching `review` *before* section headers like `my_information`.
4. **Structurally impossible retry loops:** Track `visited_steps: set[str]`; check `"errors found"` in full `body.innerText.lower()`; require `step_after != step_before` (or URL transition to completion) after **1** Next click — zero blind retry loops.
5. **Per-step SQLite checkpointing:** Persist `{job_id, step_name, url, timestamp}` in `tracker.db` so OTP/SSO redirects resume from Step N instead of restarting Step 1.
6. **Real CAPTCHA visibility check:** Inspect `iframe` computed styles (`width > 120`, `height > 120`, `visibility !== "hidden"`, `display !== "none"`, `opacity > 0.1`) so hidden enterprise `bframe` elements do not cause false pauses.
7. **Overlay-safe clicking:** Support center-point coordinate click fallback when interceptor divs (`click_filter`) swallow `.click(force=True)`.
8. **Honeypot filter:** Skip any input whose label/aria/placeholder mentions `"robots only"`, `"do not fill"`, or `"leave blank"`.
9. **NFKD accent-folding helper:** Normalize option strings (`unicodedata.normalize("NFKD", s)` stripped of combining marks) so `Mahārāshtra` matches `Maharashtra` cleanly.
10. **Pre-submit live-JD YoE re-gate:** Re-run `hard_gates` against hydrated live JD text before starting Phase-B fills (catches 1-line feed summaries hiding `5+`/`7–9`/`10+ yrs`).
11. **Zero auto-submit by default unless explicitly opted in** — always capture `step5_review.png` / `pre_submit.png` and require confirmation proof (`job_post_proof.png` or `/confirmation` URL) before recording `APPLIED`.

---

## 2. Precedence-Ordered 4-Tier `FieldRouter` (`src/jobagent/apply/field_router.py`)

Evaluates rules **strictly in specificity order** (specific/negative rules ALWAYS run before generic/positive rules — eliminating the PwC Step 4 collision class):

| Priority | Class | Rule Order Examples |
| --- | --- | --- |
| **1 (Highest)** | **Material / Legal — Specific Negative** | `need ... to sponsor`, `require sponsorship`, `government official`, `family ... government`, `commercial/government contracts`, `non-compete`, `outside business`, `secondary ... employment`, `previous employee` / `directly employed` / `employee id` |
| **2** | **Numeric Comp — Specific Split** | `variable pay` / `bonus` **strictly before** `current ... compensation/ctc/salary` and `expected ... ctc/salary`; `notice period` |
| **3** | **Work Auth / Permit — Positive Exact** | `work permit` / `residency permit` (`Not Applicable` if citizen option exists), `legally entitled / authorized to work` (never runs if Priority 1 matched `sponsor`!) |
| **4** | **EEO / Personal Vault (No LLM Ever)** | `gender`, `pronouns`, `veteran`, `disability`, `marital status`, `citizenship status`, `primary nationality`, `city of birth`, `date of birth` — strict exact lookup from vault/`answer_bank.json`; **pause (`NEEDS_USER`)** if missing |
| **5** | **Evaluative / Screening (`learning/`)** | Semantic retrieval (`nomic-embed-text`, cosine ≥ 0.88) against verified `answer_bank.json`; otherwise Phase-B `qwen3.5:4b` draft flagged yellow for approval |
| **6 (Lowest)** | **Trivial / Low-Stakes** | Referral source (company career site, excluding bad boards), comms channel (`Email`), optional fields skipped, approved `Other`/`N/A` fallback ONLY when required and non-sensitive |

**Pre-submit summary audit:** Log every `(question_label, matched_rule_tier, selected_value)` tuple into the application's local `fill_audit.json` (private vault only, never Git) before clicking Submit.

---

## 3. Offline Mock ATS Fixture Matrix (`tests/fixtures/ats_pages/`)

Serve sanitized static HTML snapshots locally via `http.server` in pytest (zero network, zero real portals, runs in < 5 seconds at ₹0). **Every single failure mode gets at least one dedicated regression test:**

| # | Failure Mode | Fixture File | Pass Assertion |
| --- | --- | --- | --- |
| 1 | Overlay / modal interception | `workday_modal_overlay.html` | Dismisses/bypasses overlay cleanly |
| 2 | Virtualized / hierarchical dropdowns | `workday_prompt_listbox.html` | Picks exact scoped match, rejects substring decoys |
| 3 | Numeric-only salary stripping | `numeric_salary_input.html` | Rejects `"12-16 LPA"`, verifies `"1400000"` |
| 4 | Custom date spinbuttons | `workday_date_spinbutton.html` | Focus + keyboard type + `Tab` + read-back matches |
| 5 | Double phone `+91` prefix | `gh_phone_country_code.html` | Stores 10-digit national number only |
| 6 | Soft dup / already applied | `workday_already_applied.html` | Returns `ALREADY_APPLIED`, skips re-fill |
| 7 | Stale SPA hydration / nav | `spa_delayed_hydration.html` | Waits for spinner to clear before reading inputs |
| 8 | Broad legal/gov-official wording | `legal_soe_question.html` | Routes to Tier 4, never guesses unconfirmed wording |
| 9 | "Autofill with Resume" overwrite | `ashby_autofill_vs_resume.html` | Uploads to `#_systemfield_resume` only |
| 10 | Crash / OTP redirect checkpoint | `test_checkpoint_resume` (SQLite) | Resumes at Step 4 instead of restarting Step 1 |
| 11 | Hidden file input / spaces / >2 MB | `hidden_file_input.html` | Dispatches events; rejects >2 MB or missing QA flag |
| 12 | `Review` `h3` heading collision | `workday_review_h3.html` | `detect_step()` returns `"review"`, never `"my_information"` |
| 13 | Plain-text `"Errors Found"` loop | `workday_errors_found.html` | Returns `VALIDATION_ERROR` in **1** attempt (no loop) |
| 14 | Rule-precedence collisions | `pwc_precedence_traps.html` | Sponsorship=`No`, variable=`0`, fixed=`<fixed_ctc>` |
| 15 | Hidden reCAPTCHA `bframe` | `ashby_hidden_bframe.html` | Does **not** falsely pause on `visibility: hidden` |
| 16 | `click_filter` overlay | `workday_click_filter.html` | Center-coordinate click triggers handler |
| 17 | Unicode diacritics (`Mahārāshtra`) | `cisco_diacritic_state.html` | Matches `Maharashtra` via NFKD folding |
| 18 | Quirks & Workday maintenance | `workday_quirks_and_maint.html` | Handles `Pers Mobile`, `Opt-In`, `Local Given Name`, `25→26` reset, `PORTAL_MAINTENANCE` |
| 19 | Honeypot input | `intel_honeypot_input.html` | Leaves `"robots only"` input empty |
| 20 | Live-JD YoE mismatch | `live_jd_yoe_mismatch.html` | Re-gates `7-9 yrs` / `10+ yrs` before filling |

---

## 4. Exit Criteria (Slice S4)
- All **20** offline tests pass deterministically in `pytest`.
- Existing `greenhouse_adapter.py` refactored onto `BaseAdapter` + `FieldRouter` with zero regression.
- Zero ad-hoc inline Playwright calls needed for any covered failure mode.
