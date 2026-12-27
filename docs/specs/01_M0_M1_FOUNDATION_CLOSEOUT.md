# Spec 01 — M0 & M1 Foundation Closeout (Slices S1 & S2)

**Status:** Approved Spec — Not Yet Implemented  
**Parent Tracker:** [EXECUTION_TRACKER.md](../EXECUTION_TRACKER.md)  
**Goal:** Close every remaining correctness, packaging, and PDF-build item from ADR v3 §7 before building `BaseAdapter`, `Obscura`, or board clippers.

---

## 1. Wheel Packaging — Bundle `templates/master/*` (Slice S1)

- **Problem:** `pyproject.toml` only ships `packages = ["src/jobagent"]`, and `src/jobagent/config.py:21` reads `repo_root() / "templates" / "master"`. Running `uv tool install` from a wheel fails `jobagent init`.
- **Design:**
  1. Configure Hatchling `force-include` in `pyproject.toml` to bundle all of `templates/` (`master/*` **and** `resume_ats.tex` — catching the hidden `prepare` dependency too!) into `jobagent/templates`.
  2. Prefer `importlib.resources.files("jobagent").joinpath("templates")` in `config.py:templates_root()` / `templates_dir()`, with repo-root fallback during editable local development.
  3. Add offline test verifying `templates_dir()` contains `profile.yaml`, `experience_bank.yaml`, `preferences.yaml`, `target_companies.yaml`, `rules.yaml`, and valid JSON `answer_bank.json`, plus `resume_ats.tex`.
- **Exit Criterion:** `uv build` wheel contains all 6 blank template files + `resume_ats.tex`; `jobagent init` works from a temp directory outside the repo.

---

## 2. Single Bullet-Length Constant + `REPLACE_ME` Guard (Slice S1)

- **Problem (verified in repo):**
  - `src/jobagent/models.py:180` enforces `max_length=260`
  - `src/jobagent/tailor/fact_guard.py:31` defaults to `max_bullet_chars: int = 200`
  - `templates/master/rules.yaml:7` says `<= 160 characters`
  - `templates/master/profile.yaml:6,12,13` contains `"REPLACE_ME"`, which currently passes validation.
- **Design:**
  1. Define `MAX_BULLET_CHARS = 200` (single exported constant in `src/jobagent/models.py`) and import it in `fact_guard.py` (update `templates/master/rules.yaml` to reference `<= 200` characters so schema, guard, and rules agree — warn softly at `> 160` if desired, hard-fail at `> 200`).
  2. Add `assert_no_placeholders(profile, bank)` helper called by `jobagent doctor`, `jobagent prepare`, and `jobagent fill` that fails loudly if any required identity/URL string contains `REPLACE_ME` (exact case-insensitive check).
- **Exit Criterion:** Tests prove schema + `fact_guard` reject `201`-char bullets identically, allow `200`-char bullets, and reject `REPLACE_ME` profiles before `prepare`/`fill`.

---

## 3. Punctuation-Safe Keyword Matching (Slice S1)

- **Problem:** Naive substring checks miss skills followed by punctuation (e.g., `"We write Rust."`, `"(PostgreSQL)"`, `"C++/Python,"`).
- **Design:**
  1. Add `tokenize_skill_match(skill: str, text: str) -> bool` using boundary-safe regex that still handles symbol skills (`C++`, `C#`, `Node.js`, `CI/CD`) accurately: `(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])`.
  2. Use it inside `tailor/resume_builder.py` bullet ranking and `match/` skill extraction.
- **Exit Criterion:** Unit tests verify `"We write Rust."` matches `Rust`, `"Trust"` does NOT match `Rust`, `"C++,"` matches `C++`, and `"Node.js."` matches `Node.js`.

---

## 4. Repo Hygiene & `cli.py` Split (Slice S1)

- **Actions:**
  1. Move `macbook_m5_job_agent_master_runbook.md` into `docs/MACBOOK_M5_MASTER_RUNBOOK.md` and reconcile stale `tectonic`/`poppler`/`qwen3-vl:4b` references + update links in `README.md`.
  2. Commit `scripts/run_phase_a.sh` (already syntax-checked with `bash -n`).
  3. Split `src/jobagent/cli.py` (`24.7 KB`) cleanly into `src/jobagent/cli/` package (`app.py`, `setup_cmds.py`, `discover_cmds.py`, `apply_cmds.py`, `track_cmds.py`) — keeping entrypoint `jobagent = "jobagent.cli:app"` unchanged!
  4. Verify `uv run --no-sync jobagent --help` and all subcommands behave identically.
- **Exit Criterion:** `cli.py` modules each < 250 lines; `ruff` + `pytest` green; zero broken links in `README.md`.

---

## 5. Typst JSON→PDF Backend (Slice S2)

- **Problem:** `pdflatex` requires multi-GB MacTeX, breaks on `₹` (INR symbol), and needs brittle Jinja2 escaping for `%`, `&`, `_`, `#`, `$`.
- **Design:**
  1. Keep `pdflatex` as an **optional fallback** (`--pdf-backend latex`).
  2. Add `typst` backend (`--pdf-backend typst`, auto-preferred when `typst` binary or Python `typst` package is installed):
     - Write `tailored_resume.json` cleanly (zero LaTeX escaping!).
     - Ship a clean, ATS-safe 1-page Typst template (`src/jobagent/templates/resume/default.typ`) reading `json("tailored_resume.json")`.
     - Render directly to `resume_tailored.pdf` and verify with existing `pdf_qa.py` (`pages == 1`, extracted text non-empty, `₹` preserved).
  3. Update `doctor.py` to report `typst` status (`PASS`) and treat missing MacTeX as `SKIP`/`INFO` when Typst is available.
- **Exit Criterion:** Sub-second 1-page PDF build printing `₹`, `%`, `&`, `_`, `#`, `$` cleanly without MacTeX; `pdf_qa.py` passes offline test.
