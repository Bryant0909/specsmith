"""Unit & Zero-LLM end-to-end integration tests for Stage 2 parsers (Table, Visual, VectorGeometry)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from specsmith.core.cache import SpecSmithCache
from specsmith.core.preflight import run_preflight
from specsmith.core.schemas import NormBBox
from specsmith.parsers.base import OptionalDependencyError
from specsmith.parsers.docling_parser import DoclingParser
from specsmith.parsers.pdfplumber_parser import PdfPlumberParser
from specsmith.parsers.vector_geometry_parser import VectorGeometryParser
from specsmith.parsers.visual_renderer import VisualRenderer
from specsmith.profiles.datasheet_pinout.rules import validate_pinout
from specsmith.profiles.datasheet_pinout.schemas import (
    ComponentPin,
    DatasheetPinoutResult,
    PackageFamily,
    PinType,
    VerificationStatus,
    VisualPinEntry,
)
from tests.fixtures.pdf_factory import build_edge_case_preflight_pdf, build_mcu_datasheet_pdf


def test_pdfplumber_parser_superscript_cleaning_footnotes_and_gap2_header_propagation(
    tmp_path: Path,
) -> None:
    pdf = build_mcu_datasheet_pdf(tmp_path / "mcu.pdf")
    cache = SpecSmithCache(tmp_path / ".cache")
    preflight = run_preflight(pdf, cache=cache)
    pages = {p.page_number: p for p in preflight.pages}

    parser = PdfPlumberParser(cache=cache, pdf_sha256=preflight.source_sha256)

    # Page 5: Pin Definitions Part 1 (has superscript `1` on VDD + bottom footnote)
    res_p5 = parser.parse_page(pdf, pages[5])
    assert res_p5.detected_headers == ["Pin", "Pin Name", "Type", "I/O Structure"]
    assert res_p5.inherited_headers is False
    # Superscript `1` stripped cleanly so VDD does NOT become VDD1!
    assert res_p5.raw_rows[1] == ["1", "VDD", "Power", "-"]
    assert len(res_p5.footnotes) == 1
    assert "100 nF" in res_p5.footnotes[0]
    assert "### Footnotes" in res_p5.markdown
    assert res_p5.telemetry.table_confidence >= 0.9

    # Page 7: Pin Definitions Part 2 (interrupted by Page 6 -> page_gap=2 -> inherits headers!)
    res_p7 = parser.parse_page(pdf, pages[7], prev_headers=res_p5.detected_headers, page_gap=2)
    assert res_p7.inherited_headers is True
    assert res_p7.raw_rows[0] == ["Pin", "Pin Name", "Type", "I/O Structure"]
    assert res_p7.raw_rows[1] == ["5", "PB0", "I/O", "FT"]
    assert res_p7.raw_rows[4] == ["8", "NRST", "Reset", "RST"]

    # Second run hits Merkle CAS cache
    res_p5_cached = parser.parse_page(pdf, pages[5])
    assert res_p5_cached.raw_rows == res_p5.raw_rows


def test_pdfplumber_detects_rotated_text_and_filters_micro_prompt_injection(tmp_path: Path) -> None:
    pdf = build_edge_case_preflight_pdf(tmp_path / "edge.pdf")
    preflight = run_preflight(pdf)
    pages = {p.page_number: p for p in preflight.pages}
    parser = PdfPlumberParser()

    # Page 1 has rotated vertical headers -> flags require_visual_assist
    res_p1 = parser.parse_page(pdf, pages[1])
    assert res_p1.telemetry.rotated_text_ratio > 0.15
    assert res_p1.telemetry.require_visual_assist is True

    # Page 4 has micro-font (<1.5pt) hidden prompt injection -> filtered out and flagged
    res_p4 = parser.parse_page(pdf, pages[4])
    assert res_p4.telemetry.hidden_text_detected is True
    assert "micro hidden prompt injection" not in res_p4.markdown


def test_visual_renderer_png_cache_and_roi_crop(tmp_path: Path) -> None:
    pdf = build_mcu_datasheet_pdf(tmp_path / "mcu.pdf")
    cache = SpecSmithCache(tmp_path / ".cache")
    preflight = run_preflight(pdf, cache=cache)
    p3 = preflight.pages[2]  # Page 3: LQFP8 diagram

    renderer = VisualRenderer(cache=cache, pdf_sha256=preflight.source_sha256)
    png_bytes, key = renderer.render_page(pdf, p3, dpi=150)
    assert key is not None
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    assert cache.status().image_count == 1

    # Cache hit returns identical PNG bytes
    cached_bytes, cached_key = renderer.render_page(pdf, p3, dpi=150)
    assert cached_key == key
    assert cached_bytes == png_bytes

    # Crop ROI using canonical NormBBox
    roi_bytes = renderer.crop_roi(png_bytes, NormBBox(x0=0.2, y0=0.2, x1=0.6, y1=0.6), pad_px=4)
    with Image.open(io.BytesIO(png_bytes)) as full_img, Image.open(io.BytesIO(roi_bytes)) as roi_img:
        assert roi_img.width < full_img.width
        assert roi_img.height < full_img.height


def test_vector_geometry_parser_zero_llm_lqfp8_and_bga12_end_to_end_stage4(
    tmp_path: Path,
) -> None:
    """Proves full ZERO-LLM Track A + Track B1 extraction passing Stage 4 cross-validation!"""
    pdf = build_mcu_datasheet_pdf(tmp_path / "mcu.pdf")
    preflight = run_preflight(pdf)
    pages = {p.page_number: p for p in preflight.pages}

    vec_parser = VectorGeometryParser()

    # 1) Track B1: Zero-LLM LQFP8 Perimeter Vector Diagram (Page 3)
    lqfp_diag = vec_parser.parse_diagram_page(pdf, pages[3], package_family=PackageFamily.LQFP)
    assert lqfp_diag.method == "linear_perimeter"
    assert lqfp_diag.geometry_confidence == 1.0
    assert len(lqfp_diag.entries) == 8
    diag_map = {e.pin_number: e.pin_name for e in lqfp_diag.entries}
    assert diag_map == {
        "1": "VDD",
        "2": "VSS",
        "3": "PA0",
        "4": "PA1",
        "5": "PB0",
        "6": "PB1",
        "7": "PC0",
        "8": "NRST",
    }
    assert all(e.bbox is not None for e in lqfp_diag.entries)

    # 2) Track A: PdfPlumber Table (Pages 5 & 7) -> assemble ComponentPin list -> Stage 4 validate!
    table_parser = PdfPlumberParser()
    t1 = table_parser.parse_page(pdf, pages[5])
    t2 = table_parser.parse_page(pdf, pages[7], prev_headers=t1.detected_headers, page_gap=2)

    type_lookup = {t.value: t for t in PinType}
    pins: list[ComponentPin] = []
    for page_num, rows in ((5, t1.raw_rows[1:]), (7, t2.raw_rows[1:])):
        for pin_num, pin_name, pin_type_str, io_struct in rows:
            pins.append(
                ComponentPin(
                    pin_number=pin_num,
                    pin_name=pin_name,
                    pin_type=type_lookup.get(pin_type_str, PinType.UNKNOWN),
                    io_structure=None if io_struct == "-" else io_struct,
                    source_pages=[page_num],
                )
            )

    visual_entries = [
        VisualPinEntry(pin_number=e.pin_number, pin_name=e.pin_name, source_page=e.source_page)
        for e in lqfp_diag.entries
    ]
    raw_result = DatasheetPinoutResult(
        part_number="STM32SYNTH",
        manufacturer="ACME",
        package_name="LQFP8",
        source_file=str(pdf),
        source_sha256=preflight.source_sha256,
        pins=pins,
    )
    validated, report = validate_pinout(raw_result, visual_entries=visual_entries)

    assert report.passed is True
    assert report.error_count == 0
    assert report.verified_exact_count == 7
    assert report.verified_alias_count == 1  # PA0-WKUP <-> PA0!
    assert {p.pin_number: p.verification_status for p in validated.pins}["3"] == (
        VerificationStatus.VERIFIED_ALIAS
    )

    # 3) Track B1: Zero-LLM LFBGA12 Depopulated-Center 4x4 Matrix Diagram (Page 4)
    bga_diag = vec_parser.parse_diagram_page(pdf, pages[4], package_family=PackageFamily.BGA)
    assert bga_diag.method == "bga_matrix"
    assert bga_diag.geometry_confidence >= 0.9
    assert len(bga_diag.entries) == 12
    bga_coords = {e.pin_number: e.pin_name for e in bga_diag.entries}
    assert bga_coords["A1"] == "VDD"
    assert bga_coords["A2"] == "VSS"
    assert "B2" not in bga_coords
    assert "C3" not in bga_coords


def test_vector_geometry_skips_non_vector_pages_and_docling_lazy_error(tmp_path: Path) -> None:
    pdf = build_edge_case_preflight_pdf(tmp_path / "edge.pdf")
    preflight = run_preflight(pdf)
    pages = {p.page_number: p for p in preflight.pages}

    vec_parser = VectorGeometryParser()
    skipped = vec_parser.parse_diagram_page(pdf, pages[3], package_family=PackageFamily.LQFP)
    assert skipped.method == "skipped_non_vector"
    assert skipped.geometry_confidence == 0.0

    docling = DoclingParser()
    with pytest.raises(OptionalDependencyError, match="specsmith\\[docling\\]"):
        docling.parse_page(pdf, pages[1])


def test_rotated_vertical_cell_header_reconstructs_forward() -> None:
    """Regression test from real STM32G071 p.43: 90-deg CCW vertical header must read 'WLCSP25', not '52PSCLW'."""
    from specsmith.parsers.pdfplumber_parser import _strip_superscript_markers

    # Simulate 90-deg CCW vertical text bottom-to-top: W (bottom) -> 5 (top)
    chars = [
        {"text": ch, "x0": 100.0, "x1": 108.0, "top": 200.0 - (idx * 6.0), "bottom": 205.0 - (idx * 6.0), "size": 8.0, "upright": False}
        for idx, ch in enumerate("WLCSP25")
    ]
    assert _strip_superscript_markers(chars) == "WLCSP25"
