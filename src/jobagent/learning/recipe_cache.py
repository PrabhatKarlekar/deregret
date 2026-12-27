"""Per-domain non-PII selector recipe cache stored under `$JOBAGENT_HOME/data/recipes/`."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

_SAFE_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,120}[a-z0-9])?$")


@dataclass(frozen=True, slots=True)
class DomainRecipe:
    domain: str
    ats_type: str = "unknown"
    selectors: dict[str, str] = field(default_factory=dict)
    step_hints: dict[str, str] = field(default_factory=dict)
    verified_count: int = 0
    updated_at: str = ""


def normalize_recipe_domain(raw_domain_or_url: str) -> str:
    """Extract and validate a safe lowercase hostname (blocks path traversal)."""
    cleaned = raw_domain_or_url.strip().lower()
    if "://" in cleaned:
        host = (urlparse(cleaned).hostname or "").lower()
    else:
        if any(ch in cleaned for ch in ("/", "\\", "?", "#")):
            raise ValueError(f"Unsafe or invalid recipe domain: {raw_domain_or_url!r}")
        host = cleaned.split(":", 1)[0]
    host = host.strip(".")
    if not host or ".." in host or not _SAFE_DOMAIN_RE.match(host):
        raise ValueError(f"Unsafe or invalid recipe domain: {raw_domain_or_url!r}")
    return host


def _recipe_path(recipes_dir: Path, raw_domain_or_url: str) -> tuple[str, Path]:
    domain = normalize_recipe_domain(raw_domain_or_url)
    target = (recipes_dir / f"{domain}.json").resolve()
    root = recipes_dir.resolve()
    if target.parent != root:
        raise ValueError(f"Recipe path escaped root directory: {domain!r}")
    return domain, target


def load_domain_recipe(recipes_dir: Path, raw_domain_or_url: str) -> DomainRecipe | None:
    """Load cached non-PII selector recipe for a portal domain, or None if missing."""
    domain, path = _recipe_path(recipes_dir, raw_domain_or_url)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return None
    return DomainRecipe(
        domain=str(data.get("domain") or domain),
        ats_type=str(data.get("ats_type") or "unknown"),
        selectors={str(k): str(v) for k, v in (data.get("selectors") or {}).items()},
        step_hints={str(k): str(v) for k, v in (data.get("step_hints") or {}).items()},
        verified_count=int(data.get("verified_count") or 0),
        updated_at=str(data.get("updated_at") or ""),
    )


def save_domain_recipe(recipes_dir: Path, recipe: DomainRecipe) -> Path:
    """Atomically write a non-PII domain recipe JSON with owner-only 0600 permissions."""
    domain, target = _recipe_path(recipes_dir, recipe.domain)
    recipes_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    payload = asdict(
        DomainRecipe(
            domain=domain,
            ats_type=recipe.ats_type,
            selectors=dict(recipe.selectors),
            step_hints=dict(recipe.step_hints),
            verified_count=recipe.verified_count,
            updated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
    )
    fd, tmp_name = tempfile.mkstemp(dir=str(recipes_dir), prefix=f".{domain}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return target


def record_verified_selector(
    recipes_dir: Path,
    raw_domain_or_url: str,
    *,
    field_key: str,
    selector: str,
    ats_type: str | None = None,
) -> DomainRecipe:
    """Merge a verified CSS selector into a domain recipe and increment verified_count."""
    domain = normalize_recipe_domain(raw_domain_or_url)
    existing = load_domain_recipe(recipes_dir, domain)
    selectors = dict(existing.selectors) if existing else {}
    selectors[field_key.strip()] = selector.strip()
    updated = DomainRecipe(
        domain=domain,
        ats_type=ats_type or (existing.ats_type if existing else "unknown"),
        selectors=selectors,
        step_hints=dict(existing.step_hints) if existing else {},
        verified_count=(existing.verified_count if existing else 0) + 1,
    )
    save_domain_recipe(recipes_dir, updated)
    return updated
