"""Portable Candidate Wallet schema v1.0 (forward-compatible with W3C VCs via evidence_refs)."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import Field

from jobagent.models import (
    CandidateIdentity,
    CertificationEntry,
    Confidentiality,
    EducationEntry,
    ExperienceBank,
    ExperienceEntry,
    MasterProfile,
    ProjectEntry,
    PublicationEntry,
    SensitiveConfirmations,
    SkillsVerified,
    StrictModel,
)


class EvidenceRef(StrictModel):
    """Plain evidence pointer (SHA-256 of local PDF, URL, DOI, or DigiLocker hash)."""

    kind: Literal["sha256_file", "url", "doi", "credential_id"]
    value: str = Field(min_length=1)
    label: str = ""


class WalletExperienceItem(StrictModel):
    entry: ExperienceEntry
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)


class WalletEducationItem(StrictModel):
    entry: EducationEntry
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)


class WalletCertificationItem(StrictModel):
    entry: CertificationEntry
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)


class WalletQaItem(StrictModel):
    question_normalized: str = Field(min_length=1)
    approved_answer: str = Field(min_length=1)
    scope: str = "global"
    category: str = "technical"


class CandidateWalletV1(StrictModel):
    """Versioned, credential-free candidate wallet JSON (zero passwords/tokens)."""

    schema_version: Literal["1.0"] = "1.0"
    exported_at: str
    identity: CandidateIdentity
    sensitive_confirmations: SensitiveConfirmations
    skills_verified: SkillsVerified
    skill_categories: dict[str, list[str]] = Field(default_factory=dict)
    experiences: list[WalletExperienceItem] = Field(default_factory=list)
    education: list[WalletEducationItem] = Field(default_factory=list)
    projects: list[ProjectEntry] = Field(default_factory=list)
    publications: list[PublicationEntry] = Field(default_factory=list)
    certifications: list[WalletCertificationItem] = Field(default_factory=list)
    verified_answers: list[WalletQaItem] = Field(default_factory=list)


def compute_file_sha256(path: Path) -> str:
    """Return hex SHA-256 digest of a local evidence document (e.g., certificate/transcript)."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def export_candidate_wallet(
    profile: MasterProfile,
    bank: ExperienceBank,
    conn: sqlite3.Connection | None = None,
    *,
    include_do_not_share: bool = False,
) -> CandidateWalletV1:
    """Export clean Candidate Wallet v1.0 (excludes do_not_share and unverified QA by default)."""
    exps: list[WalletExperienceItem] = []
    for exp in bank.experiences:
        bullets = (
            list(exp.bullets)
            if include_do_not_share
            else [b for b in exp.bullets if b.confidentiality != Confidentiality.DO_NOT_SHARE]
        )
        refs = [
            EvidenceRef(kind="credential_id", value=b.evidence, label=b.id)
            for b in bullets
            if b.evidence.strip()
        ]
        exps.append(
            WalletExperienceItem(
                entry=exp.model_copy(update={"bullets": bullets}),
                evidence_refs=refs,
            )
        )

    projects = (
        list(profile.projects)
        if include_do_not_share
        else [p for p in profile.projects if p.confidentiality != Confidentiality.DO_NOT_SHARE]
    )

    verified_qa: list[WalletQaItem] = []
    if conn is not None:
        rows = conn.execute(
            """
            SELECT question_normalized, approved_answer, scope, category
            FROM qa_bank
            WHERE verified_by_user = 1
            ORDER BY id ASC
            """
        ).fetchall()
        verified_qa = [
            WalletQaItem(
                question_normalized=str(r["question_normalized"]),
                approved_answer=str(r["approved_answer"]),
                scope=str(r["scope"] or "global"),
                category=str(r["category"] or "technical"),
            )
            for r in rows
        ]

    return CandidateWalletV1(
        exported_at=datetime.now(UTC).isoformat(timespec="seconds"),
        identity=profile.identity,
        sensitive_confirmations=profile.sensitive_confirmations,
        skills_verified=profile.skills_verified,
        skill_categories=dict(profile.skill_categories),
        experiences=exps,
        education=[WalletEducationItem(entry=e) for e in profile.education],
        projects=projects,
        publications=list(profile.publications),
        certifications=[WalletCertificationItem(entry=c) for c in profile.certifications],
        verified_answers=verified_qa,
    )


def write_wallet_json(
    out_path: Path,
    wallet: CandidateWalletV1,
    *,
    forbidden_root: Path | None = None,
) -> Path:
    """Atomically write wallet JSON with owner-only 0600 permissions (blocks repo root)."""
    target = out_path.expanduser().resolve()
    if forbidden_root is not None:
        root = forbidden_root.resolve()
        if target == root or target.is_relative_to(root):
            raise ValueError(
                f"Refusing to write private candidate wallet inside code repo: {target}"
            )
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".wallet.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(wallet.model_dump(mode="json"), fh, indent=2, ensure_ascii=False)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return target
