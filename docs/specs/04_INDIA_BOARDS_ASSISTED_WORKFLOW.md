# Spec 04 — India Job Boards (LinkedIn, Naukri, Indeed) Local-Credential & Assisted Workflow (Slice S5)

**Status:** Approved Spec — Not Yet Implemented  
**Parent Tracker:** [EXECUTION_TRACKER.md](../EXECUTION_TRACKER.md)  
**Compliance Principle:** Store credentials safely in OS Keychain and assist **your own visible browser actions** — **zero** automated scraping, **zero** headless login bots, **zero** bulk auto-apply, **zero** anti-bot/CAPTCHA/OTP bypass.

---

## 1. Why Assisted (Not Bot-Automated) for LinkedIn, Naukri & Indeed

Running automated scrapers or headless apply bots against LinkedIn, Naukri, or Indeed:
- Violates platform Terms of Service and risks **permanent account bans** (hurting your real LinkedIn network & Naukri recruiter visibility).
- Triggers aggressive CAPTCHAs, phone/email OTP challenges, and IP throttling.
- Fails quietly on dynamic multi-step Easy Apply / Naukri chatbot screening flows.

Instead, `deregret` gives you **90% of the speed with zero ban risk**:
1. **Your credentials stay in OS Keychain** (macOS Keychain / Windows Credential Manager / Linux Secret Service) — never in YAML/JSON/Git/`.env`/LLM prompts.
2. **You keep a persistent, real, visible browser session** inside `$JOBAGENT_HOME/browser-profile/` (or your own Chrome via a future unpacked clipper extension).
3. **Every good posting flows through the exact same `deregret` pipeline:**
   `Open Tab → 1-Click Import → Hard Gates → 9B Fit Score → Grounded 1-Page PDF → Assisted Apply (or External ATS Redirect) → Screenshot Proof → Tracker`.

---

## 2. Local Credential Schema (OS Keychain Only — Never Plaintext)

Standardized `keyring` service names (username = your account email/phone, never committed to Git):

| Board | Keychain Service Name | Allowed Exact Login Origins (`blind_login.py`) |
| --- | --- | --- |
| **LinkedIn** | `jobagent_board_linkedin` | `www.linkedin.com`, `linkedin.com` |
| **Naukri** | `jobagent_board_naukri` | `www.naukri.com`, `login.naukri.com` |
| **Indeed (India)** | `jobagent_board_indeed` | `in.indeed.com`, `secure.indeed.com` |

### Safe CLI Helper (`jobagent vault set-credential` / `status` — Planned in S5)
- `jobagent vault set-credential linkedin` — prompts interactively via `getpass.getpass()` (no password in shell history!), stores into OS `keyring` under `jobagent_board_linkedin`.
- `jobagent vault status` — prints **only** `SET` / `MISSING` (never prints or returns secret values!).
- **Strict `blind_login.py` usage rule:**
  - Invoked **only** by explicit user command (`jobagent session login <board>`) in the **visible** isolated Chromium window.
  - Verifies exact HTTPS origin against the allowlist above before typing anything.
  - Immediately pauses and hands focus to the user if any 2FA, OTP, SMS code, email link, or CAPTCHA appears.
  - Never invoked inside `scan`, `rank`, `prepare`, or cron/launchd background jobs.

---

## 3. End-to-End Ban-Safe Workflow for Each Job

```mermaid
flowchart LR
    B["Browse LinkedIn / Naukri / Indeed\n(Your Logged-In Visible Session)"] --> C["1-Click Import\n(Bookmarklet / Extension / jobagent import)"]
    C --> D["SQLite tracker.db\n(Dedup + Hard Gates + India Filter)"]
    D --> E["Phase A: 9B Score + Grounded 1-Page PDF\n(fact_guard + pdf_qa)"]
    E --> F{"External Company\nATS URL?"}
    F -- "Yes (GH / Ashby / Lever / Workday)" --> G["Direct ATS Adapter\n(Higher Reliability + Zero Board Risk)"]
    F -- "No (On-Board Apply)" --> H["Assisted Apply Card\n(Tailored PDF + Verified Copy-Paste Answers\n+ Human Reviews & Clicks Submit)"]
    G --> I["Evidence-Gated Track\n(Confirmation Screenshot -> APPLIED)"]
    H --> I
```

### Due Diligence Checklist Built Into Each Board Card
Before clicking Submit on any LinkedIn / Naukri / Indeed role, `jobagent prepare` + Assisted Apply outputs a compact local checklist:
1. **Company & posting legitimacy check:** Verified company domain, posting age, duplicate check against `tracker.db` (prevents re-applying to roles already submitted directly on Workday/Greenhouse!).
2. **External ATS preference:** Whenever a listing links to a direct company careers page (Greenhouse, Ashby, Lever, Workday), apply there instead of Easy Apply — higher recruiter visibility and reusable adapters.
3. **Mandatory-field-only verified answers:** Pulls exact verified values from `answer_bank.json` (CTC fixed/variable, notice period, relocation, work authorization, Python primary, gov-official rule, IP rights) — flags any unknown question yellow for user confirmation.
4. **Evidence tracking:** Saves confirmation screenshot or URL → `jobagent track <id> --status APPLIED --evidence "..." --follow-up <date>`.

---

## 4. Planned Tiny Deliverables (Slice S5)
1. **Keychain helper subcommands:** `jobagent vault set-credential <board>` & `jobagent vault status` (using `getpass`, zero secret echoing, zero plaintext storage).
2. **Origin-allowlisted `jobagent session open <board>` & `session login <board>`:** opens the visible isolated Chromium window, checks exact origin against the table above, fills via `blind_login.py` *only* on explicit request, hands off immediately on OTP/CAPTCHA.
3. **Local `127.0.0.1` Import Endpoint (or Clipboard Helper `jobagent clip-import`):** reads JSON/text copied by a tiny browser bookmarklet or unpacked extension from the user's open LinkedIn/Naukri/Indeed tab (localhost-only, CSRF token header, zero external traffic) and calls existing `build_manual_job()` + `upsert_jobs()` with full dedup against existing Workday/Greenhouse rows!
4. **Offline tests (`tests/test_board_assist.py`):**
   - Origin mismatch aborts `blind_login` before reading from `keyring`.
   - `vault status` never leaks password values.
   - `clip-import` deduplicates a LinkedIn repost against an already-`APPLIED` Workday job.

---

## 5. Explicit Non-Goals (Never Build)
- Automated scrolling/scraping of LinkedIn, Naukri, or Indeed search results.
- Background/scheduled logins or `Obscura`/headless runs against authenticated job boards.
- Automated Easy Apply / Naukri chatbot click-loops or CAPTCHA/OTP solvers.
- Storing passwords in `.env`, YAML, SQLite, logs, or chat transcripts.
