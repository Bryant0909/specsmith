"""Universal `generic` v0.2 DomainProfile (0-LLM deterministic + optional local Ollama semantic)."""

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
    """Universal v0.2 profile for arbitrary PDFs (0-LLM default; optional local Ollama)."""

    profile_id = "generic"
    version = "0.2.0"
    description = (
        "Universal PDF preflight, layout telemetry, Markdown, headings, Key:Value specs, "
        "and optional local Ollama semantic extraction."
    )
    routing_mode = RoutingMode.FULL_DOCUMENT
    params_model = EmptyParams
    result_model = GenericDocumentResult
    primary_sheet_name = "Document_Pages"

    def expected_item_count(self, result: BaseModel) -> int:
        if isinstance(result, GenericDocumentResult):
            return len(result.pages)
        return 0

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

        valid_pages = {p.page_number for p in result.pages}
        out_of_range_kv = [
            kv.key
            for kv in result.key_values
            if not kv.source_pages or any(pg not in valid_pages for pg in kv.source_pages)
        ]
        if out_of_range_kv:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="INVALID_KV_PROVENANCE",
                    message=(
                        f"{len(out_of_range_kv)} key-value pair(s) lack valid page provenance: "
                        f"{', '.join(out_of_range_kv[:5])}"
                    ),
                )
            )

        if result.semantic_summary is not None:
            bad_entities = [
                e.name
                for e in result.semantic_summary.entities
                if not e.source_pages or any(pg not in valid_pages for pg in e.source_pages)
            ]
            if bad_entities:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="INVALID_ENTITY_PROVENANCE",
                        message=(
                            f"{len(bad_entities)} semantic entity record(s) have invalid provenance."
                        ),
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
        sheets = [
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

        if result.key_values:
            sheets.append(
                SheetSpec(
                    name="Key_Value_Specs",
                    headers=["Key", "Value", "Source Pages"],
                    rows=[
                        [kv.key, kv.value, ",".join(str(p) for p in kv.source_pages)]
                        for kv in result.key_values
                    ],
                )
            )

        if result.semantic_summary is not None:
            sem = result.semantic_summary
            sheets.append(
                SheetSpec(
                    name="Semantic_Entities",
                    headers=["Entity", "Category", "Context", "Source Pages"],
                    rows=[
                        [
                            ent.name,
                            ent.category,
                            ent.context or "",
                            ",".join(str(p) for p in ent.source_pages),
                        ]
                        for ent in sem.entities
                    ],
                )
            )

        return sheets
