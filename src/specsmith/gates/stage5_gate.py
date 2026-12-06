"""Gate 5: Stage 5 Export integrity, JSON/Excel parity, and formula-injection audit."""

from __future__ import annotations

import json
import re
from pathlib import Path

from openpyxl import load_workbook

from specsmith.core.schemas import (
    AuditManifest,
    GateCheckResult,
    GateStatus,
    StageGateReport,
)
from specsmith.gates.base import BaseStageGate, build_audit_packet

_DANGEROUS_FORMULA_RE = re.compile(r"^[=+@\t\r]|^-[A-Za-z0-9(@+=]")


class Stage5Gate(BaseStageGate):
    """Audits exported JSON, Excel formula safety + row parity, and AuditManifest validity."""

    stage = 5

    def evaluate(
        self,
        *,
        expected_item_count: int,
        json_path: Path | None = None,
        excel_path: Path | None = None,
        excel_primary_sheet: str | None = None,
        audit_manifest_path: Path | None = None,
    ) -> StageGateReport:
        checks: list[GateCheckResult] = []
        risk = 0.0

        # 1. Verify JSON artifact deserializes cleanly
        if json_path is not None:
            try:
                json.loads(json_path.read_text(encoding="utf-8"))
                checks.append(
                    GateCheckResult(
                        check_id="S5_JSON_VALID",
                        passed=True,
                        severity="INFO",
                        message=f"JSON export '{json_path.name}' verified valid.",
                    )
                )
            except Exception as exc:
                risk = 1.0
                checks.append(
                    GateCheckResult(
                        check_id="S5_JSON_VALID",
                        passed=False,
                        severity="ERROR",
                        message=f"JSON export invalid: {exc}",
                    )
                )

        # 2. Verify Excel workbook opens, matches expected row count, and contains ZERO formula injections!
        if excel_path is not None:
            try:
                wb = load_workbook(excel_path, data_only=False)
                formula_hits = 0
                for sheet in wb.worksheets:
                    for row in sheet.iter_rows(values_only=True):
                        for val in row:
                            if isinstance(val, str) and _DANGEROUS_FORMULA_RE.match(val):
                                formula_hits += 1

                if formula_hits > 0:
                    risk = 1.0
                    checks.append(
                        GateCheckResult(
                            check_id="S5_EXCEL_FORMULA_SAFE",
                            passed=False,
                            severity="ERROR",
                            message=f"Detected {formula_hits} unescaped formula-injection cell(s) in Excel!",
                        )
                    )
                else:
                    checks.append(
                        GateCheckResult(
                            check_id="S5_EXCEL_FORMULA_SAFE",
                            passed=True,
                            severity="INFO",
                            message="Excel workbook passed formula-injection safety scan.",
                        )
                    )

                if excel_primary_sheet and excel_primary_sheet in wb.sheetnames:
                    ws = wb[excel_primary_sheet]
                    data_rows = max(0, ws.max_row - 1)
                    if data_rows != expected_item_count:
                        risk = 1.0
                        checks.append(
                            GateCheckResult(
                                check_id="S5_EXCEL_ROW_PARITY",
                                passed=False,
                                severity="ERROR",
                                message=(
                                    f"Row count mismatch on '{excel_primary_sheet}': "
                                    f"excel={data_rows} vs expected={expected_item_count}."
                                ),
                            )
                        )
                    else:
                        checks.append(
                            GateCheckResult(
                                check_id="S5_EXCEL_ROW_PARITY",
                                passed=True,
                                severity="INFO",
                                message=f"Excel '{excel_primary_sheet}' matches 100% row parity ({data_rows}).",
                            )
                        )
                wb.close()
            except Exception as exc:
                risk = 1.0
                checks.append(
                    GateCheckResult(
                        check_id="S5_EXCEL_READABLE",
                        passed=False,
                        severity="ERROR",
                        message=f"Excel workbook failed to open: {exc}",
                    )
                )

        # 3. Verify AuditManifest deserializes strictly against schema
        if audit_manifest_path is not None:
            try:
                AuditManifest.model_validate_json(audit_manifest_path.read_bytes())
                checks.append(
                    GateCheckResult(
                        check_id="S5_AUDIT_MANIFEST_VALID",
                        passed=True,
                        severity="INFO",
                        message=f"AuditManifest '{audit_manifest_path.name}' schema verified.",
                    )
                )
            except Exception as exc:
                risk = 1.0
                checks.append(
                    GateCheckResult(
                        check_id="S5_AUDIT_MANIFEST_VALID",
                        passed=False,
                        severity="ERROR",
                        message=f"AuditManifest invalid: {exc}",
                    )
                )

        has_errors = any(not c.passed and c.severity == "ERROR" for c in checks)
        return StageGateReport(
            stage=5,
            status=GateStatus.FAIL if has_errors else GateStatus.PASS,
            risk_score=round(risk, 4),
            checks=checks,
            metrics={"checks_run": len(checks)},
            audit_packet=build_audit_packet(
                stage=5,
                risk_score=risk,
                checks=checks,
                allowed_remediations=["re_export_artifacts"],
            ),
        )
