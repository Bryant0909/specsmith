"""Unit tests for Stage 5 Formula-Safe ExcelTableBuilder, JSON, and AuditManifest exporters."""

from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from specsmith.core.schemas import (
    AuditManifest,
    GateStatus,
    StageGateReport,
    ValidationReport,
)
from specsmith.exporters import (
    ExcelTableBuilder,
    export_audit_manifest,
    export_json,
    sanitize_excel_cell,
)
from specsmith.gates import Stage5Gate
from specsmith.profiles.datasheet_pinout.profile import DatasheetPinoutProfile
from specsmith.profiles.datasheet_pinout.schemas import (
    AlternateFunction,
    ComponentPin,
    DatasheetPinoutResult,
    PackageFamily,
    PinType,
    VerificationStatus,
)


def test_sanitize_excel_cell_neutralizes_all_formula_injection_vectors() -> None:
    assert sanitize_excel_cell("=SUM(A1:A10)") == "'=SUM(A1:A10)"
    assert sanitize_excel_cell("+CMD|' /C calc'!A0") == "'+CMD|' /C calc'!A0"
    assert sanitize_excel_cell("-1+1") == "'-1+1"
    assert sanitize_excel_cell("@SUM(1+1)") == "'@SUM(1+1)"
    assert sanitize_excel_cell("\t=1+1") == "'\t=1+1"
    # Plain dash, normal text, and pure numbers stay untouched
    assert sanitize_excel_cell("-") == "-"
    assert sanitize_excel_cell("PA0-WKUP") == "PA0-WKUP"
    assert sanitize_excel_cell(64) == 64
    assert sanitize_excel_cell(0.95) == 0.95


def test_excel_builder_passes_stage5_gate_with_hostile_pin_notes(tmp_path: Path) -> None:
    pins = [
        ComponentPin(
            pin_number="1",
            pin_name="VDD",
            pin_type=PinType.POWER,
            source_pages=[10],
            diagram_pin_name="VDD",
            diagram_source_page=3,
            verification_status=VerificationStatus.VERIFIED_EXACT,
            notes="=HYPERLINK(\"http://evil.example\",\"click\")",
        ),
        ComponentPin(
            pin_number="2",
            pin_name="PA0",
            pin_type=PinType.IO,
            source_pages=[10, 15],
            diagram_pin_name="PB0",
            diagram_source_page=3,
            verification_status=VerificationStatus.CONFLICT,
            alternate_functions=[
                AlternateFunction(af_index="AF7", function_name="USART1_TX", peripheral_group="UART")
            ],
            notes="+CMD|' /C whoami'!A0",
        ),
    ]
    res = DatasheetPinoutResult(
        part_number="TESTCHIP",
        package_name="SOIC2",
        package_family=PackageFamily.SOIC,
        source_file="demo.pdf",
        source_sha256="e" * 64,
        pins=pins,
    )
    val = ValidationReport(
        passed=False,
        expected_item_count=2,
        actual_item_count=2,
        verified_exact_count=1,
        conflict_count=1,
        error_count=1,
    )
    manifest = AuditManifest(
        specsmith_version="0.1.0",
        run_id="run-export-1",
        profile_id="datasheet.pinout",
        profile_version="0.1.0",
        source_file="demo.pdf",
        source_sha256="e" * 64,
        gate_statuses={0: GateStatus.PASS, 4: GateStatus.FAIL},
    )

    profile = DatasheetPinoutProfile()
    sheets = profile.to_tabular_views(res, val)

    xlsx_path = tmp_path / "report.xlsx"
    json_path = tmp_path / "result.json"
    audit_path = tmp_path / "audit_manifest.json"

    export_json(res, json_path)
    export_audit_manifest(manifest, audit_path)
    ExcelTableBuilder().export(
        xlsx_path,
        summary_metadata={"Part": "TESTCHIP", "Package": "SOIC2"},
        validation=val,
        sheets=sheets,
        gate_reports=[StageGateReport(stage=0, status=GateStatus.PASS)],
        audit_manifest=manifest,
    )

    # Gate 5 verifies JSON valid, Excel row parity == 2, AuditManifest valid, AND 0 formula injections!
    g5 = Stage5Gate().evaluate(
        expected_item_count=2,
        json_path=json_path,
        excel_path=xlsx_path,
        excel_primary_sheet="Pinout_Table",
        audit_manifest_path=audit_path,
    )
    assert g5.status == GateStatus.PASS

    wb = load_workbook(xlsx_path)
    assert wb.sheetnames == ["Summary & Validation", "Pinout_Table", "Alternate_Functions", "Audit_Log"]
    ws = wb["Pinout_Table"]
    # Row 2 = VERIFIED_EXACT (green), Row 3 = CONFLICT (red), hostile notes safely prefixed with '
    assert ws.cell(row=2, column=4).fill.start_color.rgb.endswith("D9EAD3")
    assert ws.cell(row=3, column=4).fill.start_color.rgb.endswith("F4CCCC")
    assert str(ws.cell(row=2, column=11).value).startswith("'=")
    assert str(ws.cell(row=3, column=11).value).startswith("'+")
    wb.close()
