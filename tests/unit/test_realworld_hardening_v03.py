"""Regression tests locking down every real-world bug fixed during v0.3 200-PDF & cross-domain stress testing."""

from __future__ import annotations

from specsmith.core.pipeline import _compute_backtrack_candidate_pages
from specsmith.core.router import _is_plausible_package
from specsmith.core.schemas import (
    EncryptionStatus,
    NormBBox,
    PageGeometry,
    PagePreflightInfo,
    PageTelemetry,
    PageTypology,
    PreflightReport,
)
from specsmith.parsers.base import TableParseResult
from specsmith.parsers.ocr_parser import OCRTextBox, _boxes_to_reading_lines
from specsmith.parsers.vector_geometry_parser import _looks_like_prose_label
from specsmith.profiles.datasheet_pinout.extractor import infer_pin_type
from specsmith.profiles.datasheet_pinout.schemas import PinType
from specsmith.profiles.finance_10k.extractor import extract_financial_report_deterministic
from specsmith.profiles.finance_10k.rules import validate_financial_report
from specsmith.profiles.ic_registers.extractor import extract_register_map_deterministic
from specsmith.profiles.ic_registers.rules import validate_register_map
from specsmith.validators.diff import DiffStatus, ThreeTierDiffEngine, TrackEntry


def test_backtrack_candidates_do_not_explode_across_1000_page_gaps() -> None:
    pages = [
        PagePreflightInfo(
            page_number=i,
            typology=PageTypology.NATIVE_VECTOR,
            geometry=PageGeometry(
                page_number=i,
                media_box=(0, 0, 595, 842),
                crop_box=(0, 0, 595, 842),
            ),
        )
        for i in range(1, 1401)
    ]
    pf = PreflightReport(
        source_file="rp2350.pdf",
        source_sha256="a" * 64,
        file_size_bytes=1024,
        page_count=1400,
        encryption=EncryptionStatus.NONE,
        pages=pages,
    )
    # Distant chapters (p.17, p.386, p.1332..1335) must NOT fill 1,300+ pages in between!
    candidates = _compute_backtrack_candidate_pages([17, 386, 1332, 1333, 1334, 1335], pf)
    assert len(candidates) <= 16
    assert 1331 in candidates and 1336 in candidates
    assert 500 not in candidates


def test_unicode_minus_and_en_dash_match_exact_in_diff_engine() -> None:
    engine = ThreeTierDiffEngine()
    diffs = engine.diff(
        [TrackEntry(key="3", value="\u2212IN"), TrackEntry(key="11", value="LOD\u2212")],
        [TrackEntry(key="3", value="\u2013IN"), TrackEntry(key="11", value="LOD\u2013")],
    )
    assert all(d.status == DiffStatus.VERIFIED_EXACT for d in diffs)


def test_prose_guard_package_bounds_and_spaced_power_pins() -> None:
    assert _looks_like_prose_label("connected must Pin") is True
    assert _looks_like_prose_label("into") is True
    assert _looks_like_prose_label("VDD3P3") is False
    assert _looks_like_prose_label("PA14/SWCLK") is False

    assert _is_plausible_package("SOP", 2) is False
    assert _is_plausible_package("SOIC", 8) is True
    assert _is_plausible_package("QFN", 32) is True

    assert infer_pin_type("", "V DDIO") == PinType.POWER
    assert infer_pin_type("", "+V S") == PinType.POWER
    assert infer_pin_type("", "V SS") == PinType.GROUND


def test_ocr_boxes_merge_hanging_indent_clauses_on_same_baseline() -> None:
    boxes = [
        OCRTextBox(text="1.", confidence=0.99, norm_bbox=NormBBox(x0=0.11, y0=0.250, x1=0.13, y1=0.262)),
        OCRTextBox(
            text="Confidential Information.",
            confidence=0.98,
            norm_bbox=NormBBox(x0=0.17, y0=0.249, x1=0.45, y1=0.263),
        ),
        OCRTextBox(text="2.", confidence=0.99, norm_bbox=NormBBox(x0=0.11, y0=0.320, x1=0.13, y1=0.332)),
        OCRTextBox(
            text="Obligations.",
            confidence=0.97,
            norm_bbox=NormBBox(x0=0.17, y0=0.319, x1=0.35, y1=0.333),
        ),
    ]
    lines = _boxes_to_reading_lines(boxes)
    assert lines == ["1. Confidential Information.", "2. Obligations."]


def test_ic_registers_handles_nxp_hex_bosch_bank_note_and_adi_reserved_range() -> None:
    tbl = TableParseResult(
        page_number=1,
        parser_id="pdfplumber",
        markdown="Register Map",
        tables=[
            [
                ["Register", "Offset", "Description"],
                ["Control_1", "00h", "NXP trailing-h hex"],
                ["status", "0x73(Page 0/1)", "Bosch page-bank annotation"],
                ["Reserved", "1 to 28", "ADI reserved address range"],
            ]
        ],
        telemetry=PageTelemetry(page_number=1),
    )
    res = extract_register_map_deterministic([tbl], source_file="chip.pdf", source_sha256="b" * 64)
    assert [r.name for r in res.registers] == ["Control_1", "status"]
    val = validate_register_map(res)
    assert val.passed is True


def test_finance_10k_handles_split_parens_mezzanine_equity_and_unlabeled_grand_total() -> None:
    p94 = TableParseResult(
        page_number=94,
        parser_id="pdfplumber",
        markdown="Consolidated Balance Sheet (in millions, USD)",
        tables=[
            [
                ["Line Item", "2023", "", ""],
                ["ASSETS", "", "", ""],
                ["Cash", "$", "400", ""],
                ["Investments", "", "600", ""],
                ["", "$", "1,000", ""],
            ]
        ],
        telemetry=PageTelemetry(page_number=94),
    )
    p95 = TableParseResult(
        page_number=95,
        parser_id="pdfplumber",
        markdown="LIABILITIES AND SHAREHOLDERS' EQUITY",
        tables=[
            [
                ["Line Item", "2023", "", ""],
                ["LIABILITIES AND SHAREHOLDERS' EQUITY", "", "", ""],
                ["Unearned lease revenues", "", "350", ""],
                ["Total liabilities", "", "350", ""],
                ["Redeemable noncontrolling interests", "", "50", ""],
                ["Shareholders' equity:", "", "", ""],
                ["Retained earnings", "", "700", ""],
                ["Treasury stock", "", "(100", ")"],
                ["Total shareholders' equity", "", "600", ""],
                ["", "$", "1,000", ""],
            ]
        ],
        telemetry=PageTelemetry(page_number=95),
    )
    res = extract_financial_report_deterministic([p94, p95], source_file="10k.pdf", source_sha256="c" * 64)
    assert res.balance_sheet is not None
    assert res.balance_sheet.total_assets == 1000.0
    assert res.balance_sheet.total_liabilities == 350.0
    assert res.balance_sheet.mezzanine_equity == 50.0
    assert res.balance_sheet.total_equity == 600.0
    assert res.balance_sheet.total_liabilities_and_equity == 1000.0
    val = validate_financial_report(res)
    assert val.passed is True
