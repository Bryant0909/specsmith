"""Sandboxed Step-by-Step MCP Server for SpecSmith (lazy-imports optional `[mcp]` extra)."""

from __future__ import annotations

import importlib
import json
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from specsmith.config import SpecSmithSettings
from specsmith.core.cache import SpecSmithCache
from specsmith.core.pipeline import SpecSmithPipeline
from specsmith.core.preflight import run_preflight
from specsmith.core.router import (
    default_datasheet_pinout_rules,
    detect_package_candidates,
    run_router,
)
from specsmith.core.schemas import GateDecision, RoutingMode
from specsmith.exporters.excel_exporter import ExcelTableBuilder
from specsmith.exporters.json_exporter import export_json
from specsmith.gates.base import compute_report_sha256
from specsmith.gates.stage0_gate import Stage0Gate
from specsmith.gates.stage1_gate import Stage1Gate
from specsmith.gates.stage5_gate import Stage5Gate
from specsmith.parsers.base import OptionalDependencyError
from specsmith.profiles.base import BaseDomainProfile
from specsmith.profiles.datasheet_pinout.profile import DatasheetPinoutProfile
from specsmith.profiles.datasheet_pinout.schemas import DatasheetPinoutResult
from specsmith.profiles.generic.profile import GenericDocumentProfile
from specsmith.profiles.generic.schemas import GenericDocumentResult

MAX_MCP_PAYLOAD_BYTES: int = 16 * 1024  # 16 KB hard context-window guardrail

MCP_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "inspect_pdf",
        "run_pipeline",
        "verify_stage",
        "commit_gate_verdict",
        "get_stage_artifact",
        "validate_result_json",
    }
)


class MCPSandboxError(PermissionError):
    """Raised when an MCP tool attempts to access a path outside allowed_roots."""


def resolve_sandboxed_path(raw_path: str | Path, allowed_roots: list[Path]) -> Path:
    """Resolve symlinks and strictly enforce that target lies within allowed_roots."""
    if not allowed_roots:
        raise MCPSandboxError("MCP server has empty allowed_roots; all file access denied.")
    resolved = Path(raw_path).expanduser().resolve()
    for root in allowed_roots:
        resolved_root = root.expanduser().resolve()
        if resolved.is_relative_to(resolved_root):
            return resolved
    raise MCPSandboxError(
        f"Path '{resolved}' is outside allowed MCP workspace roots: "
        f"{[str(r.resolve()) for r in allowed_roots]}"
    )


def _truncate_json_payload(payload: dict[str, Any], max_bytes: int = MAX_MCP_PAYLOAD_BYTES) -> str:
    encoded = json.dumps(payload, indent=2, ensure_ascii=False)
    raw_bytes = encoded.encode("utf-8")
    if len(raw_bytes) <= max_bytes:
        return encoded
    clipped = raw_bytes[: max(256, max_bytes - 160)].decode("utf-8", errors="ignore")
    return json.dumps(
        {
            "truncated": True,
            "max_bytes": max_bytes,
            "original_bytes": len(raw_bytes),
            "preview": clipped,
        },
        indent=2,
        ensure_ascii=False,
    )


class SpecSmithMCPService:
    """Pure, testable handler backing SpecSmith's sandboxed MCP tools."""

    def __init__(
        self,
        *,
        allowed_roots: list[Path] | None = None,
        settings: SpecSmithSettings | None = None,
    ) -> None:
        self.settings = settings or SpecSmithSettings()
        self.allowed_roots = allowed_roots or [Path.cwd()]

    def _safe_path(self, raw_path: str) -> Path:
        return resolve_sandboxed_path(raw_path, self.allowed_roots)

    def _cache(self) -> SpecSmithCache:
        return SpecSmithCache(
            self.settings.cache_dir,
            max_cache_size_mb=self.settings.max_cache_size_mb,
            ephemeral=self.settings.ephemeral,
        )

    def inspect_pdf(self, pdf_path: str, profile: str = "datasheet.pinout") -> str:
        path = self._safe_path(pdf_path)
        pf = run_preflight(path, settings=self.settings)
        g0 = Stage0Gate().evaluate(pf)
        mode = RoutingMode.FULL_DOCUMENT if profile == "generic" else RoutingMode.SELECTIVE_BUCKETS
        rules = default_datasheet_pinout_rules() if profile == "datasheet.pinout" else None
        rt = run_router(
            path,
            pf,
            profile_id=profile,
            routing_mode=mode,
            bucket_rules=rules,
            metadata_extractor=(
                (lambda texts: {"detected_packages": detect_package_candidates(texts)})
                if profile == "datasheet.pinout"
                else None
            ),
        )
        g1 = Stage1Gate().evaluate(rt, pf)
        return _truncate_json_payload(
            {
                "source_file": str(path),
                "source_sha256": pf.source_sha256,
                "page_count": pf.page_count,
                "encryption": pf.encryption.value,
                "typologies": dict(Counter(p.typology.value for p in pf.pages)),
                "routing_method": rt.routing_method,
                "buckets": rt.buckets,
                "profile_metadata": rt.profile_metadata,
                "gate0_status": g0.status.value,
                "gate1_status": g1.status.value,
            }
        )

    def run_pipeline(
        self,
        pdf_path: str,
        *,
        profile: str = "datasheet.pinout",
        package: str | None = None,
        use_visual_check: bool = True,
        output_format: Literal["json", "excel"] = "json",
        out_path: str | None = None,
    ) -> str:
        safe_pdf = self._safe_path(pdf_path)
        safe_out = self._safe_path(out_path) if out_path is not None else None

        with self._cache() as cache:
            pipeline = SpecSmithPipeline(settings=self.settings, cache=cache, provider=None)
            model: BaseModel | None
            prof: BaseDomainProfile
            if profile == "generic":
                res = pipeline.run_generic(safe_pdf)
                model = res.generic_result
                prof = GenericDocumentProfile()
                primary_sheet = "Document_Pages"
                expected_items = len(res.generic_result.pages) if res.generic_result else 0
            else:
                res = pipeline.run_datasheet_pinout(
                    safe_pdf,
                    target_package=package,
                    use_visual_check=use_visual_check,
                )
                model = res.extraction_result
                prof = DatasheetPinoutProfile()
                primary_sheet = "Pinout_Table"
                expected_items = len(res.extraction_result.pins) if res.extraction_result else 0

            export_info: dict[str, Any] = {}
            if safe_out is not None and model is not None and res.validation is not None:
                if output_format == "excel":
                    sheets = prof.to_tabular_views(model, res.validation)
                    ExcelTableBuilder().export(
                        safe_out,
                        summary_metadata={"Run ID": res.run_id, "Profile": profile},
                        validation=res.validation,
                        sheets=sheets,
                        gate_reports=res.gate_reports,
                        audit_manifest=res.audit_manifest,
                    )
                    g5 = Stage5Gate().evaluate(
                        expected_item_count=expected_items,
                        excel_path=safe_out,
                        excel_primary_sheet=primary_sheet,
                    )
                else:
                    export_json(model, safe_out)
                    g5 = Stage5Gate().evaluate(expected_item_count=expected_items, json_path=safe_out)
                cache.write_gate_report(res.run_id, g5)
                export_info = {"out_path": str(safe_out), "gate5_status": g5.status.value}

            return _truncate_json_payload(
                {
                    "run_id": res.run_id,
                    "status": res.status,
                    "exit_code": res.exit_code,
                    "backtrack_count": res.backtrack_count,
                    "gate_statuses": {g.stage: g.status.value for g in res.gate_reports},
                    "validation": res.validation.model_dump() if res.validation else None,
                    "export": export_info,
                    "error_message": res.error_message,
                }
            )

    def verify_stage(self, run_id: str, stage: int) -> str:
        cache = self._cache()
        report = cache.read_gate_report(run_id, stage)
        if report is None:
            return _truncate_json_payload({"error": f"No Stage {stage} report found for run '{run_id}'."})
        return _truncate_json_payload(report.model_dump(mode="json"))

    def commit_gate_verdict(
        self,
        run_id: str,
        stage: int,
        verdict: Literal["PASS", "WARN_APPROVED", "FAIL"],
        evidence: str,
    ) -> str:
        cache = self._cache()
        report = cache.read_gate_report(run_id, stage)
        if report is None:
            return _truncate_json_payload({"error": f"No Stage {stage} report found for run '{run_id}'."})
        decision = GateDecision(
            run_id=run_id,
            stage=stage,
            verdict=verdict,
            decided_by="agent_skill",
            gate_report_sha256=compute_report_sha256(report),
            evidence_summary=evidence,
        )
        cache.commit_gate_decision(decision)
        return _truncate_json_payload(decision.model_dump(mode="json"))

    def get_stage_artifact(
        self,
        run_id: str,
        stage: int,
        max_bytes: int = MAX_MCP_PAYLOAD_BYTES,
    ) -> str:
        bounded = min(max_bytes, MAX_MCP_PAYLOAD_BYTES)
        cache = self._cache()
        report = cache.read_gate_report(run_id, stage)
        decision = cache.read_gate_decision(run_id, stage)
        payload: dict[str, Any] = {
            "run_id": run_id,
            "stage": stage,
            "gate_report": report.model_dump(mode="json") if report else None,
            "gate_decision": decision.model_dump(mode="json") if decision else None,
        }
        return _truncate_json_payload(payload, max_bytes=bounded)

    def validate_result_json(self, json_path: str, profile: str = "datasheet.pinout") -> str:
        safe_json = self._safe_path(json_path)
        raw = safe_json.read_bytes()
        if profile == "generic":
            g_model = GenericDocumentResult.model_validate_json(raw)
            report = GenericDocumentProfile().validate_extraction(g_model)
        else:
            p_model = DatasheetPinoutResult.model_validate_json(raw)
            report = DatasheetPinoutProfile().validate_extraction(p_model)
        return _truncate_json_payload(report.model_dump(mode="json"))


def create_mcp_server(allowed_roots: list[Path] | None = None) -> Any:
    """Instantiate FastMCP server exposing SpecSmith's sandboxed tools (requires `[mcp]` extra)."""
    try:
        fastmcp_mod = importlib.import_module("mcp.server.fastmcp")
    except ImportError as exc:
        raise OptionalDependencyError(
            "MCP Server requires the optional `[mcp]` extra. "
            "Install it with: pip install 'specsmith[mcp]'"
        ) from exc

    service = SpecSmithMCPService(allowed_roots=allowed_roots)
    mcp = fastmcp_mod.FastMCP("specsmith")

    mcp.tool()(service.inspect_pdf)
    mcp.tool()(service.run_pipeline)
    mcp.tool()(service.verify_stage)
    mcp.tool()(service.commit_gate_verdict)
    mcp.tool()(service.get_stage_artifact)
    mcp.tool()(service.validate_result_json)
    return mcp


def main() -> None:
    """Entry point for `specsmith-mcp` stdio MCP server."""
    server = create_mcp_server()
    server.run()
