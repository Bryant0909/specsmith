"""Merkle Content-Addressed Store (CAS), Run Store, Atomic Locks, and LRU Image-First GC."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Self, TypeVar

from filelock import FileLock
from pydantic import BaseModel

from specsmith.core.schemas import GateDecision, StageGateReport

ModelT = TypeVar("ModelT", bound=BaseModel)

IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp"})


class ImmutableLedgerError(RuntimeError):
    """Raised when attempting to overwrite an already-committed GateDecision."""


class CacheStatus(BaseModel):
    """Disk usage summary for SpecSmithCache."""

    root_dir: str
    total_bytes: int
    image_bytes: int
    json_bytes: int
    image_count: int
    json_count: int
    run_count: int
    max_cache_size_bytes: int


class PurgeResult(BaseModel):
    """Summary of evicted cache artifacts."""

    deleted_files: int
    freed_bytes: int


def sha256_bytes(data: bytes) -> str:
    """Compute SHA-256 hex digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Stream-compute SHA-256 hex digest of a file without loading it all into RAM."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def compute_merkle_key(namespace: str, payload: Mapping[str, Any]) -> str:
    """Deterministic Merkle composite key isolating parser/profile/param/model changes."""
    canonical = json.dumps(
        {"ns": namespace, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    ).encode("utf-8")
    return sha256_bytes(canonical)


def stage0_key(
    pdf_sha256: str,
    s0_version: str,
    pypdf_version: str,
    pdfplumber_version: str,
) -> str:
    return compute_merkle_key(
        "stage0",
        {
            "pdf_sha256": pdf_sha256,
            "s0_version": s0_version,
            "pypdf_version": pypdf_version,
            "pdfplumber_version": pdfplumber_version,
        },
    )


def stage1_key(
    s0_key: str,
    profile_id: str,
    profile_version: str,
    canonical_params: Mapping[str, Any],
    overrides: Mapping[str, Any] | None = None,
) -> str:
    return compute_merkle_key(
        "stage1",
        {
            "s0_key": s0_key,
            "profile_id": profile_id,
            "profile_version": profile_version,
            "params": canonical_params,
            "overrides": overrides or {},
        },
    )


def stage2_page_key(
    pdf_sha256: str,
    page_number: int,
    track: str,
    parser_id: str,
    parser_version: str,
    dpi: int,
    parser_opts: Mapping[str, Any] | None = None,
    ocr_model_id: str | None = None,
) -> str:
    return compute_merkle_key(
        "stage2_page",
        {
            "pdf_sha256": pdf_sha256,
            "page_number": page_number,
            "track": track,
            "parser_id": parser_id,
            "parser_version": parser_version,
            "dpi": dpi,
            "parser_opts": parser_opts or {},
            "ocr_model_id": ocr_model_id,
        },
    )


def stage3_chunk_key(
    s2_page_keys: list[str],
    profile_id: str,
    profile_version: str,
    schema_sha256: str,
    prompt_sha256: str,
    provider: str,
    model_id: str,
    mapping_hash: str,
    decoding_params: Mapping[str, Any] | None = None,
) -> str:
    return compute_merkle_key(
        "stage3_chunk",
        {
            "s2_page_keys": sorted(s2_page_keys),
            "profile_id": profile_id,
            "profile_version": profile_version,
            "schema_sha256": schema_sha256,
            "prompt_sha256": prompt_sha256,
            "provider": provider,
            "model_id": model_id,
            "mapping_hash": mapping_hash,
            "decoding_params": decoding_params or {},
        },
    )


class SpecSmithCache:
    """Content-addressed cache with 0700 isolation, atomic writes, ledger, and LRU image GC."""

    def __init__(
        self,
        cache_dir: Path,
        max_cache_size_mb: int = 2048,
        ephemeral: bool = False,
    ) -> None:
        self._ephemeral = ephemeral
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        if ephemeral:
            self._temp_dir = tempfile.TemporaryDirectory(prefix="specsmith_ephemeral_")
            self.root = Path(self._temp_dir.name)
        else:
            self.root = cache_dir

        self.max_cache_size_bytes = max_cache_size_mb * 1024 * 1024
        self.objects_dir = self.root / "objects"
        self.runs_dir = self.root / "runs"
        self.locks_dir = self.root / ".locks"

        for directory in (self.root, self.objects_dir, self.runs_dir, self.locks_dir):
            directory.mkdir(parents=True, exist_ok=True)
            self._chmod_owner_only(directory)

    @staticmethod
    def _chmod_owner_only(path: Path) -> None:
        if os.name == "posix":
            path.chmod(0o700)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.cleanup()

    def cleanup(self) -> None:
        """Delete temporary directory when running in --ephemeral mode."""
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None

    def _object_path(self, key: str, ext: str) -> Path:
        normalized_ext = ext if ext.startswith(".") else f".{ext}"
        shard = self.objects_dir / key[:2]
        shard.mkdir(parents=True, exist_ok=True)
        return shard / f"{key}{normalized_ext}"

    def _lock_for(self, lock_name: str) -> FileLock:
        safe = hashlib.sha256(lock_name.encode("utf-8")).hexdigest()[:16]
        return FileLock(str(self.locks_dir / f"{safe}.lock"))

    def _atomic_write_bytes(self, target: Path, data: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_suffix(f"{target.suffix}.{os.getpid()}.tmp")
        tmp_path.write_bytes(data)
        os.replace(tmp_path, target)

    def put_bytes(self, key: str, data: bytes, ext: str = ".bin") -> Path:
        """Atomically store binary artifact (e.g. PNG) in CAS and enforce disk quota."""
        target = self._object_path(key, ext)
        with self._lock_for(f"obj:{key}:{ext}"):
            self._atomic_write_bytes(target, data)
        self.enforce_quota(protected_paths={target})
        return target

    def get_bytes(self, key: str, ext: str = ".bin") -> bytes | None:
        target = self._object_path(key, ext)
        if not target.exists():
            return None
        os.utime(target, None)
        return target.read_bytes()

    def put_model(self, key: str, model: BaseModel) -> Path:
        """Atomically store a Pydantic model as canonical JSON in CAS."""
        raw = model.model_dump_json(indent=2).encode("utf-8")
        return self.put_bytes(key, raw, ext=".json")

    def get_model(self, key: str, model_cls: type[ModelT]) -> ModelT | None:
        raw = self.get_bytes(key, ext=".json")
        if raw is None:
            return None
        return model_cls.model_validate_json(raw)

    def has_object(self, key: str, ext: str = ".json") -> bool:
        return self._object_path(key, ext).exists()

    # --- Run Store & Immutable Gate Decision Ledger ---

    def run_dir(self, run_id: str) -> Path:
        path = self.runs_dir / run_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write_gate_report(self, run_id: str, report: StageGateReport) -> Path:
        """Persist a StageGateReport under runs/<run_id>/."""
        target = self.run_dir(run_id) / f"gate_{report.stage}_report.json"
        with self._lock_for(f"run:{run_id}:gate_{report.stage}_report"):
            self._atomic_write_bytes(target, report.model_dump_json(indent=2).encode("utf-8"))
        return target

    def read_gate_report(self, run_id: str, stage: int) -> StageGateReport | None:
        target = self.runs_dir / run_id / f"gate_{stage}_report.json"
        if not target.exists():
            return None
        return StageGateReport.model_validate_json(target.read_bytes())

    def commit_gate_decision(self, decision: GateDecision) -> Path:
        """Write an immutable GateDecision ledger entry; refuses silent overwrites."""
        target = self.run_dir(decision.run_id) / f"gate_{decision.stage}_decision.json"
        with self._lock_for(f"run:{decision.run_id}:gate_{decision.stage}_decision"):
            if target.exists():
                raise ImmutableLedgerError(
                    f"Gate decision for run '{decision.run_id}' stage {decision.stage} "
                    "is already committed and immutable."
                )
            self._atomic_write_bytes(target, decision.model_dump_json(indent=2).encode("utf-8"))
        return target

    def read_gate_decision(self, run_id: str, stage: int) -> GateDecision | None:
        target = self.runs_dir / run_id / f"gate_{stage}_decision.json"
        if not target.exists():
            return None
        return GateDecision.model_validate_json(target.read_bytes())

    # --- Quota & LRU Image-First Garbage Collection ---

    def _iter_object_files(self) -> list[Path]:
        if not self.objects_dir.exists():
            return []
        return [p for p in self.objects_dir.rglob("*") if p.is_file() and not p.name.endswith(".tmp")]

    def status(self) -> CacheStatus:
        """Return current cache disk consumption split by images vs JSON."""
        image_bytes = 0
        json_bytes = 0
        other_bytes = 0
        image_count = 0
        json_count = 0

        for path in self._iter_object_files():
            size = path.stat().st_size
            suffix = path.suffix.lower()
            if suffix in IMAGE_EXTENSIONS:
                image_bytes += size
                image_count += 1
            elif suffix == ".json":
                json_bytes += size
                json_count += 1
            else:
                other_bytes += size

        run_count = (
            sum(1 for p in self.runs_dir.iterdir() if p.is_dir())
            if self.runs_dir.exists()
            else 0
        )
        return CacheStatus(
            root_dir=str(self.root),
            total_bytes=image_bytes + json_bytes + other_bytes,
            image_bytes=image_bytes,
            json_bytes=json_bytes,
            image_count=image_count,
            json_count=json_count,
            run_count=run_count,
            max_cache_size_bytes=self.max_cache_size_bytes,
        )

    def enforce_quota(self, protected_paths: set[Path] | None = None) -> PurgeResult:
        """Evict oldest cached PNGs first (then JSON if needed) to stay under max_cache_size_mb."""
        protected = protected_paths or set()
        files = self._iter_object_files()
        total = sum(p.stat().st_size for p in files)
        if total <= self.max_cache_size_bytes:
            return PurgeResult(deleted_files=0, freed_bytes=0)

        # Priority 0: images first (cheap to re-render with pypdfium2); Priority 1: everything else.
        candidates = [p for p in files if p not in protected]
        candidates.sort(
            key=lambda p: (
                0 if p.suffix.lower() in IMAGE_EXTENSIONS else 1,
                p.stat().st_mtime,
            )
        )

        deleted = 0
        freed = 0
        for path in candidates:
            if total <= self.max_cache_size_bytes:
                break
            try:
                size = path.stat().st_size
                path.unlink()
                total -= size
                freed += size
                deleted += 1
            except FileNotFoundError:
                continue

        return PurgeResult(deleted_files=deleted, freed_bytes=freed)

    def purge(
        self,
        *,
        images_only: bool = False,
        older_than_days: float | None = None,
        include_runs: bool = False,
    ) -> PurgeResult:
        """Explicitly purge cached artifacts (e.g., `specsmith cache purge --images-only`)."""
        cutoff = None if older_than_days is None else time.time() - (older_than_days * 86400.0)
        deleted = 0
        freed = 0

        for path in self._iter_object_files():
            if images_only and path.suffix.lower() not in IMAGE_EXTENSIONS:
                continue
            stat = path.stat()
            if cutoff is not None and stat.st_mtime > cutoff:
                continue
            path.unlink()
            deleted += 1
            freed += stat.st_size

        if include_runs and not images_only and self.runs_dir.exists():
            for run_path in list(self.runs_dir.iterdir()):
                if not run_path.is_dir():
                    continue
                if cutoff is not None and run_path.stat().st_mtime > cutoff:
                    continue
                dir_bytes = sum(f.stat().st_size for f in run_path.rglob("*") if f.is_file())
                shutil.rmtree(run_path)
                deleted += 1
                freed += dir_bytes

        return PurgeResult(deleted_files=deleted, freed_bytes=freed)
