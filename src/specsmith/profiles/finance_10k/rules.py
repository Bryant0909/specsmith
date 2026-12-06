"""Stage 4 deterministic accounting identity & subtotal conservation rules (0 LLM)."""

from __future__ import annotations

from collections import defaultdict

from specsmith.core.schemas import ValidationIssue, ValidationReport, ValidationSeverity
from specsmith.profiles.finance_10k.schemas import FinancialReportResult, StatementSection


def validate_financial_report(
    result: FinancialReportResult,
    *,
    tolerance: float = 0.01,
) -> ValidationReport:
    """Enforce Assets == Liabilities + Equity, section subtotals, currency hygiene, and provenance."""
    issues: list[ValidationIssue] = []

    if not result.line_items:
        issues.append(
            ValidationIssue(
                severity=ValidationSeverity.ERROR,
                code="EMPTY_FINANCIAL_REPORT",
                message="Zero financial line items were extracted.",
            )
        )

    currencies: set[str] = set()
    missing_prov: list[str] = []
    # Scope subtotal checks per (page_number, section) so multi-page 10-K notes don't bleed into BS totals
    section_components: dict[tuple[int, StatementSection], list[float]] = defaultdict(list)
    section_totals: dict[tuple[int, StatementSection], list[tuple[str, float, list[int]]]] = defaultdict(list)

    for item in result.line_items:
        currencies.add(item.currency)
        if not item.source_pages:
            missing_prov.append(item.label)
        if item.section in (
            StatementSection.ASSETS,
            StatementSection.LIABILITIES,
            StatementSection.EQUITY,
        ):
            pg_key = item.source_pages[0] if item.source_pages else 0
            if item.is_total:
                section_totals[(pg_key, item.section)].append((item.label, item.amount, item.source_pages))
            else:
                section_components[(pg_key, item.section)].append(item.amount)

    if missing_prov:
        issues.append(
            ValidationIssue(
                severity=ValidationSeverity.ERROR,
                code="MISSING_PROVENANCE",
                message=f"{len(missing_prov)} financial line item(s) lack source_pages provenance.",
                subject_id=missing_prov[0],
            )
        )

    if len(currencies) > 1:
        issues.append(
            ValidationIssue(
                severity=ValidationSeverity.WARNING,
                code="MIXED_CURRENCY",
                message=f"Multiple currencies detected without normalization: {', '.join(sorted(currencies))}.",
            )
        )

    # 1) Fundamental Accounting Identity: Assets == Liabilities + Mezzanine Equity + Equity
    bs = result.balance_sheet
    if bs is not None:
        mezz = bs.mezzanine_equity or 0.0
        if (
            bs.total_assets is not None
            and bs.total_liabilities is not None
            and bs.total_equity is not None
        ):
            rhs = bs.total_liabilities + mezz + bs.total_equity
            diff = abs(bs.total_assets - rhs)
            if diff > tolerance:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="BALANCE_SHEET_IMBALANCE",
                        message=(
                            f"Fundamental accounting identity violated: "
                            f"Total Assets ({bs.total_assets:,.2f}) != "
                            f"Total Liabilities ({bs.total_liabilities:,.2f}) + "
                            f"Mezzanine ({mezz:,.2f}) + "
                            f"Total Equity ({bs.total_equity:,.2f}) = {rhs:,.2f} "
                            f"(delta={diff:,.2f} > tolerance={tolerance})."
                        ),
                        subject_id="balance_sheet",
                    )
                )

        if (
            bs.total_assets is not None
            and bs.total_liabilities_and_equity is not None
            and abs(bs.total_assets - bs.total_liabilities_and_equity) > tolerance
        ):
            diff = abs(bs.total_assets - bs.total_liabilities_and_equity)
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="BALANCE_SHEET_IMBALANCE",
                    message=(
                        f"Total Assets ({bs.total_assets:,.2f}) != "
                        f"Total Liabilities and Equity ({bs.total_liabilities_and_equity:,.2f}) "
                        f"(delta={diff:,.2f} > tolerance={tolerance})."
                    ),
                    subject_id="balance_sheet",
                )
            )

        if (
            bs.total_liabilities is not None
            and bs.total_equity is not None
            and bs.total_liabilities_and_equity is not None
        ):
            sum_le = bs.total_liabilities + mezz + bs.total_equity
            if abs(sum_le - bs.total_liabilities_and_equity) > tolerance:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="LIABILITIES_EQUITY_SUM_MISMATCH",
                        message=(
                            f"Total Liabilities + Mezzanine + Equity ({sum_le:,.2f}) != "
                            f"reported Total Liabilities and Equity ({bs.total_liabilities_and_equity:,.2f})."
                        ),
                    )
                )

    # 2) Per-page section subtotal conservation (when a page section has component lines + single total row)
    for (pg_key, sec), tots in sorted(section_totals.items(), key=lambda kv: (kv[0][0], kv[0][1].value)):
        comps = section_components.get((pg_key, sec), [])
        if comps and len(tots) == 1:
            tot_label, tot_val, tot_pages = tots[0]
            comp_sum = sum(comps)
            diff = abs(comp_sum - tot_val)
            if diff > tolerance:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="SECTION_SUBTOTAL_MISMATCH",
                        message=(
                            f"Page {pg_key} section {sec.value} component sum ({comp_sum:,.2f}) != "
                            f"'{tot_label}' ({tot_val:,.2f}) (delta={diff:,.2f})."
                        ),
                        pages=list(tot_pages),
                        subject_id=tot_label,
                    )
                )

    errors = sum(1 for i in issues if i.severity == ValidationSeverity.ERROR)
    warnings = sum(1 for i in issues if i.severity == ValidationSeverity.WARNING)
    infos = sum(1 for i in issues if i.severity == ValidationSeverity.INFO)

    return ValidationReport(
        passed=(errors == 0),
        expected_item_count=len(result.line_items),
        actual_item_count=len(result.line_items),
        verified_exact_count=len(result.line_items) if errors == 0 else 0,
        error_count=errors,
        warning_count=warnings,
        info_count=infos,
        issues=issues,
    )
