"""End-to-end CLI tests (stdout/stderr separation, inspect, run, validate, gate, cache, generic)."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from specsmith.cli import app
from tests.fixtures.pdf_factory import build_mcu_datasheet_pdf

runner = CliRunner()


def test_cli_version_and_profiles_lists_generic_and_pinout() -> None:
    v_res = runner.invoke(app, ["version"])
    assert v_res.exit_code == 0
    assert "specsmith 0.3.0" in v_res.stdout

    p_res = runner.invoke(app, ["profiles"])
    assert p_res.exit_code == 0
    for pid in ("datasheet.pinout", "finance.10k", "generic", "ic.registers", "legal.contract"):
        assert pid in p_res.stdout


def test_cli_inspect_outputs_pure_json_stdout(tmp_path: Path) -> None:
    pdf = build_mcu_datasheet_pdf(tmp_path / "mcu.pdf")
    res = runner.invoke(app, ["inspect", str(pdf), "--profile", "datasheet.pinout"])
    assert res.exit_code == 0
    data = json.loads(res.stdout)
    assert data["page_count"] == 8
    assert data["profile_metadata"]["detected_packages"] == ["LFBGA12", "LQFP8"]
    assert data["gate0_status"] == "PASS"


def test_cli_run_pinout_stdout_json_excel_validate_and_gate_ledger(tmp_path: Path) -> None:
    pdf = build_mcu_datasheet_pdf(tmp_path / "mcu.pdf")
    cache_dir = tmp_path / ".cache"

    # 1. Pure JSON to stdout (jq-safe)
    json_run = runner.invoke(
        app,
        [
            "run",
            str(pdf),
            "--profile",
            "datasheet.pinout",
            "--param",
            "package=LQFP8",
            "--provider",
            "none",
            "--cache-dir",
            str(cache_dir),
        ],
    )
    assert json_run.exit_code == 0
    parsed = json.loads(json_run.stdout)
    assert parsed["package_name"] == "LQFP8"
    assert len(parsed["pins"]) == 8
    assert parsed["validation"]["passed"] is True

    # 2. Save JSON & re-run standalone `specsmith validate`
    saved_json = tmp_path / "pinout.json"
    saved_json.write_text(json_run.stdout, encoding="utf-8")
    val_res = runner.invoke(app, ["validate", str(saved_json), "--profile", "datasheet.pinout"])
    assert val_res.exit_code == 0
    assert json.loads(val_res.stdout)["passed"] is True

    # 3. Export color-coded Excel + AuditManifest
    xlsx_out = tmp_path / "pinout.xlsx"
    audit_out = tmp_path / "audit.json"
    excel_run = runner.invoke(
        app,
        [
            "run",
            str(pdf),
            "--profile",
            "datasheet.pinout",
            "--param",
            "package=LQFP8",
            "--provider",
            "none",
            "--format",
            "excel",
            "--out",
            str(xlsx_out),
            "--audit-out",
            str(audit_out),
            "--cache-dir",
            str(cache_dir),
        ],
    )
    assert excel_run.exit_code == 0
    assert xlsx_out.is_file()
    assert audit_out.is_file()
    summary = json.loads(excel_run.stdout)
    assert summary["gate5_status"] == "PASS"
    run_id = summary["run_id"]

    # 4. Inspect persisted Gate 4 report via `specsmith gate verify`
    g4_res = runner.invoke(
        app,
        ["gate", "verify", run_id, "--stage", "4", "--cache-dir", str(cache_dir)],
    )
    assert g4_res.exit_code == 0
    assert json.loads(g4_res.stdout)["status"] == "PASS"

    # 5. Cache status & purge
    st_res = runner.invoke(app, ["cache", "status", "--cache-dir", str(cache_dir)])
    assert st_res.exit_code == 0
    assert json.loads(st_res.stdout)["json_count"] >= 1

    purge_res = runner.invoke(app, ["cache", "purge", "--images-only", "--cache-dir", str(cache_dir)])
    assert purge_res.exit_code == 0


def test_cli_run_generic_profile_handles_arbitrary_pdf_zero_llm(tmp_path: Path) -> None:
    pdf = build_mcu_datasheet_pdf(tmp_path / "any_doc.pdf")
    xlsx_out = tmp_path / "generic.xlsx"
    res = runner.invoke(
        app,
        [
            "run",
            str(pdf),
            "--profile",
            "generic",
            "--format",
            "excel",
            "--out",
            str(xlsx_out),
            "--ephemeral",
        ],
    )
    assert res.exit_code == 0
    assert xlsx_out.is_file()
    summary = json.loads(res.stdout)
    assert summary["gate5_status"] == "PASS"
    assert summary["validation"]["actual_item_count"] == 8
