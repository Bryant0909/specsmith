"""Unit tests for Merkle CAS cache, Run Store, Immutable Ledger, Ephemeral, and LRU Image GC."""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

import pytest

from specsmith.core.cache import (
    ImmutableLedgerError,
    SpecSmithCache,
    sha256_file,
    stage0_key,
    stage1_key,
    stage2_page_key,
    stage3_chunk_key,
)
from specsmith.core.schemas import GateDecision, GateStatus, StageGateReport


def test_merkle_keys_isolate_packages_and_share_stage2_pages() -> None:
    s0 = stage0_key("abc123", "0.1", "5.0", "0.11")
    s1_lqfp64 = stage1_key(s0, "datasheet.pinout", "0.1.0", {"package": "LQFP64"})
    s1_lqfp100 = stage1_key(s0, "datasheet.pinout", "0.1.0", {"package": "LQFP100"})
    assert s1_lqfp64 != s1_lqfp100

    # Stage 2 page key is per-page, so both packages share parsed page 45 cleanly!
    p45_a = stage2_page_key("abc123", 45, "table", "pdfplumber", "0.11", 300)
    p45_b = stage2_page_key("abc123", 45, "table", "pdfplumber", "0.11", 300)
    p45_docling = stage2_page_key("abc123", 45, "table", "docling", "2.15", 300)
    assert p45_a == p45_b
    assert p45_a != p45_docling

    # Stage 3 chunk key changes when model_id or prompt changes
    c1 = stage3_chunk_key([p45_a], "datasheet.pinout", "0.1.0", "sch", "pr1", "ollama", "qwen2.5vl:7b", "map1")
    c2 = stage3_chunk_key([p45_a], "datasheet.pinout", "0.1.0", "sch", "pr2", "ollama", "qwen2.5vl:7b", "map1")
    assert c1 != c2


def test_cache_permissions_atomic_roundtrip_and_sha256_file(tmp_path: Path) -> None:
    sample = tmp_path / "sample.bin"
    sample.write_bytes(b"hello specsmith")
    assert len(sha256_file(sample)) == 64

    cache = SpecSmithCache(tmp_path / ".specsmith_cache", max_cache_size_mb=16)
    if os.name == "posix":
        mode = stat.S_IMODE(cache.root.stat().st_mode)
        assert mode == 0o700

    report = StageGateReport(stage=0, status=GateStatus.PASS, risk_score=0.0)
    cache.put_model("key_report", report)
    assert cache.has_object("key_report", ext=".json")
    loaded = cache.get_model("key_report", StageGateReport)
    assert loaded is not None
    assert loaded.stage == 0
    assert loaded.status == GateStatus.PASS


def test_immutable_gate_decision_ledger(tmp_path: Path) -> None:
    cache = SpecSmithCache(tmp_path / ".specsmith_cache")
    report = StageGateReport(stage=1, status=GateStatus.PASS)
    cache.write_gate_report("run-001", report)
    assert cache.read_gate_report("run-001", 1) is not None

    decision = GateDecision(
        run_id="run-001",
        stage=1,
        verdict="PASS",
        decided_by="deterministic_gate",
        gate_report_sha256="deadbeef",
        evidence_summary="All Stage 1 checks passed.",
    )
    cache.commit_gate_decision(decision)
    read_back = cache.read_gate_decision("run-001", 1)
    assert read_back is not None
    assert read_back.verdict == "PASS"

    with pytest.raises(ImmutableLedgerError):
        cache.commit_gate_decision(decision)


def test_lru_image_first_eviction_and_purge(tmp_path: Path) -> None:
    # Configure tiny 1 MB quota (bypassing settings min by directly testing SpecSmithCache)
    cache = SpecSmithCache(tmp_path / ".specsmith_cache", max_cache_size_mb=1)
    cache.max_cache_size_bytes = 1024  # 1 KB cap for fast deterministic test

    # Store 1 JSON object (200 bytes) + 2 PNG images (600 bytes each) -> exceeds 1024 B!
    json_path = cache.put_bytes("json_keep", b"x" * 200, ext=".json")
    old_png = cache.put_bytes("img_old", b"a" * 600, ext=".png")
    # Ensure distinct mtimes
    old_mtime = time.time() - 100
    os.utime(old_png, (old_mtime, old_mtime))

    new_png = cache.put_bytes("img_new", b"b" * 600, ext=".png")

    # Old PNG must be evicted first while JSON & newest PNG survive!
    assert not old_png.exists()
    assert json_path.exists()
    assert new_png.exists()

    status = cache.status()
    assert status.image_count == 1
    assert status.json_count == 1

    # Explicit `--images-only` purge frees PNGs while preserving JSON
    purged = cache.purge(images_only=True)
    assert purged.deleted_files == 1
    assert json_path.exists()
    assert not new_png.exists()


def test_ephemeral_mode_wipes_temp_dir_on_exit(tmp_path: Path) -> None:
    with SpecSmithCache(tmp_path / "unused", ephemeral=True) as cache:
        root = cache.root
        cache.put_bytes("secret_nda_page", b"confidential", ext=".png")
        assert root.exists()
    assert not root.exists()
