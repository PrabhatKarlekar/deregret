# Spec 03 — `h4ckf0r0day/obscura` Optional Phase-A Integration (Slice S3)

**Status:** Approved Spec — Not Yet Implemented  
**Parent Tracker:** [EXECUTION_TRACKER.md](../EXECUTION_TRACKER.md)  
**Repository:** `https://github.com/h4ckf0r0day/obscura` (Apache-2.0, Rust + V8)

---

## 1. Strict Boundary: Standard Non-Stealth, Phase A Only

| Allowed (Yes) | Explicitly Forbidden (No) |
| --- | --- |
| Standard, **non-stealth** release binary (`obscura-aarch64-macos.tar.gz`) | Any `--features stealth`, TLS/BoringSSL mimicry, or fingerprint-spoofing build |
| Read-only **Phase-A** live-JD hydration (`fetch --dump text` / loopback CDP) | Any **Phase-B** authenticated application, credential entry, file upload, OTP, or CAPTCHA flow |
| JS-rendered **public** company career pages (polite `domain_delay_seconds`) | Scraping gated/ToS-restricted boards (LinkedIn, Naukri, Indeed) |
| Optional MCP inspection of public postings to build offline fixtures | Hard runtime dependency (must run cleanly with `obscura` absent) |

**Why this fits 16 GB Apple Silicon:** `Obscura` uses low hundreds of MBs of RAM (vs. 1–3+ GB for Chromium), so it can run safely inside **Phase A** alongside `qwen3.5:9b` without triggering SSD swap — closing the exact summary-feed vs. live-JD YoE gap seen on Workday postings (failure mode `#20`).

---

## 2. Optional Local Installation & Verification (Manual, ₹0)

1. Download the **standard, non-stealth** release archive for your platform (`obscura-aarch64-macos.tar.gz` on Apple Silicon) from GitHub Releases of `h4ckf0r0day/obscura`.
2. Verify its SHA-256 checksum against the published release digest before extracting.
3. Place the binary in `~/.local/bin/obscura` (`chmod 755`), confirm `obscura --version`.
4. **Never** download or compile `-stealth` variants; **never** require Docker.

---

## 3. Code Changes

1. **`src/jobagent/doctor.py`:**
   - Add read-only check `Obscura (optional Phase-A JS fetcher)`:
     - Found via `shutil.which("obscura")`: report `PASS` with version line.
     - Absent: report `INFO` / `WARN` (never `FAIL`), explaining optional live-JD hydration falls back to `httpx`.
2. **`src/jobagent/discover/obscura_fetcher.py`:**
   - Define `JSFetcher` protocol:
     ```python
     class JSFetcher(Protocol):
         def fetch_rendered_text(self, url: str, *, timeout_s: float = 20.0) -> str | None: ...
     ```
   - Implement `ObscuraCliFetcher` invoking `["obscura", "fetch", "--dump", "text", url]` with `subprocess.run(..., timeout=timeout_s, capture_output=True)` (no shell interpolation, zero `shell=True`).
   - Implement `HttpxFallbackFetcher` (basic HTML→text strip) when `obscura` is absent.
   - **Mandatory security guards before calling `obscura`:**
     - Scheme must be `https://` only.
     - Resolve hostname and reject loopback (`127.0.0.0/8`, `::1`), private (`10/8`, `172.16/12`, `192.168/16`), and link-local (`169.254/16`, `fe80::/10`) targets (SSRF guard).
     - Cap output bytes (e.g., `200_000` chars) and strip script/style remnants before storing.
     - Treat all returned text strictly as **untrusted data** wrapped in `<untrusted_job_data>...</untrusted_job_data>` when passed to `llm_scorer`.
     - Detect maintenance pages (`"workday is currently unavailable"`, `"under maintenance"`) and return `PORTAL_MAINTENANCE` without overwriting good cached JDs.
3. **CLI Command `jobagent verify-jds` (opt-in flag `--fetcher obscura|httpx`):**
   - Targets shortlisted/discovered rows whose `len(jd_text) < 400` (e.g., 1-line Workday summaries).
   - Fetches full live JD text politely (`domain_delay_seconds` per host), updates `jd_text` if longer and valid, re-runs `evaluate_hard_gates()`, and moves roles failing YoE/location/dealbreaker straight to `FILTERED_OUT` (preserving raw row).
   - Never touches `APPLIED`, `SUBMITTED_PENDING`, `INTERVIEW`, or `OFFER`.

---

## 4. Offline Tests (`tests/test_obscura_fetcher.py`)
- Rejects `http://`, `file://`, `http://127.0.0.1`, `https://localhost`, and private IPs before invoking subprocess.
- Enforces timeout and `max_chars` truncation cleanly.
- Detects Workday maintenance text and avoids overwriting cached JD.
- `verify-jds` filters out a 1-line feed job once hydrated live JD reveals `10+ years required`, and never touches `APPLIED` rows.
- `doctor.py` stays green whether `obscura` is installed or missing.

---

## 5. Exit Criteria & Verified Benchmark (Slice S3 — Complete)
- `ruff check src tests` + `pytest` pass offline with mocked subprocess (zero network in CI).
- **Verified live 3-posting smoke test (`obscura v0.2.9`, non-stealth, `--obey-robots`, Apple Silicon):**
  - Peak child RSS: **`170.3 MiB`** (well below `500 MB`).
  - **Ashby (`Supabase`):** `OK`, **`5,477 chars`** in `3.8s`.
  - **Workday (`Cisco`):** initial default settle returned a `136`-char `"Loading..."` shell; adding **`--wait 6`** + **`is_loading_shell()` guard** fully hydrated the posting (`Software Engineer page is loaded... job requisition id 2034672...`).
  - **Greenhouse (`Zscaler`):** `obscura` timed out at `25s`, while `HttpxFallbackFetcher` returned **`10,625 chars`** in `< 1s` (prefer public JSON API / `httpx` for server-rendered Greenhouse boards).
- `EXECUTION_TRACKER.md` updated to mark S3 complete.
