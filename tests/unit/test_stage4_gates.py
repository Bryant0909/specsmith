"""Unit tests for Stage 0..5 deterministic gates and Audit Packet bounds (M4-01..M4-03)."""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook

from specsmith.core.schemas import (
    AuditManifest,
    EncryptionStatus,
    GateStatus,
    PageGeometry,
    PagePreflightInfo,
    PageTelemetry,
    PageTypology,
    PreflightReport,
    RoutingMode,
    RoutingReport,
    ValidationIssue,
    ValidationReport,
    ValidationSeverity,
)
from specsmith.gates import (
    Stage0Gate,
    Stage1Gate,
    Stage2Gate,
    Stage3Gate,
    Stage4Gate,
    Stage5Gate,
    build_auto_decision,
)
from specsmith.parsers.base import TableParseResult


def _sample_geom(pg: int = 1) -> PageGeometry:
    return PageGeometry(
        page_number=pg,
        media_box=(0.0, 0.0, 595.0, 842.0),
        crop_box=(0.0, 0.0, 595.0, 842.0),
    )


def test_stage0_gate_pass_warn_and_locked_fail() -> None:
    g0 = Stage0Gate()

    locked_pf = PreflightReport(
        source_file="locked.pdf",
        source_sha256="a" * 64,
        file_size_bytes=1024,
        page_count=0,
        encryption=EncryptionStatus.ENCRYPTED_LOCKED,
    )
    rep_locked = g0.evaluate(locked_pf)
    assert rep_locked.status == GateStatus.FAIL
    assert rep_locked.remediation is not None and rep_locked.remediation.action == "ABORT"

    warn_pf = PreflightReport(
        source_file="mixed.pdf",
        source_sha256="b" * 64,
        file_size_bytes=2048,
        page_count=2,
        encryption=EncryptionStatus.ENCRYPTED_PERMISSIONS_ONLY,
        has_xfa=True,
        pages=[
            PagePreflightInfo(page_number=1, typology=PageTypology.SCANNED_RASTER, geometry=_sample_geom(1)),
            PagePreflightInfo(
                page_number=2,
                typology=PageTypology.NATIVE_VECTOR,
                geometry=_sample_geom(2),
                has_suspicious_hidden_text=True,
            ),
        ],
    )
    rep_warn = g0.evaluate(warn_pf)
    assert rep_warn.status == GateStatus.WARN
    assert rep_warn.audit_packet is not None
    check_ids = {c.check_id for c in rep_warn.checks}
    assert "S0_NON_VECTOR_PAGES" in check_ids
    assert "S0_SUSPICIOUS_HIDDEN_TEXT" in check_ids
    assert "S0_XFA_DETECTED" in check_ids


def test_stage1_gate_multi_package_ambiguity_and_backfill_warning() -> None:
    pf = PreflightReport(
        source_file="st.pdf",
        source_sha256="c" * 64,
        file_size_bytes=1000,
        page_count=50,
    )
    rt = RoutingReport(
        profile_id="datasheet.pinout",
        routing_mode=RoutingMode.SELECTIVE_BUCKETS,
        routing_method="outline+keyword_backfill",
        buckets={"pin_def_pages": [10, 11], "diagram_pages": [5]},
        profile_metadata={"detected_packages": ["LQFP48", "LQFP64"]},
    )
    g1 = Stage1Gate()

    # Omitted target_package with multiple detected packages -> FAIL (M4-02)
    fail_rep = g1.evaluate(rt, pf, target_package=None)
    assert fail_rep.status == GateStatus.FAIL
    assert any(c.check_id == "S1_PACKAGE_AMBIGUOUS" and not c.passed for c in fail_rep.checks)

    # Specified target_package -> WARN (only because backfill was used)
    ok_rep = g1.evaluate(rt, pf, target_package="LQFP64")
    assert ok_rep.status == GateStatus.WARN
    assert any(c.check_id == "S1_KEYWORD_BACKFILL_USED" for c in ok_rep.checks)


def test_stage2_gate_bounds_audit_images_to_k3_worst_pages() -> None:
    tables = [
        TableParseResult(
            page_number=pg,
            parser_id="pdfplumber",
            telemetry=PageTelemetry(
                page_number=pg,
                table_confidence=0.2 + (pg * 0.1),
                require_visual_assist=True,
            ),
        )
        for pg in (1, 2, 3, 4, 5)
    ]
    imgs = {pg: f"/tmp/page_{pg}.png" for pg in (1, 2, 3, 4, 5)}
    rep = Stage2Gate().evaluate(tables, expected_pages=[1, 2, 3, 4, 5], rendered_image_paths=imgs)

    assert rep.status == GateStatus.WARN
    assert rep.audit_packet is not None
    # Strictly bounded to at most K=3 worst pages (pages 1, 2, 3)!
    assert rep.audit_packet.inspect_image_paths == ["/tmp/page_1.png", "/tmp/page_2.png", "/tmp/page_3.png"]


def test_stage3_and_stage4_gates_provenance_and_backtrack_remediation() -> None:
    g3_empty = Stage3Gate().evaluate(item_count=0, item_source_pages=[], allowed_pages={1, 2})
    assert g3_empty.status == GateStatus.FAIL
    assert g3_empty.remediation is not None and g3_empty.remediation.target_stage == 2

    g3_bad_prov = Stage3Gate().evaluate(
        item_count=2,
        item_source_pages=[[1], [99]],
        allowed_pages={1, 2},
    )
    assert g3_bad_prov.status == GateStatus.FAIL

    val_missing = ValidationReport(
        passed=False,
        expected_item_count=8,
        actual_item_count=4,
        error_count=1,
        issues=[
            ValidationIssue(
                severity=ValidationSeverity.ERROR,
                code="MISSING_PIN",
                message="Missing pins 5..8",
            )
        ],
    )
    g4 = Stage4Gate().evaluate(val_missing, policy_mode="strict")
    assert g4.status == GateStatus.BACKTRACK
    assert g4.remediation is not None and g4.remediation.target_stage == 1

    decision = build_auto_decision(run_id="r1", report=g4, policy_mode="audit_only")
    assert decision.verdict == "WARN_APPROVED"


def test_stage5_gate_catches_unescaped_excel_formula_injection(tmp_path: Path) -> None:
    bad_xlsx = tmp_path / "unsafe.xlsx"
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Pinout_Table"
    ws.append(["Pin", "Name"])
    ws.append(["1", "=CMD|' /C calc'!A0"])
    wb.save(bad_xlsx)
    wb.close()

    manifest_path = tmp_path / "audit.json"
    manifest = AuditManifest(
        specsmith_version="0.1.0",
        run_id="r1",
        profile_id="datasheet.pinout",
        profile_version="0.1.0",
        source_file="demo.pdf",
        source_sha256="d" * 64,
    )
    manifest_path.write_text(manifest.model_dump_json(), encoding="utf-8")

    rep = Stage5Gate().evaluate(
        expected_item_count=1,
        excel_path=bad_xlsx,
        excel_primary_sheet="Pinout_Table",
        audit_manifest_path=manifest_path,
    )
    assert rep.status == GateStatus.FAIL
    assert any(c.check_id == "S5_EXCEL_FORMULA_SAFE" and not c.passed for c in rep.checks)
