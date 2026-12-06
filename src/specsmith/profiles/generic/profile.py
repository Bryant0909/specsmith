"""Universal deterministic `generic` v0.1 DomainProfile (Stage 0-2 + DIR/Tables/Markdown)."""

from __future__ import annotations

from pydantic import BaseModel

from specsmith.core.schemas import (
    PageTypology,
    RoutingMode,
    ValidationIssue,
    ValidationReport,
    ValidationSeverity,
)
from specsmith.profiles.base import BaseDomainProfile, EmptyParams, SheetSpec
from specsmith.profiles.generic.schemas import GenericDocumentResult


class GenericDocumentProfile(BaseDomainProfile):
    """Universal v0.1 deterministic profile for arbitrary PDFs (0 LLM cost)."""

    profile_id = "generic"
    version = "0.1.0"
    description = "Universal deterministic PDF preflight, layout telemetry, Markdown, and table extractor."
    routing_mode = RoutingMode.FULL_DOCUMENT
    params_model = EmptyParams

    def validate_extraction(
        self,
        result: BaseModel,
        params: BaseModel | None = None,
    ) -> ValidationReport:
        if not isinstance(result, GenericDocumentResult):
            raise TypeError(f"Expected GenericDocumentResult, got {type(result).__name__}")

        issues: list[ValidationIssue] = []
        if not result.pages:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="EMPTY_DOCUMENT",
                    message="Generic extraction produced zero parsed pages.",
                )
            )

        non_vector_pages = [
            p.page_number
            for p in result.pages
            if p.typology
            in (
                PageTypology.SCANNED_RASTER,
                PageTypology.GARBLED_CMAP,
                PageTypology.VECTOR_OUTLINED,
            )
        ]
        if non_vector_pages:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.WARNING,
                    code="OCR_OR_VISUAL_RECOMMENDED",
                    message=(
                        f"{len(non_vector_pages)} page(s) are scanned/garbled/vector-outlined; "
                        "install `[ocr]` for offline text recovery."
                    ),
                    pages=non_vector_pages[:20],
                )
            )

        low_conf = [
            p.page_number
            for p in result.pages
            if p.table_row_count > 0 and p.telemetry.table_confidence < 0.70
        ]
        if low_conf:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.WARNING,
                    code="LOW_TABLE_CONFIDENCE",
                    message=f"{len(low_conf)} page(s) have low table confidence (<0.70).",
                    pages=low_conf[:20],
                )
            )

        errors = sum(1 for i in issues if i.severity == ValidationSeverity.ERROR)
        warnings = sum(1 for i in issues if i.severity == ValidationSeverity.WARNING)
        infos = sum(1 for i in issues if i.severity == ValidationSeverity.INFO)

        return ValidationReport(
            passed=(errors == 0),
            expected_item_count=result.page_count,
            actual_item_count=len(result.pages),
            verified_exact_count=len(result.pages) - len(non_vector_pages),
            error_count=errors,
            warning_count=warnings,
            info_count=infos,
            issues=issues,
        )

    def to_tabular_views(
        self,
        result: BaseModel,
        validation: ValidationReport,
    ) -> list[SheetSpec]:
        if not isinstance(result, GenericDocumentResult):
            raise TypeError(f"Expected GenericDocumentResult, got {type(result).__name__}")

        page_rows = [
            [
                p.page_number,
                p.typology.value,
                p.table_row_count,
                round(p.telemetry.table_confidence, 3),
                round(p.telemetry.rotated_text_ratio, 3),
                "WARN" if p.telemetry.require_visual_assist else "PASS",
                len(p.footnotes),
                p.markdown[:400],
            ]
            for p in result.pages
        ]
        return [
            SheetSpec(
                name="Document_Pages",
                headers=[
                    "Page",
                    "Typology",
                    "Table Rows",
                    "Table Confidence",
                    "Rotated Text Ratio",
                    "Status",
                    "Footnotes",
                    "Markdown Preview",
                ],
                rows=page_rows,
                status_column_index=5,
            )
        ]
