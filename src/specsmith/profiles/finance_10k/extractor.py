"""Deterministic 0-LLM financial statement table extractor for `finance.10k`."""

from __future__ import annotations

import re

from specsmith.parsers.base import TableParseResult
from specsmith.profiles.finance_10k.schemas import (
    BalanceSheetTotals,
    FinancialLineItem,
    FinancialReportResult,
    StatementSection,
)

_AMOUNT_RE = re.compile(
    r"^\s*(?P<neg_open>\()?\s*(?P<curr>NT\$|US\$|\$|EUR|€|GBP|£|JPY|¥|USD|TWD)?\s*"
    r"(?P<sign>-)?\s*(?P<num>\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*(?P<neg_close>\))?\s*$"
)
_SCALE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bin\s+billions\b", re.IGNORECASE), "billions"),
    (re.compile(r"\bin\s+millions\b", re.IGNORECASE), "millions"),
    (re.compile(r"\bin\s+thousands\b", re.IGNORECASE), "thousands"),
]
_CURRENCY_SYMBOLS = {
    "$": "USD",
    "US$": "USD",
    "USD": "USD",
    "€": "EUR",
    "EUR": "EUR",
    "£": "GBP",
    "GBP": "GBP",
    "¥": "JPY",
    "JPY": "JPY",
    "NT$": "TWD",
    "TWD": "TWD",
}


def parse_accounting_amount(raw: str) -> tuple[float, str | None] | None:
    """Parse an accounting string like `$12,400`, `(1,250.50)`, or `-300` into `(amount, currency)`."""
    text = raw.strip()
    if not text or text in ("-", "\u2013", "\u2014", "N/A"):
        return None
    m = _AMOUNT_RE.match(text)
    if not m:
        return None
    if bool(m.group("neg_open")) != bool(m.group("neg_close")):
        return None
    val = float(m.group("num").replace(",", ""))
    if m.group("neg_open") or m.group("sign"):
        val = -val
    curr_token = m.group("curr")
    currency = _CURRENCY_SYMBOLS.get(curr_token.upper(), curr_token.upper()) if curr_token else None
    return val, currency


def _detect_section(label: str, current: StatementSection) -> StatementSection:
    low = label.lower().strip().replace("\u2019", "'")
    if "liabilities and" in low and "equity" in low:
        return StatementSection.LIABILITIES if not low.startswith("total ") else StatementSection.OTHER
    if "redeemable noncontrolling" in low or "temporary equity" in low or "mezzanine" in low:
        return StatementSection.OTHER
    if "stockholders' equity" in low or "shareholders' equity" in low or low in ("equity", "total equity"):
        return StatementSection.EQUITY
    if "liabilit" in low:
        return StatementSection.LIABILITIES
    if "asset" in low:
        return StatementSection.ASSETS
    if "revenue" in low or "net sales" in low:
        return StatementSection.REVENUE
    if "expense" in low or "cost of" in low:
        return StatementSection.EXPENSES
    if "cash flow" in low or "operating activities" in low:
        return StatementSection.CASH_FLOW
    return current


def _detect_doc_scale_and_currency(markdown: str) -> tuple[str, str]:
    scale = "units"
    for pat, label in _SCALE_PATTERNS:
        if pat.search(markdown):
            scale = label
            break
    currency = "USD"
    if "NT$" in markdown or "TWD" in markdown:
        currency = "TWD"
    elif "€" in markdown or "EUR" in markdown:
        currency = "EUR"
    elif "£" in markdown or "GBP" in markdown:
        currency = "GBP"
    return currency, scale


def extract_financial_report_deterministic(
    parsed_tables: list[TableParseResult],
    *,
    source_file: str,
    source_sha256: str,
) -> FinancialReportResult:
    """Extract financial line items and balance-sheet identity totals deterministically (0 LLM)."""
    all_md = "\n".join(t.markdown for t in parsed_tables)
    doc_currency, doc_scale = _detect_doc_scale_and_currency(all_md)

    items: list[FinancialLineItem] = []
    totals = BalanceSheetTotals(currency=doc_currency)
    has_bs_totals = False
    current_section = StatementSection.OTHER

    for tbl_res in parsed_tables:
        pg = tbl_res.page_number
        tables_to_scan = (
            tbl_res.tables
            if tbl_res.tables
            else ([tbl_res.raw_rows] if tbl_res.raw_rows else [])
        )
        for table in tables_to_scan:
            if len(table) < 2:
                continue
            headers = [c.strip() for c in table[0]]
            period: str | None = None
            amount_col: int | None = None
            for idx in range(1, len(headers)):
                hdr = headers[idx]
                if any(
                    k in hdr.lower()
                    for k in ("202", "201", "fy", "amount", "usd", "value", "balance", "$")
                ):
                    amount_col = idx
                    period = hdr or None
                    break
            if amount_col is None and len(headers) >= 2:
                amount_col = 1
                period = headers[1] or None

            for row in table[1:]:
                if not row:
                    continue
                label = row[0].strip()

                # Reassemble split accounting negative cells like ['(3,763', ')'] common in SEC 10-K gutters
                repaired_cells: list[str] = []
                idx_c = 1
                while idx_c < len(row):
                    cell_txt = row[idx_c].strip()
                    if (
                        cell_txt.startswith("(")
                        and not cell_txt.endswith(")")
                        and idx_c + 1 < len(row)
                        and row[idx_c + 1].strip() == ")"
                    ):
                        repaired_cells.append(f"{cell_txt})")
                        idx_c += 2
                    else:
                        repaired_cells.append(cell_txt)
                        idx_c += 1

                raw_amt = (
                    repaired_cells[amount_col - 1]
                    if (amount_col is not None and 0 <= amount_col - 1 < len(repaired_cells))
                    else ""
                )
                parsed_amt = parse_accounting_amount(raw_amt) if raw_amt else None
                if parsed_amt is None:
                    # Try scanning remaining columns for first numeric cell
                    for cell in repaired_cells:
                        parsed_amt = parse_accounting_amount(cell)
                        if parsed_amt is not None:
                            break

                # Handle classic GAAP unlabeled double-ruled grand-total rows (e.g. ['', '', '$', '1,069,978'])
                if not label:
                    has_curr_marker = any(c in _CURRENCY_SYMBOLS for c in repaired_cells)
                    if parsed_amt is not None and has_curr_marker:
                        amount, row_curr = parsed_amt
                        if current_section == StatementSection.ASSETS and totals.total_assets is None:
                            totals.total_assets = amount
                            has_bs_totals = True
                            items.append(
                                FinancialLineItem(
                                    label="Total Assets (Inferred Grand Total)",
                                    section=StatementSection.ASSETS,
                                    amount=amount,
                                    currency=row_curr or doc_currency,
                                    scale=doc_scale,
                                    period=period,
                                    is_total=True,
                                    source_pages=[pg],
                                )
                            )
                        elif (
                            current_section == StatementSection.EQUITY
                            and totals.total_liabilities_and_equity is None
                        ):
                            totals.total_liabilities_and_equity = amount
                            has_bs_totals = True
                            items.append(
                                FinancialLineItem(
                                    label="Total Liabilities and Equity (Inferred Grand Total)",
                                    section=StatementSection.OTHER,
                                    amount=amount,
                                    currency=row_curr or doc_currency,
                                    scale=doc_scale,
                                    period=period,
                                    is_total=True,
                                    source_pages=[pg],
                                )
                            )
                    continue

                new_section = _detect_section(label, current_section)
                if parsed_amt is None:
                    # Pure section header row (e.g., "Assets", "Liabilities")
                    current_section = new_section
                    continue

                amount, row_curr = parsed_amt
                currency = row_curr or doc_currency
                low_label = label.lower().strip().replace("\u2019", "'")
                is_total = low_label.startswith("total ") or low_label.endswith(" total")

                # Classify balance sheet identity totals cleanly
                if "total liabilities and" in low_label and "equity" in low_label:
                    totals.total_liabilities_and_equity = amount
                    totals.period = totals.period or period
                    has_bs_totals = True
                    item_section = StatementSection.OTHER
                elif low_label in ("total assets", "total current and non-current assets"):
                    totals.total_assets = amount
                    totals.period = totals.period or period
                    has_bs_totals = True
                    item_section = StatementSection.ASSETS
                elif low_label == "total liabilities":
                    totals.total_liabilities = amount
                    totals.period = totals.period or period
                    has_bs_totals = True
                    item_section = StatementSection.LIABILITIES
                elif "redeemable noncontrolling" in low_label or "temporary equity" in low_label:
                    totals.mezzanine_equity = (totals.mezzanine_equity or 0.0) + amount
                    has_bs_totals = True
                    item_section = StatementSection.OTHER
                elif low_label in (
                    "total equity",
                    "total stockholders' equity",
                    "total shareholders' equity",
                    "total owners' equity",
                ):
                    totals.total_equity = amount
                    totals.period = totals.period or period
                    has_bs_totals = True
                    item_section = StatementSection.EQUITY
                else:
                    # Detect nested intermediate equity subtotals (e.g. "<Company> shareholders' equity")
                    if (
                        current_section == StatementSection.EQUITY
                        and ("shareholders' equity" in low_label or "stockholders' equity" in low_label)
                        and not low_label.startswith("total ")
                    ):
                        is_total = True
                    # Keep current Balance Sheet section stable on numeric line items so labels like
                    # "unearned lease revenues" do not hijack LIABILITIES -> REVENUE
                    item_section = (
                        current_section
                        if current_section
                        in (
                            StatementSection.ASSETS,
                            StatementSection.LIABILITIES,
                            StatementSection.EQUITY,
                        )
                        else new_section
                    )

                items.append(
                    FinancialLineItem(
                        label=label,
                        section=item_section,
                        amount=amount,
                        currency=currency,
                        scale=doc_scale,
                        period=period,
                        is_total=is_total,
                        source_pages=[pg],
                    )
                )

    return FinancialReportResult(
        source_file=source_file,
        source_sha256=source_sha256,
        currency=doc_currency,
        scale=doc_scale,
        line_items=items,
        balance_sheet=totals if has_bs_totals else None,
    )
