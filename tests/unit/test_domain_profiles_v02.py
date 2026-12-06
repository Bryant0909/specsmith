"""End-to-end tests for v0.2 multi-domain profiles (`ic.registers`, `finance.10k`, `legal.contract`)."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from specsmith.cli import app
from specsmith.config import SpecSmithSettings
from specsmith.core.pipeline import SpecSmithPipeline
from specsmith.mcp_server import SpecSmithMCPService
from specsmith.profiles.finance_10k.profile import Finance10KProfile
from specsmith.profiles.finance_10k.schemas import FinancialReportResult
from specsmith.profiles.ic_registers.profile import ICRegistersProfile
from specsmith.profiles.ic_registers.schemas import RegisterMapResult
from specsmith.profiles.legal_contract.profile import LegalContractProfile
from specsmith.profiles.legal_contract.schemas import LegalContractResult
from tests.fixtures.pdf_factory import (
    build_financial_balance_sheet_pdf,
    build_legal_contract_pdf,
    build_register_map_pdf,
)

runner = CliRunner()


def test_ic_registers_profile_passes_valid_and_catches_bit_overlap(tmp_path: Path) -> None:
    good_pdf = build_register_map_pdf(tmp_path / "regs_good.pdf", inject_bit_overlap=False)
    bad_pdf = build_register_map_pdf(tmp_path / "regs_bad.pdf", inject_bit_overlap=True)
    pipe = SpecSmithPipeline(settings=SpecSmithSettings())
    prof = ICRegistersProfile()

    # 1. Valid register map passes with 2 registers and 4 non-overlapping bit fields
    ok_res = pipe.run_profile(good_pdf, prof)
    assert ok_res.status == "PASSED"
    assert ok_res.exit_code == 0
    assert isinstance(ok_res.profile_result, RegisterMapResult)
    assert len(ok_res.profile_result.registers) == 2
    ctrl = next(r for r in ok_res.profile_result.registers if r.name == "CTRL_REG")
    assert len(ctrl.bit_fields) == 4

    # 2. Overlapping bit fields ([4:2] vs [3:1]) fail deterministically with BIT_OVERLAP
    bad_res = pipe.run_profile(bad_pdf, prof)
    assert bad_res.status == "FAILED_VALIDATION"
    assert bad_res.exit_code == 2
    assert bad_res.validation is not None
    assert any(i.code == "BIT_OVERLAP" for i in bad_res.validation.issues)

    # 3. CLI run + Excel export + Gate 5 PASS
    xlsx_out = tmp_path / "regs.xlsx"
    cli_res = runner.invoke(
        app,
        [
            "run",
            str(good_pdf),
            "--profile",
            "ic.registers",
            "--format",
            "excel",
            "--out",
            str(xlsx_out),
            "--ephemeral",
        ],
    )
    assert cli_res.exit_code == 0
    assert xlsx_out.is_file()
    assert json.loads(cli_res.stdout)["gate5_status"] == "PASS"


def test_finance_10k_profile_enforces_accounting_identity_and_negatives(tmp_path: Path) -> None:
    good_pdf = build_financial_balance_sheet_pdf(tmp_path / "bs_good.pdf", unbalanced=False)
    bad_pdf = build_financial_balance_sheet_pdf(tmp_path / "bs_bad.pdf", unbalanced=True)
    pipe = SpecSmithPipeline(settings=SpecSmithSettings())
    prof = Finance10KProfile()

    # 1. Balanced 10-K (Assets 1000 == Liabilities 400 + Equity 600, including ($100.00) negative)
    ok_res = pipe.run_profile(good_pdf, prof)
    assert ok_res.status == "PASSED"
    assert ok_res.exit_code == 0
    assert isinstance(ok_res.profile_result, FinancialReportResult)
    assert ok_res.profile_result.scale == "millions"
    assert ok_res.profile_result.balance_sheet is not None
    assert ok_res.profile_result.balance_sheet.total_assets == 1000.0
    assert ok_res.profile_result.balance_sheet.total_liabilities == 400.0
    assert ok_res.profile_result.balance_sheet.total_equity == 600.0
    treasury = next(i for i in ok_res.profile_result.line_items if "Treasury" in i.label)
    assert treasury.amount == -100.0

    # 2. Unbalanced 10-K (Assets 1250 != 400 + 600) fails deterministically with BALANCE_SHEET_IMBALANCE
    bad_res = pipe.run_profile(bad_pdf, prof)
    assert bad_res.status == "FAILED_VALIDATION"
    assert bad_res.exit_code == 2
    assert bad_res.validation is not None
    codes = {i.code for i in bad_res.validation.issues}
    assert "BALANCE_SHEET_IMBALANCE" in codes
    assert "SECTION_SUBTOTAL_MISMATCH" in codes

    # 3. CLI JSON stdout + standalone `specsmith validate`
    json_run = runner.invoke(
        app,
        ["run", str(good_pdf), "--profile", "finance.10k", "--ephemeral"],
    )
    assert json_run.exit_code == 0
    saved = tmp_path / "bs.json"
    saved.write_text(json_run.stdout, encoding="utf-8")
    val_res = runner.invoke(app, ["validate", str(saved), "--profile", "finance.10k"])
    assert val_res.exit_code == 0
    assert json.loads(val_res.stdout)["passed"] is True


def test_legal_contract_profile_verifies_clause_tree_and_broken_refs(tmp_path: Path) -> None:
    good_pdf = build_legal_contract_pdf(tmp_path / "nda_good.pdf", inject_broken_ref=False)
    bad_pdf = build_legal_contract_pdf(tmp_path / "nda_bad.pdf", inject_broken_ref=True)
    pipe = SpecSmithPipeline(settings=SpecSmithSettings())
    prof = LegalContractProfile()

    # 1. Valid NDA passes: clause tree + defined terms + resolved cross-references
    ok_res = pipe.run_profile(good_pdf, prof)
    assert ok_res.status == "PASSED"
    assert ok_res.exit_code == 0
    assert isinstance(ok_res.profile_result, LegalContractResult)
    clause_ids = [c.clause_id for c in ok_res.profile_result.clauses]
    assert clause_ids == ["1", "1.1", "1.2", "2", "2.1", "3", "3.1"]
    terms = {t.term for t in ok_res.profile_result.defined_terms}
    assert "Confidential Information" in terms
    assert "Disclosing Party" in terms
    assert len(ok_res.profile_result.cross_references) == 2

    # 2. Broken cross-reference ("Section 9.9") fails deterministically
    bad_res = pipe.run_profile(bad_pdf, prof)
    assert bad_res.status == "FAILED_VALIDATION"
    assert bad_res.exit_code == 2
    assert bad_res.validation is not None
    assert any(i.code == "BROKEN_CLAUSE_REFERENCE" for i in bad_res.validation.issues)

    # 3. MCP server supports new pluggable profiles with zero core leaks
    mcp = SpecSmithMCPService(
        allowed_roots=[tmp_path],
        settings=SpecSmithSettings(cache_dir=tmp_path / ".mcp_cache"),
    )
    mcp_out = json.loads(
        mcp.run_pipeline(
            str(good_pdf),
            profile="legal.contract",
            output_format="excel",
            out_path=str(tmp_path / "nda.xlsx"),
        )
    )
    assert mcp_out["status"] == "PASSED"
    assert mcp_out["export"]["gate5_status"] == "PASS"
