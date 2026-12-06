"""Verified-only SFT dataset recorder and ChatML JSONL exporter for free local LoRA fine-tuning."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from specsmith.core.cache import SpecSmithCache
from specsmith.providers.base import UNTRUSTED_DATA_SYSTEM_GUARD

FLYWHEEL_FILENAME = "verified_sample.json"

DEFAULT_SFT_SYSTEM_PROMPT = (
    f"{UNTRUSTED_DATA_SYSTEM_GUARD}\n\n"
    "You are SpecSmith, a zero-hallucination structured PDF document extractor. "
    "Extract ONLY facts grounded in the provided document pages and emit strictly valid JSON."
)


class VerifiedFlywheelSample(BaseModel):
    """Single Stage-4-verified extraction sample eligible for LoRA/SFT training export."""

    run_id: str
    specsmith_version: str
    profile_id: str
    source_file: str
    source_sha256: str
    page_markdowns: dict[int, str] = Field(default_factory=dict)
    extracted_json: dict[str, Any] = Field(default_factory=dict)
    validation_passed: bool
    error_count: int = Field(default=0, ge=0)
    conflict_count: int = Field(default=0, ge=0)
    verified_exact_count: int = Field(default=0, ge=0)
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @property
    def is_clean_gold(self) -> bool:
        """Strictly gate flywheel admission: passed=True, 0 errors, 0 cross-track conflicts."""
        return self.validation_passed and self.error_count == 0 and self.conflict_count == 0


class FlywheelExportStats(BaseModel):
    """Audit summary emitted by `specsmith dataset stats` and `specsmith dataset export`."""

    scanned_runs: int = Field(default=0, ge=0)
    exported_samples: int = Field(default=0, ge=0)
    skipped_unverified: int = Field(default=0, ge=0)
    skipped_duplicates: int = Field(default=0, ge=0)
    profiles_breakdown: dict[str, int] = Field(default_factory=dict)
    output_path: str | None = None


def record_verified_sample(
    cache: SpecSmithCache,
    sample: VerifiedFlywheelSample,
) -> Path | None:
    """Persist a Stage-4-verified gold sample into the run directory; refuse unverified samples."""
    if not sample.is_clean_gold:
        return None
    run_dir = cache.runs_dir / sample.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    target = run_dir / FLYWHEEL_FILENAME
    target.write_text(sample.model_dump_json(indent=2), encoding="utf-8")
    return target


def _iter_sample_files(cache_dir: Path) -> list[Path]:
    runs_dir = cache_dir / "runs"
    if not runs_dir.is_dir():
        return []
    return sorted(runs_dir.glob(f"*/{FLYWHEEL_FILENAME}"))


def _build_chatml_record(
    sample: VerifiedFlywheelSample,
    *,
    system_prompt: str,
) -> dict[str, Any]:
    page_blocks = [
        f"--- Page {pg} ---\n{md}"
        for pg, md in sorted(sample.page_markdowns.items())
        if md.strip()
    ]
    user_prompt = (
        f"Profile: {sample.profile_id}\n"
        f"Extract the verified structured JSON representation from the following pages:\n\n"
        + "\n\n".join(page_blocks)
    )
    assistant_payload = json.dumps(
        sample.extracted_json,
        ensure_ascii=False,
        sort_keys=True,
    )
    return {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
            {"role": "assistant", "content": assistant_payload},
        ],
        "metadata": {
            "run_id": sample.run_id,
            "profile_id": sample.profile_id,
            "source_sha256": sample.source_sha256,
            "verified_exact_count": sample.verified_exact_count,
            "specsmith_version": sample.specsmith_version,
        },
    }


def inspect_flywheel_stats(
    cache_dir: Path,
    *,
    profile_filter: str | None = None,
) -> FlywheelExportStats:
    """Scan cached runs and report how many clean verified samples are ready for SFT export."""
    files = _iter_sample_files(cache_dir)
    seen_keys: set[tuple[str, str]] = set()
    exported = 0
    skipped_unverified = 0
    skipped_dups = 0
    breakdown: Counter[str] = Counter()

    for path in files:
        try:
            sample = VerifiedFlywheelSample.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception:
            skipped_unverified += 1
            continue
        if profile_filter and sample.profile_id != profile_filter:
            continue
        if not sample.is_clean_gold or not sample.page_markdowns:
            skipped_unverified += 1
            continue
        dedup_key = (sample.source_sha256, sample.profile_id)
        if dedup_key in seen_keys:
            skipped_dups += 1
            continue
        seen_keys.add(dedup_key)
        exported += 1
        breakdown[sample.profile_id] += 1

    return FlywheelExportStats(
        scanned_runs=len(files),
        exported_samples=exported,
        skipped_unverified=skipped_unverified,
        skipped_duplicates=skipped_dups,
        profiles_breakdown=dict(sorted(breakdown.items())),
    )


def export_verified_dataset(
    cache_dir: Path,
    out_jsonl: Path,
    *,
    profile_filter: str | None = None,
    system_prompt: str | None = None,
) -> FlywheelExportStats:
    """Export deduplicated, Stage-4-verified gold samples into ChatML JSONL for LoRA SFT."""
    files = _iter_sample_files(cache_dir)
    sys_prompt = system_prompt or DEFAULT_SFT_SYSTEM_PROMPT
    seen_keys: set[tuple[str, str]] = set()
    records: list[dict[str, Any]] = []
    skipped_unverified = 0
    skipped_dups = 0
    breakdown: Counter[str] = Counter()

    for path in files:
        try:
            sample = VerifiedFlywheelSample.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception:
            skipped_unverified += 1
            continue
        if profile_filter and sample.profile_id != profile_filter:
            continue
        if not sample.is_clean_gold or not sample.page_markdowns:
            skipped_unverified += 1
            continue
        dedup_key = (sample.source_sha256, sample.profile_id)
        if dedup_key in seen_keys:
            skipped_dups += 1
            continue
        seen_keys.add(dedup_key)
        records.append(_build_chatml_record(sample, system_prompt=sys_prompt))
        breakdown[sample.profile_id] += 1

    out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with out_jsonl.open("w", encoding="utf-8") as handle:
        for rec in records:
            handle.write(json.dumps(rec, ensure_ascii=False) + "\n")

    return FlywheelExportStats(
        scanned_runs=len(files),
        exported_samples=len(records),
        skipped_unverified=skipped_unverified,
        skipped_duplicates=skipped_dups,
        profiles_breakdown=dict(sorted(breakdown.items())),
        output_path=str(out_jsonl),
    )
