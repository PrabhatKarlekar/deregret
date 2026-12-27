"""Minimal 127.0.0.1-only local Review UI (stdlib http.server, zero external deps/CDNs)."""

from __future__ import annotations

import hmac
import html
import json
import mimetypes
import re
import secrets
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from jobagent.db import connect_db, initialize_db
from jobagent.learning.qa_retriever import upsert_qa_entry
from jobagent.models import ApplicationStatus
from jobagent.tracker import build_funnel_report, record_application_status

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_ARTIFACT_KINDS: dict[str, tuple[str, ...]] = {
    "pdf": ("resume_tailored.pdf",),
    "diff": ("diff_report.md",),
    "audit": ("fill_audit.json",),
    "checklist": ("review_checklist.md",),
    "screenshot": ("screenshots/final_review.png", "screenshots/step5_review.png"),
}
_JOB_PATH_RE = re.compile(r"^/job/(\d+)$")
_ARTIFACT_PATH_RE = re.compile(r"^/artifact/(\d+)/([a-z_]+)$")
_STYLE = (
    "body{font-family:system-ui,-apple-system,sans-serif;max-width:1080px;margin:24px auto;"
    "padding:0 16px;background:#0f172a;color:#e2e8f0;line-height:1.45}"
    "a{color:#7dd3fc}table{width:100%;border-collapse:collapse;margin:14px 0}"
    "th,td{padding:8px 10px;border-bottom:1px solid #334155;text-align:left}"
    "th{color:#94a3b8;font-size:12px;text-transform:uppercase}"
    ".card{background:#1e293b;border:1px solid #334155;border-radius:10px;"
    "padding:16px;margin:14px 0}"
    ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px}"
    ".stat{background:#0f172a;border:1px solid #334155;border-radius:8px;padding:10px}"
    ".stat b{display:block;font-size:20px;color:#38bdf8}"
    "pre{background:#020617;padding:12px;border-radius:8px;overflow:auto;max-height:360px;"
    "white-space:pre-wrap;font-size:12px}"
    "input,select,textarea{width:100%;box-sizing:border-box;padding:8px;border-radius:6px;"
    "border:1px solid #475569;background:#0f172a;color:#f8fafc;margin:4px 0 10px}"
    "button{background:#0284c7;color:#fff;border:0;padding:8px 14px;border-radius:6px;"
    "cursor:pointer;font-weight:600}"
    ".pill{display:inline-block;padding:2px 8px;border-radius:99px;"
    "background:#334155;font-size:12px}"
)


def validate_loopback_host(host: str) -> str:
    """Refuse binding the Review UI to any non-loopback address."""
    cleaned = host.strip().lower()
    if cleaned not in LOOPBACK_HOSTS:
        raise ValueError(f"Refusing non-loopback bind host {host!r} (use 127.0.0.1).")
    return cleaned


@dataclass(slots=True)
class UiState:
    db_path: Path
    apps_dir: Path
    csrf_token: str


def _resolve_job_artifact(
    db_path: Path, apps_dir: Path, job_id: int, kind: str
) -> Path | None:
    candidates = _ARTIFACT_KINDS.get(kind)
    if not candidates:
        return None
    root = apps_dir.resolve()
    conn = connect_db(db_path)
    try:
        rv = conn.execute(
            "SELECT pdf_path FROM resume_versions WHERE job_id = ? ORDER BY id DESC LIMIT 1",
            (job_id,),
        ).fetchone()
    finally:
        conn.close()
    if rv is None or not rv["pdf_path"]:
        return None
    packet_dir = Path(str(rv["pdf_path"])).resolve().parent
    if not packet_dir.is_relative_to(root):
        return None
    for rel in candidates:
        target = (packet_dir / rel).resolve()
        if target.is_relative_to(root) and target.is_file():
            return target
    return None


def _page_shell(title: str, body: str) -> bytes:
    esc_title = html.escape(title)
    doc = (
        f"<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{esc_title}</title><style>{_STYLE}</style></head>"
        f"<body><p><a href='/'>← Deregret Review Queue</a></p>{body}</body></html>"
    )
    return doc.encode("utf-8")


def _render_dashboard(state: UiState) -> bytes:
    conn = connect_db(state.db_path)
    try:
        rep = build_funnel_report(conn)
        rows = conn.execute(
            """
            SELECT id, company, title, location, status, llm_fit_score, ats_type
            FROM jobs
            WHERE status IN (
                'PREPARED', 'SHORTLISTED', 'REVIEW_QUEUE', 'NEEDS_USER',
                'SUBMITTED_PENDING', 'APPLIED', 'OA', 'SCREEN', 'INTERVIEW', 'OFFER'
            )
            ORDER BY CASE status
                WHEN 'PREPARED' THEN 1
                WHEN 'NEEDS_USER' THEN 2
                WHEN 'SUBMITTED_PENDING' THEN 3
                WHEN 'SHORTLISTED' THEN 4
                WHEN 'REVIEW_QUEUE' THEN 5
                WHEN 'OFFER' THEN 6
                WHEN 'INTERVIEW' THEN 7
                WHEN 'SCREEN' THEN 8
                WHEN 'OA' THEN 9
                ELSE 10 END,
                COALESCE(llm_fit_score, -1) DESC, id DESC
            LIMIT 150
            """
        ).fetchall()
    finally:
        conn.close()

    f = rep.outcome_funnel
    r = rep.conversion_rates
    cards = (
        "<div class='card'><h1>Deregret Local Review UI</h1>"
        "<div class='grid'>"
        f"<div class='stat'><b>{f['APPLIED_TOTAL']}</b>Applied Total</div>"
        f"<div class='stat'><b>{f['OA']} ({r['oa_rate']}%)</b>OA+</div>"
        f"<div class='stat'><b>{f['SCREEN']} ({r['screen_rate']}%)</b>Screen+</div>"
        f"<div class='stat'><b>{f['INTERVIEW']} ({r['interview_rate']}%)</b>Interview+</div>"
        f"<div class='stat'><b>{f['OFFER']} ({r['offer_rate']}%)</b>Offer</div>"
        f"<div class='stat'><b>{rep.by_status.get('PREPARED', 0)}</b>Prepared</div>"
        "</div></div>"
    )
    tr_html = []
    for row in rows:
        jid = int(row["id"])
        score = html.escape(str(row["llm_fit_score"])) if row["llm_fit_score"] is not None else "-"
        tr_html.append(
            "<tr>"
            f"<td><a href='/job/{jid}'>JOB-{jid:04d}</a></td>"
            f"<td>{html.escape(str(row['company']))}</td>"
            f"<td>{html.escape(str(row['title']))}</td>"
            f"<td><span class='pill'>{html.escape(str(row['status']))}</span></td>"
            f"<td>{score}</td>"
            f"<td>{html.escape(str(row['ats_type'] or '-'))}</td>"
            "</tr>"
        )
    table = (
        "<div class='card'><h2>Actionable & Active Applications</h2>"
        "<table><thead><tr><th>ID</th><th>Company</th><th>Title</th>"
        "<th>Status</th><th>Score</th><th>ATS</th></tr></thead><tbody>"
        + "".join(tr_html)
        + "</tbody></table></div>"
    )
    return _page_shell("Deregret Review Queue", cards + table)


def _render_job_detail(state: UiState, job_id: int) -> bytes | None:
    conn = connect_db(state.db_path)
    try:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        app_row = conn.execute("SELECT * FROM applications WHERE job_id = ?", (job_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None

    esc_csrf = html.escape(state.csrf_token)
    header = (
        f"<div class='card'><h1>JOB-{job_id:04d}: {html.escape(str(row['company']))} — "
        f"{html.escape(str(row['title']))}</h1>"
        f"<p><span class='pill'>{html.escape(str(row['status']))}</span> · "
        f"{html.escape(str(row['location'] or 'unknown'))} · "
        f"{html.escape(str(row['ats_type'] or '-'))}</p>"
        f"<p><a href='{html.escape(str(row['canonical_apply_url']))}' "
        "rel='noopener noreferrer'>Open Posting URL</a></p>"
    )
    if app_row and app_row["submission_evidence"]:
        header += (
            f"<p><strong>Evidence:</strong> "
            f"{html.escape(str(app_row['submission_evidence']))}</p>"
        )
    header += "</div>"

    artifact_links = []
    text_previews = []
    for kind, label in (
        ("pdf", "Tailored PDF"),
        ("screenshot", "Review Screenshot"),
        ("diff", "diff_report.md"),
        ("audit", "fill_audit.json"),
        ("checklist", "review_checklist.md"),
    ):
        found = _resolve_job_artifact(state.db_path, state.apps_dir, job_id, kind)
        if found is None:
            continue
        artifact_links.append(f"<a href='/artifact/{job_id}/{kind}'>{html.escape(label)}</a>")
        if kind in {"diff", "audit", "checklist"}:
            preview = found.read_text(encoding="utf-8", errors="replace")[:12_000]
            text_previews.append(
                f"<div class='card'><h3>{html.escape(label)}</h3>"
                f"<pre>{html.escape(preview)}</pre></div>"
            )
    art_card = (
        "<div class='card'><h2>Artifacts</h2><p>"
        + (" · ".join(artifact_links) if artifact_links else "No prepared artifacts yet.")
        + "</p></div>"
    )

    status_opts = "".join(
        f"<option value='{s.value}'>{s.value}</option>"
        for s in (
            ApplicationStatus.APPLIED,
            ApplicationStatus.SUBMITTED_PENDING,
            ApplicationStatus.OA,
            ApplicationStatus.SCREEN,
            ApplicationStatus.INTERVIEW,
            ApplicationStatus.OFFER,
            ApplicationStatus.REJECTED,
            ApplicationStatus.WITHDRAWN,
            ApplicationStatus.NEEDS_USER,
        )
    )
    track_form = (
        "<div class='card'><h2>Update Status & Evidence</h2>"
        "<form method='post' action='/api/track'>"
        f"<input type='hidden' name='csrf_token' value='{esc_csrf}' />"
        f"<input type='hidden' name='job_id' value='{job_id}' />"
        f"<label>Status</label><select name='status'>{status_opts}</select>"
        "<label>Confirmation Evidence (required for APPLIED)</label>"
        "<input name='evidence' placeholder='Confirmation ID / URL' />"
        "<label>Follow-Up Date (YYYY-MM-DD)</label><input name='follow_up' />"
        "<button type='submit'>Save Status</button></form></div>"
    )
    qa_form = (
        "<div class='card'><h2>Save Verified Q&amp;A Answer (SQLite qa_bank)</h2>"
        "<form method='post' action='/api/qa'>"
        f"<input type='hidden' name='csrf_token' value='{esc_csrf}' />"
        f"<input type='hidden' name='job_id' value='{job_id}' />"
        "<label>Screening Question</label><input name='question' required />"
        "<label>Verified Approved Answer</label>"
        "<textarea name='answer' rows='3' required></textarea>"
        "<label>Category</label><select name='category'>"
        "<option value='technical'>technical</option>"
        "<option value='behavioral'>behavioral</option>"
        "<option value='logistics'>logistics</option>"
        "<option value='sensitive_always_ask'>sensitive_always_ask</option></select>"
        "<button type='submit'>Save Verified Answer</button></form></div>"
    )
    return _page_shell(
        f"JOB-{job_id:04d}",
        header + art_card + track_form + qa_form + "".join(text_previews),
    )


def _make_handler(state: UiState) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, code: int, body: bytes, content_type: str = "text/html; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/":
                self._send(200, _render_dashboard(state))
                return
            if path == "/health":
                self._send(200, b'{"status":"ok"}', "application/json")
                return
            m_job = _JOB_PATH_RE.match(path)
            if m_job:
                body = _render_job_detail(state, int(m_job.group(1)))
                if body is None:
                    self._send(404, b"Job not found", "text/plain; charset=utf-8")
                else:
                    self._send(200, body)
                return
            m_art = _ARTIFACT_PATH_RE.match(path)
            if m_art:
                target = _resolve_job_artifact(
                    state.db_path, state.apps_dir, int(m_art.group(1)), m_art.group(2)
                )
                if target is None:
                    self._send(404, b"Artifact not found", "text/plain; charset=utf-8")
                    return
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                self._send(200, target.read_bytes(), ctype)
                return
            self._send(404, b"Not found", "text/plain; charset=utf-8")

        def _read_post_params(self) -> dict[str, str]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0 or length > 65_536:
                raise ValueError("Invalid request body size.")
            raw = self.rfile.read(length).decode("utf-8")
            ctype = (self.headers.get("Content-Type") or "").lower()
            if "application/json" in ctype:
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise ValueError("Expected JSON object.")
                return {str(k): str(v) for k, v in parsed.items()}
            form = parse_qs(raw, keep_blank_values=True)
            return {k: (v[0] if v else "") for k, v in form.items()}

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path not in {"/api/track", "/api/qa"}:
                self._send(404, b"Not found", "text/plain; charset=utf-8")
                return
            try:
                params = self._read_post_params()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send(400, str(exc).encode("utf-8"), "text/plain; charset=utf-8")
                return

            supplied_csrf = self.headers.get("X-CSRF-Token") or params.get("csrf_token", "")
            if not hmac.compare_digest(supplied_csrf, state.csrf_token):
                self._send(403, b"Invalid CSRF token", "text/plain; charset=utf-8")
                return

            conn = connect_db(state.db_path)
            try:
                if path == "/api/track":
                    parsed_status = ApplicationStatus(params.get("status", "").upper())
                    jid, effective = record_application_status(
                        conn,
                        job_ref=params.get("job_id", ""),
                        status=parsed_status,
                        evidence=params.get("evidence", ""),
                        follow_up_date=params.get("follow_up") or None,
                    )
                    payload = json.dumps({"job_id": jid, "status": effective.value}).encode("utf-8")
                    self._send(200, payload, "application/json")
                    return

                entry_id = upsert_qa_entry(
                    conn,
                    question=params.get("question", ""),
                    approved_answer=params.get("answer", ""),
                    category=params.get("category") or "technical",
                    verified_by_user=True,
                )
                payload = json.dumps({"qa_id": entry_id, "verified": True}).encode("utf-8")
                self._send(200, payload, "application/json")
            except (ValueError, LookupError) as exc:
                self._send(400, str(exc).encode("utf-8"), "text/plain; charset=utf-8")
            finally:
                conn.close()

    return _Handler


def create_review_server(
    *,
    db_path: Path,
    apps_dir: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    csrf_token: str | None = None,
) -> tuple[ThreadingHTTPServer, UiState]:
    """Build loopback-only ThreadingHTTPServer bound strictly to 127.0.0.1/localhost/::1."""
    safe_host = validate_loopback_host(host)
    initialize_db(db_path)
    state = UiState(
        db_path=db_path,
        apps_dir=apps_dir,
        csrf_token=csrf_token or secrets.token_urlsafe(32),
    )
    server = ThreadingHTTPServer((safe_host, port), _make_handler(state))
    return server, state
