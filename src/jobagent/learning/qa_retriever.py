"""Semantic + exact verified Q&A retrieval backed by SQLite `qa_bank` (zero pickle)."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from jobagent.apply.base import fold_unicode
from jobagent.match.embed_filter import EmbedFn, cosine_similarity

DEFAULT_SIMILARITY_THRESHOLD = 0.88
_NON_WORD_TRAIL_RE = re.compile(r"[*?!.:;,]+$")


@dataclass(frozen=True, slots=True)
class QaMatch:
    entry_id: int
    question_normalized: str
    approved_answer: str
    similarity: float
    scope: str
    category: str


def normalize_question(text: str) -> str:
    """Accent-fold, lowercase, collapse whitespace, and strip trailing form markers."""
    folded = fold_unicode(text)
    cleaned = _NON_WORD_TRAIL_RE.sub("", folded).strip()
    return re.sub(r"\s+", " ", cleaned)


def _encode_vector(vec: list[float] | None) -> bytes:
    if not vec:
        return b""
    return np.asarray(vec, dtype=np.float32).tobytes()


def _decode_vector(blob: bytes | None) -> list[float]:
    if not blob:
        return []
    return np.frombuffer(blob, dtype=np.float32).tolist()


def upsert_qa_entry(
    conn: sqlite3.Connection,
    *,
    question: str,
    approved_answer: str,
    embed_fn: EmbedFn | None = None,
    scope: str = "global",
    category: str = "technical",
    verified_by_user: bool = True,
) -> int:
    """Insert or update one Q&A entry in SQLite `qa_bank` using compact float32 blobs."""
    q_norm = normalize_question(question)
    ans = approved_answer.strip()
    if not q_norm:
        raise ValueError("Question text cannot be empty.")
    if not ans:
        raise ValueError("Approved answer cannot be empty.")

    vec_blob = _encode_vector(embed_fn(q_norm) if embed_fn is not None else None)
    existing = conn.execute(
        "SELECT id, question_embedding FROM qa_bank WHERE question_normalized = ? AND scope = ?",
        (q_norm, scope),
    ).fetchone()
    with conn:
        if existing is not None:
            blob_to_store = vec_blob if vec_blob else bytes(existing["question_embedding"] or b"")
            conn.execute(
                """
                UPDATE qa_bank
                SET approved_answer = ?, category = ?, verified_by_user = ?,
                    question_embedding = ?, last_used_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (ans, category, int(verified_by_user), blob_to_store, int(existing["id"])),
            )
            return int(existing["id"])

        cur = conn.execute(
            """
            INSERT INTO qa_bank (
                question_normalized, question_embedding, approved_answer,
                scope, category, verified_by_user
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (q_norm, vec_blob, ans, scope, category, int(verified_by_user)),
        )
        return int(cur.lastrowid)


def sync_answer_bank_json(
    conn: sqlite3.Connection,
    answer_bank_path: Path,
    *,
    embed_fn: EmbedFn | None = None,
) -> int:
    """Import verified entries from `master/answer_bank.json` into SQLite `qa_bank`."""
    if not answer_bank_path.is_file():
        return 0
    raw = json.loads(answer_bank_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("answer_bank.json must contain a JSON array.")

    imported = 0
    for item in raw:
        if not isinstance(item, dict):
            continue
        if not item.get("verified_by_user", False):
            continue
        question = str(item.get("question_normalized", "")).strip()
        answer = str(item.get("approved_answer", "")).strip()
        if not question or not answer:
            continue
        scope = str(item.get("scope") or "global")
        category = str(item.get("category") or "technical")
        q_norm = normalize_question(question)
        existing = conn.execute(
            "SELECT question_embedding FROM qa_bank WHERE question_normalized = ? AND scope = ?",
            (q_norm, scope),
        ).fetchone()
        has_vec = bool(existing and existing["question_embedding"])
        use_embed = embed_fn if (embed_fn is not None and not has_vec) else None
        upsert_qa_entry(
            conn,
            question=question,
            approved_answer=answer,
            embed_fn=use_embed,
            scope=scope,
            category=category,
            verified_by_user=True,
        )
        imported += 1
    return imported


def retrieve_verified_answer(
    conn: sqlite3.Connection,
    question: str,
    *,
    embed_fn: EmbedFn | None = None,
    min_similarity: float = DEFAULT_SIMILARITY_THRESHOLD,
    scope: str | None = None,
) -> QaMatch | None:
    """Return exact or high-confidence semantic match from verified `qa_bank` rows only.

    Safety rule: `sensitive_always_ask` entries NEVER match fuzzily via embeddings —
    only exact normalized equality is allowed.
    """
    q_norm = normalize_question(question)
    if not q_norm:
        return None

    scope_sql = " AND scope = ?" if scope else ""
    params: tuple[object, ...] = (q_norm, scope) if scope else (q_norm,)
    exact = conn.execute(
        f"""
        SELECT id, question_normalized, approved_answer, scope, category
        FROM qa_bank
        WHERE verified_by_user = 1 AND question_normalized = ?{scope_sql}
        ORDER BY id DESC LIMIT 1
        """,  # noqa: S608 — fixed internal SQL clause
        params,
    ).fetchone()
    if exact is not None:
        with conn:
            conn.execute(
                "UPDATE qa_bank SET last_used_at = CURRENT_TIMESTAMP WHERE id = ?",
                (int(exact["id"]),),
            )
        return QaMatch(
            entry_id=int(exact["id"]),
            question_normalized=str(exact["question_normalized"]),
            approved_answer=str(exact["approved_answer"]),
            similarity=1.0,
            scope=str(exact["scope"]),
            category=str(exact["category"] or "technical"),
        )

    if embed_fn is None:
        return None

    query_vec = embed_fn(q_norm)
    cand_params: tuple[object, ...] = (scope,) if scope else ()
    rows = conn.execute(
        f"""
        SELECT id, question_normalized, question_embedding, approved_answer, scope, category
        FROM qa_bank
        WHERE verified_by_user = 1
          AND COALESCE(category, '') != 'sensitive_always_ask'{scope_sql}
        """,  # noqa: S608 — fixed internal SQL clause
        cand_params,
    ).fetchall()

    best_match: QaMatch | None = None
    best_sim = min_similarity
    for row in rows:
        vec = _decode_vector(row["question_embedding"])
        if not vec:
            continue
        sim = cosine_similarity(query_vec, vec)
        if sim >= best_sim:
            best_sim = sim
            best_match = QaMatch(
                entry_id=int(row["id"]),
                question_normalized=str(row["question_normalized"]),
                approved_answer=str(row["approved_answer"]),
                similarity=sim,
                scope=str(row["scope"]),
                category=str(row["category"] or "technical"),
            )

    if best_match is not None:
        with conn:
            conn.execute(
                "UPDATE qa_bank SET last_used_at = CURRENT_TIMESTAMP WHERE id = ?",
                (best_match.entry_id,),
            )
    return best_match
