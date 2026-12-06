"""Finance10KProfile registration, routing rules, extraction hook, and tabular Excel views."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from specsmith.core.router import BucketRule
from specsmith.core.schemas import PreflightReport, RoutingMode, RoutingReport, ValidationReport
from specsmith.profiles.base import BaseDomainProfile, SheetSpec
from specsmith.profiles.finance_10k.extractor import extract_financial_report_deterministic
from specsmith.profiles.finance_10k.rules import validate_financial_report
from specsmith.profiles.finance_10k.schemas import Finance10KParams, FinancialReportResult

if TYPE_CHECKING:
    from specsmith.core.cache import SpecSmithCache
    from specsmith.parsers.base import TableParseResult
    from specsmith.providers.base import BaseLLMProvider, LLMGenerationMeta


class Finance10KProfile(BaseDomainProfile):
    """Financial statement & 10-K verification profile (`finance.10k`)."""

    profile_id = "finance.10k"
    version = "0.2.0"
    description = (
        "Financial statement & 10-K extractor enforcing Assets = Liabilities + Equity "
        "accounting identity and section subtotal conservation."
    )
    routing_mode = RoutingMode.SELECTIVE_BUCKETS
    params_model = Finance10KParams
    result_model = FinancialReportResult
    primary_sheet_name = "Financial_Line_Items"

    def bucket_rules(self) -> list[BucketRule]:
        return [
            BucketRule(
                bucket_name="financial_statements",
                outline_patterns=[
                    r"balance\s+sheets?",
                    r"statements?\s+of\s+operations",
                    r"income\s+statements?",
                    r"financial\s+statements?",
                ],
                text_patterns=[
                    r"balance\s+sheet",
                    r"total\s+assets",
                    r"total\s+liabilities",
                    r"stockholders['\u2019]?\s+equity",
                    r"shareholders['\u2019]?\s+equity",
                    r"cash\s+flows?",
                ],
                min_keyword_hits=2,
            )
        ]

    def extract_from_tables(
        self,
        *,
        pdf_path: Path,
        preflight: PreflightReport,
        routing: RoutingReport,
        parsed_tables: list[TableParseResult],
        params: BaseModel | None = None,
        provider: BaseLLMProvider | None = None,
        cache: SpecSmithCache | None = None,
    ) -> tuple[BaseModel, list[LLMGenerationMeta]]:
        result = extract_financial_report_deterministic(
            parsed_tables,
            source_file=str(pdf_path),
            source_sha256=preflight.source_sha256,
        )
        return result, []

    def item_provenance_pages(self, result: BaseModel) -> list[list[int]]:
        if isinstance(result, FinancialReportResult):
            return [item.source_pages for item in result.line_items]
        return []

    def validate_extraction(
        self,
        result: BaseModel,
        params: BaseModel | None = None,
    ) -> ValidationReport:
        if not isinstance(result, FinancialReportResult):
            raise TypeError(f"Expected FinancialReportResult, got {type(result).__name__}")
        tolerance = params.tolerance if isinstance(params, Finance10KParams) else 0.01
        return validate_financial_report(result, tolerance=tolerance)

    def to_tabular_views(
        self,
        result: BaseModel,
        validation: ValidationReport,
    ) -> list[SheetSpec]:
        if not isinstance(result, FinancialReportResult):
            raise TypeError(f"Expected FinancialReportResult, got {type(result).__name__}")

        item_rows = [
            [
                item.section.value,
                item.label,
                item.amount,
                item.currency,
                item.scale,
                item.period or "",
                "TOTAL" if item.is_total else "LINE",
                ",".join(str(p) for p in item.source_pages),
            ]
            for item in result.line_items
        ]
        sheets = [
            SheetSpec(
                name="Financial_Line_Items",
                headers=[
                    "Section",
                    "Line Item",
                    "Amount",
                    "Currency",
                    "Scale",
                    "Period",
                    "Kind",
                    "Source Pages",
                ],
                rows=item_rows,
            )
        ]
        if result.balance_sheet is not None:
            bs = result.balance_sheet
            rhs = (
                (bs.total_liabilities + bs.total_equity)
                if (bs.total_liabilities is not None and bs.total_equity is not None)
                else None
            )
            delta = (
                round(bs.total_assets - rhs, 4)
                if (bs.total_assets is not None and rhs is not None)
                else None
            )
            sheets.append(
                SheetSpec(
                    name="Balance_Sheet_Identity",
                    headers=["Metric", "Value", "Currency"],
                    rows=[
                        ["Total Assets", bs.total_assets, bs.currency],
                        ["Total Liabilities", bs.total_liabilities, bs.currency],
                        ["Total Equity", bs.total_equity, bs.currency],
                        ["Liabilities + Equity", rhs, bs.currency],
                        ["Reported Total L+E", bs.total_liabilities_and_equity, bs.currency],
                        ["Identity Delta", delta, bs.currency],
                    ],
                )
            )
        return sheets
