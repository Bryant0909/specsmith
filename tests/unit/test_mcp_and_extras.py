"""Unit tests for sandboxed MCP server (path traversal, 16KB cap, ledger) and [ocr]/[docling] extras."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from specsmith.config import SpecSmithSettings
from specsmith.mcp_server import (
    MAX_MCP_PAYLOAD_BYTES,
    MCPSandboxError,
    SpecSmithMCPService,
    _truncate_json_payload,
    resolve_sandboxed_path,
)
from specsmith.parsers.base import OptionalDependencyError
from specsmith.parsers.ocr_parser import RapidOCRParser
from tests.fixtures.pdf_factory import build_mcu_datasheet_pdf


def test_mcp_sandbox_blocks_path_traversal_and_symlinks(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()

    safe_file = workspace / "ok.pdf"
    safe_file.write_bytes(b"%PDF-1.4")
    secret_file = outside / "secret.pdf"
    secret_file.write_bytes(b"%PDF-1.4")

    # Legitimate path passes
    assert resolve_sandboxed_path(safe_file, [workspace]) == safe_file.resolve()

    # Direct outside path blocked
    with pytest.raises(MCPSandboxError):
        resolve_sandboxed_path(secret_file, [workspace])

    # ../ traversal blocked
    with pytest.raises(MCPSandboxError):
        resolve_sandboxed_path(workspace / ".." / "outside" / "secret.pdf", [workspace])

    # Symlink escape blocked
    escape_link = workspace / "link.pdf"
    escape_link.symlink_to(secret_file)
    with pytest.raises(MCPSandboxError):
        resolve_sandboxed_path(escape_link, [workspace])


def test_mcp_payload_truncation_enforces_16kb_cap() -> None:
    huge = {"data": "A" * (MAX_MCP_PAYLOAD_BYTES * 3)}
    truncated_str = _truncate_json_payload(huge, max_bytes=1024)
    assert len(truncated_str.encode("utf-8")) <= 1200
    parsed = json.loads(truncated_str)
    assert parsed["truncated"] is True


def test_mcp_service_end_to_end_step_by_step_tools(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    pdf = build_mcu_datasheet_pdf(workspace / "mcu.pdf")
    settings = SpecSmithSettings(cache_dir=workspace / ".cache", provider="none")
    svc = SpecSmithMCPService(allowed_roots=[workspace], settings=settings)

    # 1. inspect_pdf
    insp = json.loads(svc.inspect_pdf(str(pdf)))
    assert insp["page_count"] == 8
    assert insp["gate0_status"] == "PASS"

    # 2. run_pipeline with JSON export inside sandbox
    out_json = workspace / "out.json"
    run_out = json.loads(
        svc.run_pipeline(
            str(pdf),
            profile="datasheet.pinout",
            package="LQFP8",
            output_format="json",
            out_path=str(out_json),
        )
    )
    assert run_out["status"] == "PASSED"
    assert run_out["export"]["gate5_status"] == "PASS"
    run_id = run_out["run_id"]

    # 3. verify_stage & get_stage_artifact
    g4 = json.loads(svc.verify_stage(run_id, 4))
    assert g4["status"] == "PASS"

    art = json.loads(svc.get_stage_artifact(run_id, 4))
    assert art["gate_decision"]["verdict"] == "PASS"

    # 4. commit_gate_verdict on Stage 5 (Gate 5 report written by run_pipeline without auto-decision)
    commit_res = json.loads(
        svc.commit_gate_verdict(run_id, 5, "PASS", "Verified JSON output and schema parity.")
    )
    assert commit_res["decided_by"] == "agent_skill"
    assert commit_res["verdict"] == "PASS"

    # 5. validate_result_json
    val_res = json.loads(svc.validate_result_json(str(out_json), profile="datasheet.pinout"))
    assert val_res["passed"] is True


def test_rapidocr_lazy_import_error_and_air_gap_model_dir_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib

    real_import = importlib.import_module

    def _raise_missing_rapidocr(name: str, package: str | None = None) -> object:
        if name == "rapidocr":
            raise ImportError("simulated missing rapidocr")
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", _raise_missing_rapidocr)

    parser = RapidOCRParser()
    with pytest.raises(OptionalDependencyError, match="specsmith\\[ocr\\]"):
        parser.ocr_image(b"fake_png", page_number=1)

    air_gap = SpecSmithSettings(air_gap=True)
    missing_dir = tmp_path / "missing_ocr_models"
    air_parser = RapidOCRParser(settings=air_gap, model_dir=missing_dir)
    with pytest.raises(OptionalDependencyError, match="Air-Gap"):
        air_parser.ocr_image(b"fake_png", page_number=1)
