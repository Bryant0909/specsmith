"""Stage 5 formula-injection-safe ExcelTableBuilder with color-coded status highlighting."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from specsmith.core.schemas import (
    AuditManifest,
    StageGateReport,
    ValidationReport,
)
from specsmith.profiles.base import SheetSpec

# Formula / DDE injection trigger pattern (matches =, +, @, tab, CR, or - followed by expr/ident)
_FORMULA_TRIGGER_RE = re.compile(r"^[=+@\t\r]|^-[A-Za-z0-9(@+=]")

_HEADER_FILL = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_BOLD_FONT = Font(bold=True)

_STATUS_FILLS: dict[str, PatternFill] = {
    "VERIFIED_EXACT": PatternFill(start_color="D9EAD3", end_color="D9EAD3", fill_type="solid"),
    "VERIFIED": PatternFill(start_color="D9EAD3", end_color="D9EAD3", fill_type="solid"),
    "PASS": PatternFill(start_color="D9EAD3", end_color="D9EAD3", fill_type="solid"),
    "VERIFIED_ALIAS": PatternFill(start_color="E6F4EA", end_color="E6F4EA", fill_type="solid"),
    "CONFLICT": PatternFill(start_color="F4CCCC", end_color="F4CCCC", fill_type="solid"),
    "ERROR": PatternFill(start_color="F4CCCC", end_color="F4CCCC", fill_type="solid"),
    "FAIL": PatternFill(start_color="F4CCCC", end_color="F4CCCC", fill_type="solid"),
    "TABLE_ONLY": PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid"),
    "DIAGRAM_ONLY": PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid"),
    "WARNING": PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid"),
    "WARN": PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid"),
    "UNVERIFIED": PatternFill(start_color="EFEFEF", end_color="EFEFEF", fill_type="solid"),
}


def sanitize_excel_cell(value: Any) -> Any:
    """Neutralize Excel/CSV/DDE formula injection payloads while keeping pure numbers numeric."""
    if value is None or isinstance(value, (int, float, bool)):
        return value
    text = str(value)
    if _FORMULA_TRIGGER_RE.match(text):
        return f"'{text}"
    return text


def _write_safe_cell(ws: Worksheet, row: int, col: int, value: Any) -> None:
    safe_val = sanitize_excel_cell(value)
    cell = ws.cell(row=row, column=col, value=safe_val)
    if isinstance(safe_val, str):
        cell.data_type = "s"


def _auto_fit_columns(ws: Worksheet, *, min_width: int = 10, max_width: int = 56) -> None:
    for col_idx in range(1, ws.max_column + 1):
        col_letter = get_column_letter(col_idx)
        max_len = min_width
        for row_idx in range(1, min(ws.max_row + 1, 500)):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is not None:
                max_len = max(max_len, min(max_width, len(str(val)) + 3))
        ws.column_dimensions[col_letter].width = max_len


class ExcelTableBuilder:
    """Domain-agnostic openpyxl workbook generator driven by Profile SheetSpecs + Stage Gates."""

    def export(
        self,
        output_path: Path,
        *,
        summary_metadata: dict[str, Any],
        validation: ValidationReport,
        sheets: list[SheetSpec],
        gate_reports: list[StageGateReport] | None = None,
        audit_manifest: AuditManifest | None = None,
    ) -> Path:
        wb = Workbook()

        # Sheet 1: Summary & Validation
        summary_ws = wb.active
        assert summary_ws is not None
        summary_ws.title = "Summary & Validation"
        self._build_summary_sheet(summary_ws, summary_metadata, validation, gate_reports or [])

        # Profile-defined sheets (e.g. Pinout_Table, Alternate_Functions, Document_Pages)
        for spec in sheets:
            ws = wb.create_sheet(title=spec.name[:31])
            self._build_data_sheet(ws, spec)

        # Final sheet: Audit_Log
        if audit_manifest is not None:
            audit_ws = wb.create_sheet(title="Audit_Log")
            self._build_audit_sheet(audit_ws, audit_manifest)

        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        wb.save(path)
        wb.close()
        return path

    def _build_summary_sheet(
        self,
        ws: Worksheet,
        metadata: dict[str, Any],
        validation: ValidationReport,
        gate_reports: list[StageGateReport],
    ) -> None:
        ws.cell(row=1, column=1, value="Field").fill = _HEADER_FILL
        ws.cell(row=1, column=1).font = _HEADER_FONT
        ws.cell(row=1, column=2, value="Value").fill = _HEADER_FILL
        ws.cell(row=1, column=2).font = _HEADER_FONT

        row = 2
        summary_pairs: list[tuple[str, Any]] = [
            *metadata.items(),
            ("Validation Passed", "PASS" if validation.passed else "FAIL"),
            ("Expected Item Count", validation.expected_item_count),
            ("Actual Item Count", validation.actual_item_count),
            ("Verified Exact", validation.verified_exact_count),
            ("Verified Alias", validation.verified_alias_count),
            ("Conflicts", validation.conflict_count),
            ("Errors", validation.error_count),
            ("Warnings", validation.warning_count),
        ]
        for key, val in summary_pairs:
            _write_safe_cell(ws, row, 1, key)
            ws.cell(row=row, column=1).font = _BOLD_FONT
            _write_safe_cell(ws, row, 2, val)
            if isinstance(val, str) and val in _STATUS_FILLS:
                ws.cell(row=row, column=2).fill = _STATUS_FILLS[val]
            row += 1

        if gate_reports:
            row += 1
            headers = ["Stage", "Gate Status", "Risk Score", "Checks"]
            for c_idx, h in enumerate(headers, start=1):
                cell = ws.cell(row=row, column=c_idx, value=h)
                cell.fill = _HEADER_FILL
                cell.font = _HEADER_FONT
            row += 1
            for gr in sorted(gate_reports, key=lambda g: g.stage):
                _write_safe_cell(ws, row, 1, f"Stage {gr.stage}")
                _write_safe_cell(ws, row, 2, gr.status.value)
                if gr.status.value in _STATUS_FILLS:
                    ws.cell(row=row, column=2).fill = _STATUS_FILLS[gr.status.value]
                _write_safe_cell(ws, row, 3, gr.risk_score)
                _write_safe_cell(ws, row, 4, len(gr.checks))
                row += 1

        row += 1
        issue_headers = ["Severity", "Code", "Subject", "Pages", "Message"]
        for c_idx, h in enumerate(issue_headers, start=1):
            cell = ws.cell(row=row, column=c_idx, value=h)
            cell.fill = _HEADER_FILL
            cell.font = _HEADER_FONT
        row += 1

        for issue in validation.issues:
            _write_safe_cell(ws, row, 1, issue.severity.value)
            if issue.severity.value in _STATUS_FILLS:
                ws.cell(row=row, column=1).fill = _STATUS_FILLS[issue.severity.value]
            _write_safe_cell(ws, row, 2, issue.code)
            _write_safe_cell(ws, row, 3, issue.subject_id or "")
            _write_safe_cell(ws, row, 4, ",".join(str(p) for p in issue.pages))
            _write_safe_cell(ws, row, 5, issue.message)
            row += 1

        ws.freeze_panes = "A2"
        _auto_fit_columns(ws)

    def _build_data_sheet(self, ws: Worksheet, spec: SheetSpec) -> None:
        for c_idx, header in enumerate(spec.headers, start=1):
            _write_safe_cell(ws, 1, c_idx, header)
            cell = ws.cell(row=1, column=c_idx)
            cell.fill = _HEADER_FILL
            cell.font = _HEADER_FONT
            cell.alignment = Alignment(horizontal="center", vertical="center")

        for r_idx, data_row in enumerate(spec.rows, start=2):
            row_status_fill: PatternFill | None = None
            if spec.status_column_index is not None and spec.status_column_index < len(data_row):
                status_val = str(data_row[spec.status_column_index])
                row_status_fill = _STATUS_FILLS.get(status_val)

            for c_idx, val in enumerate(data_row, start=1):
                _write_safe_cell(ws, r_idx, c_idx, val)
                if row_status_fill is not None:
                    ws.cell(row=r_idx, column=c_idx).fill = row_status_fill

        if spec.freeze_panes:
            ws.freeze_panes = spec.freeze_panes
        if spec.auto_filter and spec.headers:
            last_col = get_column_letter(len(spec.headers))
            ws.auto_filter.ref = f"A1:{last_col}{max(1, ws.max_row)}"
        _auto_fit_columns(ws)

    def _build_audit_sheet(self, ws: Worksheet, manifest: AuditManifest) -> None:
        ws.cell(row=1, column=1, value="Audit Key").fill = _HEADER_FILL
        ws.cell(row=1, column=1).font = _HEADER_FONT
        ws.cell(row=1, column=2, value="Value").fill = _HEADER_FILL
        ws.cell(row=1, column=2).font = _HEADER_FONT

        rows = [
            ("SpecSmith Version", manifest.specsmith_version),
            ("Run ID", manifest.run_id),
            ("Profile", f"{manifest.profile_id} ({manifest.profile_version})"),
            ("Source File", manifest.source_file),
            ("Source SHA-256", manifest.source_sha256),
            ("Provider", manifest.provider),
            ("Resolved Model Version", manifest.resolved_model_version or "none"),
            ("Total Transitions", manifest.total_transitions),
            ("Total Cost (USD)", manifest.total_cost_usd),
            ("Created At (UTC)", manifest.created_at.isoformat()),
        ]
        for r_idx, (k, v) in enumerate(rows, start=2):
            _write_safe_cell(ws, r_idx, 1, k)
            ws.cell(row=r_idx, column=1).font = _BOLD_FONT
            _write_safe_cell(ws, r_idx, 2, v)
        ws.freeze_panes = "A2"
        _auto_fit_columns(ws)
