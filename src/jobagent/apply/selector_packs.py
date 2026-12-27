"""Declarative YAML ATS selector-pack loader (shared contract with future browser extension)."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import Field

from jobagent.config import templates_root
from jobagent.models import StrictModel

SUPPORTED_SELECTOR_PACKS: tuple[str, ...] = ("greenhouse", "lever", "ashby", "workday")


class SelectorPack(StrictModel):
    """Strict non-PII declarative DOM selector map for one ATS vendor."""

    ats_type: str = Field(min_length=1)
    version: str = Field(min_length=1)
    host_patterns: list[str] = Field(min_length=1)
    resume_input: str = ""
    autofill_input_exclude: list[str] = Field(default_factory=list)
    active_step_selector: str = ""
    next_button: str = ""
    submit_button_guard: str = ""
    error_banner_selectors: list[str] = Field(default_factory=list)
    fields: dict[str, str] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


def selector_packs_dir(base_dir: Path | None = None) -> Path:
    """Return directory containing bundled YAML selector packs."""
    root = base_dir if base_dir is not None else templates_root()
    return root / "selector_packs"


def load_selector_pack(ats_type: str, *, base_dir: Path | None = None) -> SelectorPack:
    """Load and strictly validate one declarative ATS selector pack."""
    key = ats_type.strip().lower()
    if key not in SUPPORTED_SELECTOR_PACKS:
        allowed = ", ".join(SUPPORTED_SELECTOR_PACKS)
        raise ValueError(f"Unsupported selector pack {ats_type!r} (expected one of: {allowed}).")
    path = selector_packs_dir(base_dir) / f"{key}.yaml"
    if not path.is_file():
        raise FileNotFoundError(f"Selector pack file not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    pack = SelectorPack.model_validate(data)
    if pack.ats_type.lower() != key:
        raise ValueError(
            f"Selector pack {path.name} declared ats_type={pack.ats_type!r} (expected {key!r})."
        )
    return pack


def load_all_selector_packs(*, base_dir: Path | None = None) -> dict[str, SelectorPack]:
    """Load all bundled declarative ATS selector packs."""
    return {name: load_selector_pack(name, base_dir=base_dir) for name in SUPPORTED_SELECTOR_PACKS}
