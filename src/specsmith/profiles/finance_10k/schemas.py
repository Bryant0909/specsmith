"""Pydantic v2 schemas for the `finance.10k` financial report profile."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from specsmith.core.schemas import ValidationReport


class StatementSection(StrEnum):
    """Canonical accounting statement sections."""

    ASSETS = "ASSETS"
    LIABILITIES = "LIABILITIES"
    EQUITY = "EQUITY"
    REVENUE = "REVENUE"
    EXPENSES = "EXPENSES"
    CASH_FLOW = "CASH_FLOW"
    OTHER = "OTHER"


class FinancialLineItem(BaseModel):
    """Single extracted accounting line item with currency, scale, and page provenance."""

    label: str = Field(..., min_length=1)
    section: StatementSection = StatementSection.OTHER
    amount: float
    currency: str = "USD"
    scale: str = "units"
    period: str | None = None
    is_total: bool = False
    source_pages: list[int] = Field(default_factory=list)


class BalanceSheetTotals(BaseModel):
    """Key totals checked against the Fundamental Accounting Identity (Assets = Liabilities + Mezzanine + Equity)."""

    total_assets: float | None = None
    total_liabilities: float | None = None
    mezzanine_equity: float | None = None
    total_equity: float | None = None
    total_liabilities_and_equity: float | None = None
    currency: str = "USD"
    period: str | None = None


class Finance10KParams(BaseModel):
    """Optional `--param` schema for `finance.10k`."""

    tolerance: float = Field(default=0.01, ge=0.0)


class FinancialReportResult(BaseModel):
    """Structured financial statement extraction output with deterministic audit status."""

    source_file: str
    source_sha256: str
    entity_name: str | None = None
    currency: str = "USD"
    scale: str = "units"
    line_items: list[FinancialLineItem] = Field(default_factory=list)
    balance_sheet: BalanceSheetTotals | None = None
    validation: ValidationReport | None = None
