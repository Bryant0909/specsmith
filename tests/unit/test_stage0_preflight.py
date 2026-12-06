"""Unit tests for Stage 0 PDF Forensic Preflight, typology classification, and DoS guardrails."""

from __future__ import annotations

from pathlib import Path

import pytest

from specsmith.config import SpecSmithSettings
from specsmith.core.cache import SpecSmithCache
from specsmith.core.preflight import PreflightError, _compute_garbled_ratio, run_preflight
from specsmith.core.schemas import EncryptionStatus, PageTypology
from tests.fixtures.pdf_factory import (
    build_edge_case_preflight_pdf,
    build_encrypted_pdf,
    build_mcu_datasheet_pdf,
)


def test_preflight_detects_all_edge_case_typologies_and_hidden_text(tmp_path: Path) -> None:
    pdf = build_edge_case_preflight_pdf(tmp_path / "edge_cases.pdf")
    cache = SpecSmithCache(tmp_path / ".cache")
    report = run_preflight(pdf, cache=cache)

    assert report.page_count == 5
    assert report.encryption == EncryptionStatus.NONE

    by_page = {p.page_number: p for p in report.pages}

    # Page 1: Rotated 90 deg + shifted CropBox + native vector text
    assert by_page[1].typology == PageTypology.NATIVE_VECTOR
    assert by_page[1].geometry.rotation == 90
    assert by_page[1].geometry.crop_box == (20.0, 30.0, 575.0, 812.0)

    # Page 2: Vector-outlined ("Phantom Blank") -> must forbid text-only trust!
    assert by_page[2].typology == PageTypology.VECTOR_OUTLINED
    assert by_page[2].forbid_text_only_trust is True

    # Page 3: Scanned raster-only -> must forbid text-only trust!
    assert by_page[3].typology == PageTypology.SCANNED_RASTER
    assert by_page[3].image_count >= 1
    assert by_page[3].forbid_text_only_trust is True

    # Page 4: Hidden Tr=3 + micro-font prompt injection detected!
    assert by_page[4].has_suspicious_hidden_text is True

    # Page 5: True blank page
    assert by_page[5].typology == PageTypology.BLANK

    # Second run hits Merkle cache cleanly
    cached = run_preflight(pdf, cache=cache)
    assert cached.source_sha256 == report.source_sha256
    assert cache.status().json_count == 1


def test_preflight_garbled_cmap_ratio_heuristic() -> None:
    assert _compute_garbled_ratio("Clean STM32 pinout text") == 0.0
    assert _compute_garbled_ratio("(cid:12)(cid:13)(cid:14)abc") >= 0.5
    assert _compute_garbled_ratio("\ue001\ue002\ufffd\ue003text") >= 0.5


def test_preflight_distinguishes_permissions_only_vs_locked_encryption(tmp_path: Path) -> None:
    raw_pdf = build_mcu_datasheet_pdf(tmp_path / "base.pdf")

    perm_only = build_encrypted_pdf(raw_pdf, tmp_path / "perm_only.pdf", user_password="")
    report_perm = run_preflight(perm_only)
    assert report_perm.encryption == EncryptionStatus.ENCRYPTED_PERMISSIONS_ONLY
    assert report_perm.page_count == 8

    # Policy allow_permission_locked=False rejects it
    with pytest.raises(PreflightError, match="permission-locked"):
        run_preflight(perm_only, settings=SpecSmithSettings(allow_permission_locked=False))

    # User-password-locked PDF reports ENCRYPTED_LOCKED when no password is supplied
    locked = build_encrypted_pdf(raw_pdf, tmp_path / "locked.pdf", user_password="topsecret")
    report_locked = run_preflight(locked)
    assert report_locked.encryption == EncryptionStatus.ENCRYPTED_LOCKED
    assert report_locked.page_count == 0

    # Supplying the password unlocks cleanly
    report_unlocked = run_preflight(locked, password="topsecret")
    assert report_unlocked.page_count == 8


def test_preflight_dos_and_magic_header_guardrails(tmp_path: Path) -> None:
    not_a_pdf = tmp_path / "fake.pdf"
    not_a_pdf.write_bytes(b"<html>not a pdf</html>")
    with pytest.raises(PreflightError, match="Invalid PDF magic"):
        run_preflight(not_a_pdf)

    with pytest.raises(PreflightError, match="not found"):
        run_preflight(tmp_path / "missing.pdf")

    mcu_pdf = build_mcu_datasheet_pdf(tmp_path / "mcu.pdf")
    with pytest.raises(PreflightError, match="max_pages"):
        run_preflight(mcu_pdf, settings=SpecSmithSettings(max_pages=3))
