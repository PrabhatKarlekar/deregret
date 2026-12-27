"""Deterministic grounded resume tailoring, LaTeX/PDF build, DOCX export, and diff report."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from docx import Document
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from jobagent.config import templates_root
from jobagent.match.skill_match import extract_word_tokens, tokenize_skill_match
from jobagent.models import (
    Confidentiality,
    EvidenceItem,
    EvidenceMap,
    ExperienceBank,
    JobPosting,
    MasterProfile,
    MatchResult,
)
from jobagent.tailor.fact_guard import FactGuardReport, validate_tailored_resume
from jobagent.tailor.pdf_qa import PdfQaReport, inspect_pdf

_LATEX_ESCAPES = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
_LATEX_ESCAPE_RE = re.compile("|".join(re.escape(k) for k in _LATEX_ESCAPES))


def latex_escape(value: object) -> str:
    """Escape LaTeX special characters safely in a single non-cascading pass."""
    return _LATEX_ESCAPE_RE.sub(lambda match: _LATEX_ESCAPES[match.group(0)], str(value))


PdfBackend = Literal["auto", "typst", "latex"]


def find_typst_backend() -> tuple[str, Path | None]:
    """Locate Typst runtime (prefers bundled Python `typst` wheel, then `typst` CLI)."""
    if importlib.util.find_spec("typst") is not None:
        return "python", None
    found = shutil.which("typst")
    if found:
        return "cli", Path(found)
    raise RuntimeError("Typst backend not found (install Python package `typst` or `typst` CLI).")


def resolve_pdf_backend(requested: str = "auto") -> Literal["typst", "latex"]:
    """Resolve `auto|typst|latex` to a concrete installed PDF backend."""
    mode = requested.lower().strip()
    if mode not in {"auto", "typst", "latex"}:
        raise ValueError(f"Unsupported pdf_backend {requested!r} (expected auto|typst|latex).")
    if mode == "typst":
        find_typst_backend()
        return "typst"
    if mode == "latex":
        find_latex_compiler()
        return "latex"
    try:
        find_typst_backend()
        return "typst"
    except RuntimeError:
        find_latex_compiler()
        return "latex"


def find_latex_compiler() -> tuple[str, Path]:
    """Locate an installed LaTeX compiler (prefers existing MacTeX pdflatex/xelatex)."""
    for candidate in ("pdflatex", "xelatex", "tectonic"):
        found = shutil.which(candidate)
        if found:
            return candidate, Path(found)
        texbin = Path("/Library/TeX/texbin") / candidate
        if texbin.is_file():
            return candidate, texbin
    raise RuntimeError("No LaTeX compiler found (expected pdflatex, xelatex, or tectonic).")


def _build_jinja_env(template_dir: Path) -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(template_dir)),
        autoescape=False,  # noqa: S701 — LaTeX uses explicit latex_escape filter below
        undefined=StrictUndefined,
        block_start_string=r"\BLOCK{",
        block_end_string="}",
        variable_start_string=r"\VAR{",
        variable_end_string="}",
        comment_start_string=r"\#{",
        comment_end_string="}",
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["tex"] = latex_escape
    return env


def _jd_keywords(job: JobPosting) -> set[str]:
    return extract_word_tokens(f"{job.title} {job.jd_text}")


def select_verified_bullets(
    *,
    job: JobPosting,
    bank: ExperienceBank,
    match: MatchResult | None = None,
    max_bullets_per_role: int = 4,
) -> tuple[list[dict[str, Any]], EvidenceMap]:
    """Select and rank ONLY public/anonymized master bullets without hallucinating."""
    jd_full_text = f"{job.title} {job.jd_text}"
    keywords = _jd_keywords(job)
    preferred_ids = set(match.tailoring_strategy) if match else set()

    rendered_roles: list[dict[str, Any]] = []
    evidence_items: list[EvidenceItem] = []

    for exp in bank.experiences:
        eligible = [
            b for b in exp.bullets if b.confidentiality != Confidentiality.DO_NOT_SHARE
        ]
        if not eligible:
            continue

        def _score_bullet(bullet_obj) -> tuple[int, int, int]:
            in_strategy = 1 if bullet_obj.id in preferred_ids else 0
            skill_hits = sum(
                1 for s in bullet_obj.skills if tokenize_skill_match(s, jd_full_text)
            )
            text_hits = len(extract_word_tokens(bullet_obj.text) & keywords)
            return (in_strategy, skill_hits, text_hits)

        ranked = sorted(eligible, key=_score_bullet, reverse=True)[:max_bullets_per_role]
        role_bullets: list[str] = []
        for bullet in ranked:
            role_bullets.append(bullet.text)
            evidence_items.append(
                EvidenceItem(
                    generated_bullet=bullet.text,
                    source_exp_id=exp.id,
                    source_bullet_id=bullet.id,
                    changes_made="Selected verbatim (deterministic zero-hallucination mode).",
                )
            )

        rendered_roles.append(
            {
                "id": exp.id,
                "employer": exp.employer,
                "title": exp.title,
                "start_date": exp.start_date,
                "end_date": exp.end_date,
                "location": exp.location,
                "bullets": role_bullets,
            }
        )

    return rendered_roles, EvidenceMap(job_key=job.job_key, items=evidence_items)


def _select_projects(
    job: JobPosting,
    profile: MasterProfile,
    max_projects: int = 3,
) -> list[dict[str, Any]]:
    eligible = [
        p for p in profile.projects if p.confidentiality != Confidentiality.DO_NOT_SHARE
    ]
    if not eligible:
        return []
    keywords = _jd_keywords(job)

    def _proj_score(proj) -> int:
        text = f"{proj.name} {proj.tech_stack} {' '.join(proj.bullets)}"
        return len(extract_word_tokens(text) & keywords)

    top = sorted(eligible, key=_proj_score, reverse=True)[:max_projects]
    return [p.model_dump() for p in top]


def _escape_context(
    profile: MasterProfile,
    rendered_roles: list[dict[str, Any]],
    rendered_education: list[dict[str, str]],
    rendered_projects: list[dict[str, Any]],
    summary: str,
) -> dict[str, Any]:
    all_skills = [
        latex_escape(s)
        for s in (
            profile.skills_verified.advanced
            + profile.skills_verified.intermediate
            + profile.skills_verified.familiar
        )
    ]
    escaped_categories = {
        latex_escape(cat): [latex_escape(item) for item in items]
        for cat, items in profile.skill_categories.items()
        if items
    }
    return {
        "identity": {
            "full_name": latex_escape(profile.identity.full_name),
            "email": latex_escape(profile.identity.email),
            "phone": latex_escape(profile.identity.phone),
            "city": latex_escape(profile.identity.city),
            "country": latex_escape(profile.identity.country),
            "linkedin_url": profile.identity.linkedin_url,
            "github_url": profile.identity.github_url,
            "portfolio_url": profile.identity.portfolio_url,
            "scholar_url": profile.identity.scholar_url,
        },
        "summary": latex_escape(summary) if summary else "",
        "skill_categories": escaped_categories,
        "all_skills": all_skills,
        "experience": [
            {
                "title": latex_escape(r["title"]),
                "employer": latex_escape(r["employer"]),
                "start_date": latex_escape(r["start_date"]),
                "end_date": latex_escape(r["end_date"]),
                "location": latex_escape(r["location"]),
                "bullets": [latex_escape(b) for b in r["bullets"]],
            }
            for r in rendered_roles
        ],
        "projects": [
            {
                "name": latex_escape(p["name"]),
                "tech_stack": latex_escape(p.get("tech_stack", "")),
                "date": latex_escape(p.get("date", "")),
                "url": p.get("url", ""),
                "bullets": [latex_escape(b) for b in p.get("bullets", [])],
            }
            for p in rendered_projects
        ],
        "publications": [
            {
                "title": latex_escape(pub.title),
                "venue": latex_escape(pub.venue),
                "year": latex_escape(pub.year),
                "status": latex_escape(pub.status),
            }
            for pub in profile.publications
        ],
        "education": [
            {
                "degree": latex_escape(e["degree"]),
                "institution": latex_escape(e["institution"]),
                "graduation_year": latex_escape(e["graduation_year"]),
            }
            for e in rendered_education
        ],
        "certifications": [
            {
                "issuer": latex_escape(c.issuer),
                "name": latex_escape(c.name),
                "date": latex_escape(c.date),
            }
            for c in profile.certifications
        ],
    }


def _build_raw_context(
    profile: MasterProfile,
    rendered_roles: list[dict[str, Any]],
    rendered_education: list[dict[str, str]],
    rendered_projects: list[dict[str, Any]],
    summary: str,
) -> dict[str, Any]:
    """Build un-escaped structured resume context suitable for Typst JSON rendering."""
    all_skills = list(
        profile.skills_verified.advanced
        + profile.skills_verified.intermediate
        + profile.skills_verified.familiar
    )
    categories = {cat: list(items) for cat, items in profile.skill_categories.items() if items}
    return {
        "identity": {
            "full_name": profile.identity.full_name,
            "email": profile.identity.email,
            "phone": profile.identity.phone,
            "city": profile.identity.city,
            "country": profile.identity.country,
            "linkedin_url": profile.identity.linkedin_url,
            "github_url": profile.identity.github_url,
            "portfolio_url": profile.identity.portfolio_url,
            "scholar_url": profile.identity.scholar_url,
        },
        "summary": summary,
        "skill_categories": categories,
        "all_skills": all_skills,
        "experience": [
            {
                "title": str(r["title"]),
                "employer": str(r["employer"]),
                "start_date": str(r["start_date"]),
                "end_date": str(r["end_date"]),
                "location": str(r["location"]),
                "bullets": [str(b) for b in r["bullets"]],
            }
            for r in rendered_roles
        ],
        "projects": [
            {
                "name": str(p["name"]),
                "tech_stack": str(p.get("tech_stack", "")),
                "date": str(p.get("date", "")),
                "url": str(p.get("url", "")),
                "bullets": [str(b) for b in p.get("bullets", [])],
            }
            for p in rendered_projects
        ],
        "publications": [
            {
                "title": pub.title,
                "venue": pub.venue,
                "year": pub.year,
                "status": pub.status,
            }
            for pub in profile.publications
        ],
        "education": [
            {
                "degree": str(e["degree"]),
                "institution": str(e["institution"]),
                "graduation_year": str(e["graduation_year"]),
            }
            for e in rendered_education
        ],
        "certifications": [
            {
                "issuer": c.issuer,
                "name": c.name,
                "date": c.date,
            }
            for c in profile.certifications
        ],
    }


def _compile_typst(typ_path: Path, out_pdf: Path) -> None:
    mode, cli_bin = find_typst_backend()
    if mode == "python":
        import typst

        typst.compile(str(typ_path), output=str(out_pdf), root=str(typ_path.parent))
        if not out_pdf.is_file():
            raise RuntimeError("Typst compilation did not produce a PDF file.")
        return

    proc = subprocess.run(
        [str(cli_bin), "compile", "--root", str(typ_path.parent), str(typ_path), str(out_pdf)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if proc.returncode != 0 or not out_pdf.is_file():
        tail = (proc.stdout + "\n" + proc.stderr)[-800:]
        raise RuntimeError(f"typst compilation failed:\n{tail}")


def _compile_latex(tex_path: Path, out_pdf: Path) -> None:
    compiler_name, compiler_bin = find_latex_compiler()
    with tempfile.TemporaryDirectory() as build_dir:
        if compiler_name == "tectonic":
            cmd = [str(compiler_bin), "--only-cached", "-o", build_dir, str(tex_path)]
        else:
            cmd = [
                str(compiler_bin),
                "-interaction=nonstopmode",
                "-halt-on-error",
                f"-output-directory={build_dir}",
                str(tex_path),
            ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=60)
        compiled_pdf = Path(build_dir) / f"{tex_path.stem}.pdf"
        if proc.returncode != 0 or not compiled_pdf.is_file():
            tail = (proc.stdout + "\n" + proc.stderr)[-800:]
            raise RuntimeError(f"{compiler_name} compilation failed:\n{tail}")
        shutil.copy2(compiled_pdf, out_pdf)


def _write_docx(
    out_docx: Path,
    profile: MasterProfile,
    rendered_roles: list[dict[str, Any]],
    rendered_education: list[dict[str, str]],
    rendered_projects: list[dict[str, Any]] = (),  # type: ignore[assignment]
) -> None:
    doc = Document()
    doc.add_heading(profile.identity.full_name, level=0)
    contact_parts = [
        f"{profile.identity.city}, {profile.identity.country}",
        profile.identity.email,
        profile.identity.phone,
    ]
    if profile.identity.linkedin_url:
        contact_parts.append(profile.identity.linkedin_url)
    if profile.identity.github_url:
        contact_parts.append(profile.identity.github_url)
    doc.add_paragraph(" | ".join(contact_parts))

    doc.add_heading("Skills", level=1)
    if profile.skill_categories:
        for cat, items in profile.skill_categories.items():
            if items:
                doc.add_paragraph(f"{cat}: {', '.join(items)}")
    else:
        skills = profile.skills_verified
        if skills.advanced:
            doc.add_paragraph(f"Proficient: {', '.join(skills.advanced)}")
        if skills.intermediate:
            doc.add_paragraph(f"Intermediate: {', '.join(skills.intermediate)}")
        if skills.familiar:
            doc.add_paragraph(f"Familiar: {', '.join(skills.familiar)}")

    doc.add_heading("Experience", level=1)
    for role in rendered_roles:
        doc.add_paragraph(
            f"{role['title']} — {role['employer']} ({role['start_date']} to {role['end_date']})"
        )
        for bullet in role["bullets"]:
            doc.add_paragraph(str(bullet), style="List Bullet")

    if rendered_projects:
        doc.add_heading("Projects", level=1)
        for proj in rendered_projects:
            header = str(proj.get("name", ""))
            if proj.get("tech_stack"):
                header += f" ({proj['tech_stack']})"
            if proj.get("date"):
                header += f" — {proj['date']}"
            doc.add_paragraph(header)
            for bullet in proj.get("bullets", []):
                doc.add_paragraph(str(bullet), style="List Bullet")

    if profile.publications:
        doc.add_heading("Publications", level=1)
        for pub in profile.publications:
            meta = ", ".join(p for p in (pub.venue, pub.year, pub.status) if p)
            line = f"{pub.title} ({meta})" if meta else pub.title
            doc.add_paragraph(line, style="List Bullet")

    if profile.certifications:
        doc.add_heading("Certifications", level=1)
        for cert in profile.certifications:
            meta = ", ".join(p for p in (cert.issuer, cert.date) if p)
            line = f"{cert.name} ({meta})" if meta else cert.name
            doc.add_paragraph(line, style="List Bullet")

    if rendered_education:
        doc.add_heading("Education", level=1)
        for edu in rendered_education:
            doc.add_paragraph(
                f"{edu['degree']} — {edu['institution']} ({edu['graduation_year']})"
            )
    doc.save(str(out_docx))


def _write_diff_report(
    out_path: Path,
    job: JobPosting,
    evidence_map: EvidenceMap,
    fact_report: FactGuardReport,
    qa_report: PdfQaReport,
    pdf_backend: str = "typst",
    active_corrections: list[str] | tuple[str, ...] = (),
) -> None:
    lines = [
        f"# Tailoring Diff Report — {job.company} / {job.title}",
        "",
        f"- **Job Key:** `{job.job_key}`",
        f"- **PDF Backend:** `{pdf_backend}`",
        f"- **Fact Guard:** {'PASS' if fact_report.passed else 'FAIL'}",
        (
            f"- **PDF QA:** {'PASS' if qa_report.passed else 'FAIL'} "
            f"({qa_report.page_count} page(s), {qa_report.size_bytes} bytes, "
            f"{qa_report.extracted_chars} extracted chars)"
        ),
        "",
    ]
    if active_corrections:
        lines.extend(["## Active Verified Corrections", ""])
        for rule in active_corrections:
            lines.append(f"- {rule}")
        lines.append("")
    lines.extend(["## Selected Verified Bullets", ""])
    for item in evidence_map.items:
        lines.append(
            f"- `[{item.source_exp_id}/{item.source_bullet_id}]` {item.generated_bullet}"
        )
        lines.append(f"  - _{item.changes_made}_")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@dataclass(frozen=True, slots=True)
class BuildArtifacts:
    out_dir: Path
    tex_path: Path | None
    pdf_path: Path
    docx_path: Path | None
    evidence_map_path: Path
    diff_report_path: Path
    fact_guard: FactGuardReport
    pdf_qa: PdfQaReport
    pdf_backend: str = "typst"
    json_path: Path | None = None
    typ_path: Path | None = None


def build_tailored_packet(
    *,
    job: JobPosting,
    profile: MasterProfile,
    bank: ExperienceBank,
    out_dir: Path,
    match: MatchResult | None = None,
    template_dir: Path | None = None,
    write_docx: bool = True,
    max_pages: int = 1,
    summary: str = "",
    pdf_backend: str = "auto",
    active_corrections: list[str] | tuple[str, ...] = (),
) -> BuildArtifacts:
    """Build grounded PDF via Typst (JSON, zero escaping) or optional LaTeX + DOCX."""
    backend = resolve_pdf_backend(pdf_backend)
    out_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    rendered_roles, evidence_map = select_verified_bullets(job=job, bank=bank, match=match)
    rendered_education = [e.model_dump() for e in profile.education]
    rendered_projects = _select_projects(job, profile)

    fact_report = validate_tailored_resume(
        profile=profile,
        bank=bank,
        evidence_map=evidence_map,
        rendered_roles=rendered_roles,
        rendered_education=rendered_education,
    )
    if not fact_report.passed:
        raise ValueError(f"fact_guard failed: {'; '.join(fact_report.errors)}")

    evidence_map_path = out_dir / "evidence_map.json"
    evidence_map_path.write_text(
        json.dumps(evidence_map.model_dump(), indent=2),
        encoding="utf-8",
    )

    tpl_dir = template_dir or templates_root()
    pdf_path = out_dir / "resume_tailored.pdf"
    tex_path: Path | None = None
    json_path: Path | None = None
    typ_path: Path | None = None

    if backend == "typst":
        raw_context = _build_raw_context(
            profile,
            rendered_roles,
            rendered_education,
            rendered_projects,
            summary,
        )
        json_path = out_dir / "tailored_resume.json"
        json_path.write_text(
            json.dumps(raw_context, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        src_typ = tpl_dir / "resume" / "default.typ"
        if not src_typ.is_file():
            src_typ = templates_root() / "resume" / "default.typ"
        typ_path = out_dir / "resume_tailored.typ"
        shutil.copy2(src_typ, typ_path)
        _compile_typst(typ_path, pdf_path)
    else:
        env = _build_jinja_env(tpl_dir)
        template = env.get_template("resume_ats.tex")
        context = _escape_context(
            profile,
            rendered_roles,
            rendered_education,
            rendered_projects,
            summary,
        )
        tex_path = out_dir / "resume_tailored.tex"
        tex_path.write_text(template.render(**context), encoding="utf-8")
        _compile_latex(tex_path, pdf_path)

    qa_report = inspect_pdf(
        pdf_path,
        expected_name=profile.identity.full_name,
        expected_email=profile.identity.email,
        max_pages=max_pages,
    )

    docx_path: Path | None = None
    if write_docx:
        docx_path = out_dir / "resume_tailored.docx"
        _write_docx(docx_path, profile, rendered_roles, rendered_education, rendered_projects)

    diff_report_path = out_dir / "diff_report.md"
    _write_diff_report(
        diff_report_path,
        job,
        evidence_map,
        fact_report,
        qa_report,
        pdf_backend=backend,
        active_corrections=active_corrections,
    )

    return BuildArtifacts(
        out_dir=out_dir,
        tex_path=tex_path,
        pdf_path=pdf_path,
        docx_path=docx_path,
        evidence_map_path=evidence_map_path,
        diff_report_path=diff_report_path,
        fact_guard=fact_report,
        pdf_qa=qa_report,
        pdf_backend=backend,
        json_path=json_path,
        typ_path=typ_path,
    )
