"""Deterministic anti-hallucination validator (`fact_guard`) for tailored resumes."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from jobagent.models import (
    MAX_BULLET_CHARS,
    Confidentiality,
    EvidenceMap,
    ExperienceBank,
    MasterProfile,
)

_METRIC_RE = re.compile(r"\b\d+(?:\.\d+)?%?(?:ms|s|x|k|m|b|gb|mb|tb|\+)?\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class FactGuardReport:
    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _extract_metrics(text: str) -> set[str]:
    return {m.lower() for m in _METRIC_RE.findall(text)}


def validate_tailored_resume(
    *,
    profile: MasterProfile,
    bank: ExperienceBank,
    evidence_map: EvidenceMap,
    rendered_roles: list[dict[str, object]],
    rendered_education: list[dict[str, str]],
    max_bullet_chars: int = MAX_BULLET_CHARS,
) -> FactGuardReport:
    """Hard-fail on unmapped bullets, do_not_share leaks, or altered facts/metrics."""
    errors: list[str] = []
    warnings: list[str] = []

    exp_by_id = {exp.id: exp for exp in bank.experiences}
    bullet_lookup = {
        (exp.id, bullet.id): (exp, bullet)
        for exp in bank.experiences
        for bullet in exp.bullets
    }

    # 1. Verify every EvidenceItem references an allowed master bullet and preserves metrics.
    mapped_bullets: set[str] = set()
    for item in evidence_map.items:
        pair = (item.source_exp_id, item.source_bullet_id)
        if pair not in bullet_lookup:
            errors.append(f"Unmapped evidence source: {pair[0]}/{pair[1]}")
            continue
        exp, src_bullet = bullet_lookup[pair]
        if src_bullet.confidentiality == Confidentiality.DO_NOT_SHARE:
            errors.append(f"Confidential bullet leaked: {pair[0]}/{pair[1]}")
            continue
        if len(item.generated_bullet) > max_bullet_chars:
            errors.append(
                f"Bullet {pair[1]} exceeds {max_bullet_chars} chars "
                f"({len(item.generated_bullet)} chars)."
            )
        allowed_text = " ".join([src_bullet.text, *exp.immutable_facts])
        new_metrics = _extract_metrics(item.generated_bullet) - _extract_metrics(allowed_text)
        if new_metrics:
            errors.append(
                f"Unverified numeric/metric token(s) in {pair[1]}: {', '.join(sorted(new_metrics))}"
            )
        mapped_bullets.add(item.generated_bullet.strip())

    # 2. Verify every rendered role matches master experience verbatim.
    for role in rendered_roles:
        role_id = str(role.get("id", ""))
        if role_id not in exp_by_id:
            errors.append(f"Unknown experience id rendered: {role_id!r}")
            continue
        exp = exp_by_id[role_id]
        for key, expected in (
            ("employer", exp.employer),
            ("title", exp.title),
            ("start_date", exp.start_date),
            ("end_date", exp.end_date),
        ):
            actual = str(role.get(key, ""))
            if actual != expected:
                errors.append(f"Role {role_id} mismatch on {key}: {actual!r} != {expected!r}")

        bullets = role.get("bullets", [])
        if isinstance(bullets, list):
            for b in bullets:
                if str(b).strip() not in mapped_bullets:
                    errors.append(f"Rendered bullet missing from evidence_map: {str(b)[:60]!r}")

    # 3. Verify every rendered education row exists verbatim.
    allowed_edu = {
        (e.degree, e.institution, e.graduation_year) for e in profile.education
    }
    for edu in rendered_education:
        tup = (
            str(edu.get("degree", "")),
            str(edu.get("institution", "")),
            str(edu.get("graduation_year", "")),
        )
        if tup not in allowed_edu:
            errors.append(f"Unverified education entry rendered: {tup!r}")

    if not evidence_map.items:
        warnings.append("No experience bullets selected for this resume.")

    return FactGuardReport(passed=not errors, errors=errors, warnings=warnings)
