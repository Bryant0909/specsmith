"""Bounded Auto-Backtracking State Machine orchestrating Stage 0 -> Stage 5 with Gates & Audit Ledger."""

from __future__ import annotations

import contextlib
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from specsmith import __version__
from specsmith.config import SpecSmithSettings
from specsmith.core.cache import (
    ImmutableLedgerError,
    SpecSmithCache,
    compute_merkle_key,
    stage0_key,
)
from specsmith.core.extractor import build_chunk_windows
from specsmith.core.preflight import PreflightError, run_preflight
from specsmith.core.router import (
    BucketRule,
    default_datasheet_pinout_rules,
    detect_package_candidates,
    run_router,
)
from specsmith.core.schemas import (
    AuditManifest,
    EncryptionStatus,
    GateStatus,
    PagePreflightInfo,
    PageTypology,
    PreflightReport,
    RoutingMode,
    RoutingReport,
    StageGateReport,
    ValidationReport,
)
from specsmith.flywheel.exporter import VerifiedFlywheelSample, record_verified_sample
from specsmith.gates.base import build_auto_decision
from specsmith.gates.stage0_gate import Stage0Gate
from specsmith.gates.stage1_gate import Stage1Gate
from specsmith.gates.stage2_gate import Stage2Gate
from specsmith.gates.stage3_gate import Stage3Gate
from specsmith.gates.stage4_gate import Stage4Gate
from specsmith.parsers.base import BaseOCRParser, OptionalDependencyError, TableParseResult
from specsmith.parsers.ocr_parser import RapidOCRParser
from specsmith.parsers.pdfplumber_parser import PdfPlumberParser
from specsmith.parsers.vector_geometry_parser import VectorGeometryParser
from specsmith.parsers.visual_renderer import VisualRenderer
from specsmith.profiles.base import BaseDomainProfile
from specsmith.profiles.datasheet_pinout.extractor import (
    extract_af_matrix_deterministic,
    extract_pinout_deterministic,
    extract_pinout_llm_fallback,
    extract_visual_track,
    join_af_matrix,
    match_diagram_pages_for_package,
)
from specsmith.profiles.datasheet_pinout.rules import parse_package_spec, validate_pinout
from specsmith.profiles.datasheet_pinout.schemas import DatasheetPinoutResult
from specsmith.profiles.generic.extractor import (
    extract_generic_deterministic,
    extract_generic_semantic_llm,
)
from specsmith.profiles.generic.profile import GenericDocumentProfile
from specsmith.profiles.generic.schemas import (
    GenericDocumentResult,
    GenericPageExtract,
    GenericSemanticSummary,
)
from specsmith.providers.base import BaseLLMProvider, BudgetExceededError, LLMGenerationMeta

PipelineStatus = Literal[
    "PASSED",
    "FAILED_VALIDATION",
    "CYCLE_DETECTED",
    "BUDGET_OR_LIMIT_EXCEEDED",
    "ABORTED",
]


class TransitionRecord(BaseModel):
    """Single audited state transition in the bounded pipeline state machine."""

    step: int = Field(..., ge=1)
    from_stage: int = Field(..., ge=0, le=5)
    to_stage: int = Field(..., ge=0, le=5)
    reason: str
    affected_pages: list[int] = Field(default_factory=list)


class PipelineRunResult(BaseModel):
    """Complete execution trace, Stage Gate reports, AuditManifest, and verified output."""

    run_id: str
    profile_id: str = "datasheet.pinout"
    status: PipelineStatus
    exit_code: Literal[0, 1, 2, 3]
    preflight: PreflightReport | None = None
    routing: RoutingReport | None = None
    extraction_result: DatasheetPinoutResult | None = None
    generic_result: GenericDocumentResult | None = None
    profile_result: Any | None = None
    validation: ValidationReport | None = None
    gate_reports: list[StageGateReport] = Field(default_factory=list)
    audit_manifest: AuditManifest | None = None
    transitions: list[TransitionRecord] = Field(default_factory=list)
    backtrack_count: int = Field(default=0, ge=0)
    cycle_detected: bool = False
    llm_metas: list[LLMGenerationMeta] = Field(default_factory=list)
    error_message: str | None = None


def _compute_backtrack_candidate_pages(
    current_pages: list[int],
    preflight: PreflightReport,
    *,
    expand_radius: int = 2,
    max_interior_gap: int = 4,
    max_candidates: int = 16,
) -> list[int]:
    """Identify local interior gaps (<=max_interior_gap) and +/-radius cluster neighbors for S4->S1.

    Avoids filling multi-hundred-page chasms between distant chapters in 1,000+ page manuals.
    """
    if not current_pages:
        return []
    non_blank = {p.page_number for p in preflight.pages if p.typology != PageTypology.BLANK}
    ordered = sorted(set(current_pages))
    curr_set = set(ordered)

    # 1. Fill only small interior gaps between consecutive routed pages (e.g., diagram interrupting a table)
    interior_gaps: list[int] = []
    for i in range(len(ordered) - 1):
        gap = ordered[i + 1] - ordered[i] - 1
        if 1 <= gap <= max_interior_gap:
            for pg in range(ordered[i] + 1, ordered[i + 1]):
                if pg in non_blank and pg not in curr_set:
                    interior_gaps.append(pg)

    # 2. Group into contiguous local clusters and expand +/- expand_radius around cluster boundaries
    clusters: list[tuple[int, int]] = []
    c_start = ordered[0]
    c_end = ordered[0]
    for pg in ordered[1:]:
        if pg - c_end <= max_interior_gap + 1:
            c_end = pg
        else:
            clusters.append((c_start, c_end))
            c_start = pg
            c_end = pg
    clusters.append((c_start, c_end))

    # Prefer expanding the largest cluster(s) first (most likely the main pinout table)
    clusters.sort(key=lambda cl: (-(cl[1] - cl[0] + 1), cl[0]))

    neighbors: list[int] = []
    seen: set[int] = set(interior_gaps)
    for delta in range(1, expand_radius + 1):
        for cl_lo, cl_hi in clusters:
            for pg in (cl_lo - delta, cl_hi + delta):
                if (
                    1 <= pg <= preflight.page_count
                    and pg not in curr_set
                    and pg in non_blank
                    and pg not in seen
                ):
                    seen.add(pg)
                    neighbors.append(pg)

    combined = [*interior_gaps, *neighbors][:max_candidates]
    return sorted(combined)


class SpecSmithPipeline:
    """Bounded auto-backtracking state machine for Stage 0 -> Stage 4 + Gate 0..4 Ledger."""

    def __init__(
        self,
        *,
        settings: SpecSmithSettings | None = None,
        cache: SpecSmithCache | None = None,
        provider: BaseLLMProvider | None = None,
        ocr_parser: BaseOCRParser | None = None,
        use_ocr: bool = True,
    ) -> None:
        self.settings = settings or SpecSmithSettings()
        self.cache = cache
        self.provider = provider
        self._ocr_parser = ocr_parser
        self.use_ocr = use_ocr
        self._ocr_unavailable = False

    def _maybe_escalate_ocr(
        self,
        pdf_path: Path,
        page_info: PagePreflightInfo,
        tbl: TableParseResult,
        preflight: PreflightReport,
        *,
        password: str | None = None,
    ) -> TableParseResult:
        """Stage 2 Track C: auto-escalate scanned/garbled/vector-outlined pages to offline RapidOCR."""
        if not self.use_ocr or self._ocr_unavailable:
            return tbl
        needs_ocr = (
            page_info.typology
            in (
                PageTypology.SCANNED_RASTER,
                PageTypology.GARBLED_CMAP,
                PageTypology.VECTOR_OUTLINED,
            )
            or (page_info.forbid_text_only_trust and not tbl.markdown.strip())
        )
        if not needs_ocr:
            return tbl

        ocr_cache_key = compute_merkle_key(
            "s2_ocr",
            {
                "sha256": preflight.source_sha256,
                "page": page_info.page_number,
                "parser": "rapidocr",
                "dpi": 200,
            },
        )
        if self.cache is not None:
            cached_tbl = self.cache.get_model(ocr_cache_key, TableParseResult)
            if cached_tbl is not None:
                return cached_tbl

        if self._ocr_parser is None:
            self._ocr_parser = RapidOCRParser(settings=self.settings)

        renderer = VisualRenderer(cache=self.cache, pdf_sha256=preflight.source_sha256)
        try:
            png_bytes, _ = renderer.render_page(
                pdf_path, page_info, dpi=200.0, password=password
            )
            ocr_text = self._ocr_parser.ocr_image(png_bytes, page_number=page_info.page_number)
        except OptionalDependencyError:
            self._ocr_unavailable = True
            return tbl

        if not ocr_text.strip():
            return tbl

        updated_telemetry = tbl.telemetry.model_copy(
            update={"require_visual_assist": False}
        )
        enriched = tbl.model_copy(
            update={
                "parser_id": self._ocr_parser.parser_id,
                "markdown": ocr_text,
                "telemetry": updated_telemetry,
            }
        )
        if self.cache is not None:
            self.cache.put_model(ocr_cache_key, enriched)
        return enriched

    def _record_flywheel_sample(
        self,
        *,
        run_id: str,
        profile_id: str,
        pdf_path: Path,
        preflight: PreflightReport,
        page_markdowns: dict[int, str],
        result_model: BaseModel,
        validation: ValidationReport,
    ) -> None:
        """Persist Stage-4-verified gold outputs into the local data flywheel cache."""
        if self.cache is None or not validation.passed:
            return
        sample = VerifiedFlywheelSample(
            run_id=run_id,
            specsmith_version=__version__,
            profile_id=profile_id,
            source_file=str(pdf_path),
            source_sha256=preflight.source_sha256,
            page_markdowns=page_markdowns,
            extracted_json=result_model.model_dump(mode="json", exclude={"validation"}),
            validation_passed=validation.passed,
            error_count=validation.error_count,
            conflict_count=validation.conflict_count,
            verified_exact_count=validation.verified_exact_count,
        )
        record_verified_sample(self.cache, sample)

    def _record_gate(
        self,
        run_id: str,
        gate_map: dict[int, StageGateReport],
        report: StageGateReport,
        *,
        commit_ledger: bool = True,
    ) -> None:
        gate_map[report.stage] = report
        if self.cache is not None:
            self.cache.write_gate_report(run_id, report)
            if commit_ledger and self.cache.read_gate_decision(run_id, report.stage) is None:
                decision = build_auto_decision(
                    run_id=run_id,
                    report=report,
                    policy_mode=self.settings.policy_mode,
                )
                with contextlib.suppress(ImmutableLedgerError):
                    self.cache.commit_gate_decision(decision)

    def _build_manifest(
        self,
        *,
        run_id: str,
        profile_id: str,
        profile_version: str,
        pdf_path: Path,
        preflight: PreflightReport,
        gate_map: dict[int, StageGateReport],
        transitions: list[TransitionRecord],
        llm_metas: list[LLMGenerationMeta],
    ) -> AuditManifest:
        gate_statuses: dict[int, GateStatus] = {
            st: rep.status for st, rep in sorted(gate_map.items())
        }
        last_meta = llm_metas[-1] if llm_metas else None
        return AuditManifest(
            specsmith_version=__version__,
            run_id=run_id,
            profile_id=profile_id,
            profile_version=profile_version,
            source_file=str(pdf_path),
            source_sha256=preflight.source_sha256,
            provider=self.provider.provider_id if self.provider is not None else "none",
            resolved_model_version=last_meta.resolved_model_version if last_meta else None,
            prompt_sha256=last_meta.prompt_sha256 if last_meta else None,
            schema_sha256=last_meta.schema_sha256 if last_meta else None,
            gate_statuses=gate_statuses,
            total_transitions=len(transitions),
            total_cost_usd=round(sum(m.cost_usd for m in llm_metas), 6),
        )

    def run_generic(
        self,
        pdf_path: Path,
        *,
        max_pages_to_parse: int | None = None,
        password: str | None = None,
        run_id: str | None = None,
    ) -> PipelineRunResult:
        """Execute Stage 0 -> 4 deterministic extraction for any arbitrary PDF (`generic` v0.1)."""
        active_run_id = run_id or uuid.uuid4().hex[:12]
        self.settings.apply_air_gap_env()
        gate_map: dict[int, StageGateReport] = {}
        transitions: list[TransitionRecord] = []

        try:
            preflight = run_preflight(
                pdf_path,
                settings=self.settings,
                cache=self.cache,
                password=password,
            )
        except PreflightError as exc:
            return PipelineRunResult(
                run_id=active_run_id,
                profile_id="generic",
                status="ABORTED",
                exit_code=1,
                error_message=str(exc),
            )

        g0 = Stage0Gate().evaluate(preflight)
        self._record_gate(active_run_id, gate_map, g0)
        if g0.status == GateStatus.FAIL:
            return PipelineRunResult(
                run_id=active_run_id,
                profile_id="generic",
                status="ABORTED",
                exit_code=1,
                preflight=preflight,
                gate_reports=list(gate_map.values()),
                error_message="Stage 0 gate failed.",
            )

        transitions.append(TransitionRecord(step=1, from_stage=0, to_stage=1, reason="Stage 0 passed"))
        s0_cache_k = stage0_key(preflight.source_sha256, "0.2.1", "pypdf", "none")
        routing = run_router(
            pdf_path,
            preflight,
            profile_id="generic",
            routing_mode=RoutingMode.FULL_DOCUMENT,
            cache=self.cache,
            s0_cache_key=s0_cache_k,
            password=password,
        )
        g1 = Stage1Gate().evaluate(routing, preflight, required_buckets=["all_pages"])
        self._record_gate(active_run_id, gate_map, g1)

        all_pages = list(routing.buckets.get("all_pages", []))
        if max_pages_to_parse is not None:
            all_pages = all_pages[:max_pages_to_parse]

        transitions.append(
            TransitionRecord(step=2, from_stage=1, to_stage=2, reason="Full-document routing", affected_pages=all_pages)
        )
        pages_by_num = {p.page_number: p for p in preflight.pages}
        parsed_tables: list[TableParseResult] = []
        generic_pages: list[GenericPageExtract] = []
        with PdfPlumberParser(cache=self.cache, pdf_sha256=preflight.source_sha256) as table_parser:
            for pg in all_pages:
                p_info = pages_by_num[pg]
                tbl = table_parser.parse_page(pdf_path, p_info, password=password)
                tbl = self._maybe_escalate_ocr(pdf_path, p_info, tbl, preflight, password=password)
                parsed_tables.append(tbl)
                generic_pages.append(
                    GenericPageExtract(
                        page_number=pg,
                        typology=p_info.typology,
                        markdown=tbl.markdown,
                        detected_headers=tbl.detected_headers,
                        table_row_count=len(tbl.raw_rows),
                        footnotes=tbl.footnotes,
                        telemetry=tbl.telemetry,
                    )
                )

        g2 = Stage2Gate().evaluate(parsed_tables, expected_pages=all_pages)
        self._record_gate(active_run_id, gate_map, g2)

        transitions.append(TransitionRecord(step=3, from_stage=2, to_stage=3, reason="Stage 2 complete"))
        headings, det_kvs = extract_generic_deterministic(generic_pages)
        semantic_summary: GenericSemanticSummary | None = None
        llm_metas: list[LLMGenerationMeta] = []
        merged_kvs = list(det_kvs)

        if self.provider is not None:
            s2_keys = {
                pg: compute_merkle_key(
                    "s2_generic",
                    {
                        "sha256": preflight.source_sha256,
                        "page": pg,
                        "parser": "pdfplumber",
                    },
                )
                for pg in all_pages
            }
            try:
                semantic_summary, llm_kvs, llm_metas = extract_generic_semantic_llm(
                    generic_pages,
                    self.provider,
                    profile_version=GenericDocumentProfile.version,
                    cache=self.cache,
                    s2_page_keys=s2_keys,
                )
                seen_keys = {kv.key.lower() for kv in merged_kvs}
                for kv in llm_kvs:
                    if kv.key.lower() not in seen_keys:
                        merged_kvs.append(kv)
                        seen_keys.add(kv.key.lower())
            except BudgetExceededError as exc:
                manifest = self._build_manifest(
                    run_id=active_run_id,
                    profile_id="generic",
                    profile_version=GenericDocumentProfile.version,
                    pdf_path=pdf_path,
                    preflight=preflight,
                    gate_map=gate_map,
                    transitions=transitions,
                    llm_metas=llm_metas,
                )
                return PipelineRunResult(
                    run_id=active_run_id,
                    profile_id="generic",
                    status="BUDGET_OR_LIMIT_EXCEEDED",
                    exit_code=3,
                    preflight=preflight,
                    routing=routing,
                    gate_reports=[gate_map[k] for k in sorted(gate_map)],
                    audit_manifest=manifest,
                    transitions=transitions,
                    llm_metas=llm_metas,
                    error_message=str(exc),
                )

        g3 = Stage3Gate().evaluate(
            item_count=len(generic_pages),
            item_source_pages=[[p.page_number] for p in generic_pages],
            allowed_pages=set(all_pages),
        )
        self._record_gate(active_run_id, gate_map, g3)

        transitions.append(TransitionRecord(step=4, from_stage=3, to_stage=4, reason="Stage 3 complete"))
        profile = GenericDocumentProfile()
        raw_doc = GenericDocumentResult(
            source_file=str(pdf_path),
            source_sha256=preflight.source_sha256,
            page_count=preflight.page_count,
            pages=generic_pages,
            headings=headings,
            key_values=merged_kvs,
            semantic_summary=semantic_summary,
        )
        validation = profile.validate_extraction(raw_doc)
        final_doc = raw_doc.model_copy(update={"validation": validation})

        g4 = Stage4Gate().evaluate(validation, policy_mode=self.settings.policy_mode)
        self._record_gate(active_run_id, gate_map, g4)
        self._record_flywheel_sample(
            run_id=active_run_id,
            profile_id="generic",
            pdf_path=pdf_path,
            preflight=preflight,
            page_markdowns={t.page_number: t.markdown for t in parsed_tables},
            result_model=final_doc,
            validation=validation,
        )

        manifest = self._build_manifest(
            run_id=active_run_id,
            profile_id="generic",
            profile_version=profile.version,
            pdf_path=pdf_path,
            preflight=preflight,
            gate_map=gate_map,
            transitions=transitions,
            llm_metas=llm_metas,
        )
        return PipelineRunResult(
            run_id=active_run_id,
            profile_id="generic",
            status="PASSED" if validation.passed else "FAILED_VALIDATION",
            exit_code=0 if validation.passed else 2,
            preflight=preflight,
            routing=routing,
            generic_result=final_doc,
            profile_result=final_doc,
            validation=validation,
            gate_reports=[gate_map[k] for k in sorted(gate_map)],
            audit_manifest=manifest,
            transitions=transitions,
            llm_metas=llm_metas,
        )

    def run_profile(
        self,
        pdf_path: Path,
        profile: BaseDomainProfile,
        *,
        params: BaseModel | None = None,
        max_pages_to_parse: int | None = None,
        password: str | None = None,
        run_id: str | None = None,
    ) -> PipelineRunResult:
        """Execute Stage 0 -> 4 gated pipeline for any pluggable BaseDomainProfile (zero core leaks)."""
        active_run_id = run_id or uuid.uuid4().hex[:12]
        self.settings.apply_air_gap_env()
        gate_map: dict[int, StageGateReport] = {}
        transitions: list[TransitionRecord] = []

        try:
            preflight = run_preflight(
                pdf_path,
                settings=self.settings,
                cache=self.cache,
                password=password,
            )
        except PreflightError as exc:
            return PipelineRunResult(
                run_id=active_run_id,
                profile_id=profile.profile_id,
                status="ABORTED",
                exit_code=1,
                error_message=str(exc),
            )

        g0 = Stage0Gate().evaluate(preflight)
        self._record_gate(active_run_id, gate_map, g0)
        if g0.status == GateStatus.FAIL:
            return PipelineRunResult(
                run_id=active_run_id,
                profile_id=profile.profile_id,
                status="ABORTED",
                exit_code=1,
                preflight=preflight,
                gate_reports=[gate_map[k] for k in sorted(gate_map)],
                error_message="Stage 0 gate failed.",
            )

        transitions.append(TransitionRecord(step=1, from_stage=0, to_stage=1, reason="Stage 0 passed"))
        s0_cache_k = stage0_key(preflight.source_sha256, "0.2.1", "pypdf", "none")
        rules = profile.bucket_rules()
        routing = run_router(
            pdf_path,
            preflight,
            profile_id=profile.profile_id,
            routing_mode=profile.routing_mode,
            bucket_rules=rules,
            cache=self.cache,
            s0_cache_key=s0_cache_k,
            password=password,
        )
        required_buckets = (
            ["all_pages"]
            if profile.routing_mode == RoutingMode.FULL_DOCUMENT
            else [r.bucket_name for r in (rules or [])[:1]]
        )
        g1 = Stage1Gate().evaluate(routing, preflight, required_buckets=required_buckets)
        self._record_gate(active_run_id, gate_map, g1)

        selected_pages: list[int] = sorted(
            {pg for pages in routing.buckets.values() for pg in pages}
        )
        if not selected_pages:
            selected_pages = [
                p.page_number for p in preflight.pages if p.typology != PageTypology.BLANK
            ]
        if max_pages_to_parse is not None:
            selected_pages = selected_pages[:max_pages_to_parse]

        transitions.append(
            TransitionRecord(
                step=2,
                from_stage=1,
                to_stage=2,
                reason=f"Routed {len(selected_pages)} page(s) for {profile.profile_id}",
                affected_pages=selected_pages,
            )
        )
        pages_by_num = {p.page_number: p for p in preflight.pages}
        with PdfPlumberParser(cache=self.cache, pdf_sha256=preflight.source_sha256) as table_parser:
            parsed_tables: list[TableParseResult] = [
                self._maybe_escalate_ocr(
                    pdf_path,
                    pages_by_num[pg],
                    table_parser.parse_page(pdf_path, pages_by_num[pg], password=password),
                    preflight,
                    password=password,
                )
                for pg in selected_pages
            ]
        g2 = Stage2Gate().evaluate(parsed_tables, expected_pages=selected_pages)
        self._record_gate(active_run_id, gate_map, g2)

        transitions.append(TransitionRecord(step=3, from_stage=2, to_stage=3, reason="Stage 2 complete"))
        llm_metas: list[LLMGenerationMeta] = []
        try:
            raw_result, llm_metas = profile.extract_from_tables(
                pdf_path=pdf_path,
                preflight=preflight,
                routing=routing,
                parsed_tables=parsed_tables,
                params=params,
                provider=self.provider,
                cache=self.cache,
            )
        except BudgetExceededError as exc:
            manifest = self._build_manifest(
                run_id=active_run_id,
                profile_id=profile.profile_id,
                profile_version=profile.version,
                pdf_path=pdf_path,
                preflight=preflight,
                gate_map=gate_map,
                transitions=transitions,
                llm_metas=llm_metas,
            )
            return PipelineRunResult(
                run_id=active_run_id,
                profile_id=profile.profile_id,
                status="BUDGET_OR_LIMIT_EXCEEDED",
                exit_code=3,
                preflight=preflight,
                routing=routing,
                gate_reports=[gate_map[k] for k in sorted(gate_map)],
                audit_manifest=manifest,
                transitions=transitions,
                llm_metas=llm_metas,
                error_message=str(exc),
            )

        prov_pages = profile.item_provenance_pages(raw_result)
        g3 = Stage3Gate().evaluate(
            item_count=len(prov_pages),
            item_source_pages=prov_pages,
            allowed_pages=set(selected_pages),
        )
        self._record_gate(active_run_id, gate_map, g3)

        transitions.append(TransitionRecord(step=4, from_stage=3, to_stage=4, reason="Stage 3 complete"))
        validation = profile.validate_extraction(raw_result, params=params)
        final_result = (
            raw_result.model_copy(update={"validation": validation})
            if hasattr(raw_result, "validation")
            else raw_result
        )
        g4 = Stage4Gate().evaluate(validation, policy_mode=self.settings.policy_mode)
        self._record_gate(active_run_id, gate_map, g4)
        self._record_flywheel_sample(
            run_id=active_run_id,
            profile_id=profile.profile_id,
            pdf_path=pdf_path,
            preflight=preflight,
            page_markdowns={t.page_number: t.markdown for t in parsed_tables},
            result_model=final_result,
            validation=validation,
        )

        manifest = self._build_manifest(
            run_id=active_run_id,
            profile_id=profile.profile_id,
            profile_version=profile.version,
            pdf_path=pdf_path,
            preflight=preflight,
            gate_map=gate_map,
            transitions=transitions,
            llm_metas=llm_metas,
        )
        return PipelineRunResult(
            run_id=active_run_id,
            profile_id=profile.profile_id,
            status="PASSED" if validation.passed else "FAILED_VALIDATION",
            exit_code=0 if validation.passed else 2,
            preflight=preflight,
            routing=routing,
            profile_result=final_result,
            validation=validation,
            gate_reports=[gate_map[k] for k in sorted(gate_map)],
            audit_manifest=manifest,
            transitions=transitions,
            llm_metas=llm_metas,
        )

    def run_datasheet_pinout(
        self,
        pdf_path: Path,
        *,
        target_package: str | None = None,
        use_visual_check: bool = True,
        bucket_rules: list[BucketRule] | None = None,
        initial_overrides: dict[str, Any] | None = None,
        password: str | None = None,
        run_id: str | None = None,
    ) -> PipelineRunResult:
        """Execute Stage 0 -> 4 with deterministic-first extraction, Gates 0..4, and S4 -> S1 backtracking."""
        active_run_id = run_id or uuid.uuid4().hex[:12]
        self.settings.apply_air_gap_env()
        if self.provider is not None:
            self.settings.validate_provider_allowed(self.provider.provider_id)

        transitions: list[TransitionRecord] = []
        edge_backtracks: dict[tuple[int, int], int] = defaultdict(int)
        visited_states: set[str] = set()
        llm_metas: list[LLMGenerationMeta] = []
        gate_map: dict[int, StageGateReport] = {}

        def _record_transition(from_s: int, to_s: int, reason: str, pages: list[int] | None = None) -> bool:
            transitions.append(
                TransitionRecord(
                    step=len(transitions) + 1,
                    from_stage=from_s,
                    to_stage=to_s,
                    reason=reason,
                    affected_pages=pages or [],
                )
            )
            return len(transitions) <= self.settings.max_total_transitions

        # --- Stage 0 + Gate 0 ---
        try:
            preflight = run_preflight(
                pdf_path,
                settings=self.settings,
                cache=self.cache,
                password=password,
            )
        except PreflightError as exc:
            return PipelineRunResult(
                run_id=active_run_id,
                status="ABORTED",
                exit_code=1,
                error_message=str(exc),
            )

        g0 = Stage0Gate().evaluate(preflight)
        self._record_gate(active_run_id, gate_map, g0)

        if preflight.encryption == EncryptionStatus.ENCRYPTED_LOCKED or g0.status == GateStatus.FAIL:
            return PipelineRunResult(
                run_id=active_run_id,
                status="ABORTED",
                exit_code=1,
                preflight=preflight,
                gate_reports=[gate_map[k] for k in sorted(gate_map)],
                error_message="PDF is password-locked or failed Stage 0 preflight.",
            )

        s0_cache_k = stage0_key(preflight.source_sha256, "0.2.1", "pypdf", "none")
        pages_by_num = {p.page_number: p for p in preflight.pages}
        rules = bucket_rules or default_datasheet_pinout_rules()

        table_parser = PdfPlumberParser(cache=self.cache, pdf_sha256=preflight.source_sha256)
        vector_parser = VectorGeometryParser()
        renderer = VisualRenderer(cache=self.cache, pdf_sha256=preflight.source_sha256)

        parsed_pin_tables: dict[int, TableParseResult] = {}
        parsed_af_tables: dict[int, TableParseResult] = {}

        overrides: dict[str, Any] = dict(initial_overrides or {})
        routing: RoutingReport | None = None
        final_result: DatasheetPinoutResult | None = None
        validation: ValidationReport | None = None
        backtrack_count = 0

        if not _record_transition(0, 1, "Stage 0 preflight passed"):
            return PipelineRunResult(
                run_id=active_run_id,
                status="BUDGET_OR_LIMIT_EXCEEDED",
                exit_code=3,
                preflight=preflight,
                gate_reports=[gate_map[k] for k in sorted(gate_map)],
                transitions=transitions,
            )

        while True:
            # --- Stage 1 + Gate 1 ---
            state_sig = compute_merkle_key(
                "pipeline_state",
                {"stage": 1, "overrides": overrides, "target_package": target_package},
            )
            if state_sig in visited_states:
                return PipelineRunResult(
                    run_id=active_run_id,
                    status="CYCLE_DETECTED",
                    exit_code=3,
                    preflight=preflight,
                    routing=routing,
                    extraction_result=final_result,
                    validation=validation,
                    gate_reports=[gate_map[k] for k in sorted(gate_map)],
                    transitions=transitions,
                    backtrack_count=backtrack_count,
                    cycle_detected=True,
                    llm_metas=llm_metas,
                    error_message="Cycle detected in Stage 1 routing state.",
                )
            visited_states.add(state_sig)

            routing = run_router(
                pdf_path,
                preflight,
                profile_id="datasheet.pinout",
                routing_mode=RoutingMode.SELECTIVE_BUCKETS,
                bucket_rules=rules,
                params={"package": target_package},
                overrides=overrides or None,
                metadata_extractor=lambda texts: {"detected_packages": detect_package_candidates(texts)},
                cache=self.cache,
                s0_cache_key=s0_cache_k,
                password=password,
            )
            g1 = Stage1Gate().evaluate(
                routing,
                preflight,
                required_buckets=["pin_def_pages"],
                target_package=target_package,
            )
            self._record_gate(active_run_id, gate_map, g1, commit_ledger=False)

            detected_pkgs: list[str] = list(routing.profile_metadata.get("detected_packages", []))
            resolved_pkg = target_package
            if not resolved_pkg:
                if len(detected_pkgs) == 1:
                    resolved_pkg = detected_pkgs[0]
                elif detected_pkgs:
                    return PipelineRunResult(
                        run_id=active_run_id,
                        status="FAILED_VALIDATION",
                        exit_code=2,
                        preflight=preflight,
                        routing=routing,
                        gate_reports=[gate_map[k] for k in sorted(gate_map)],
                        transitions=transitions,
                        error_message=(
                            f"Multiple packages detected ({detected_pkgs}); "
                            f"specify --param package={detected_pkgs[0]} explicitly."
                        ),
                    )
                else:
                    resolved_pkg = "UNKNOWN"

            pin_pages = list(routing.buckets.get("pin_def_pages", []))
            af_pages = list(routing.buckets.get("af_matrix_pages", []))
            diag_pages = list(routing.buckets.get("diagram_pages", []))

            if not _record_transition(1, 2, f"Routed {len(pin_pages)} pin / {len(diag_pages)} diagram pages", pin_pages):
                return PipelineRunResult(
                    run_id=active_run_id,
                    status="BUDGET_OR_LIMIT_EXCEEDED",
                    exit_code=3,
                    preflight=preflight,
                    routing=routing,
                    extraction_result=final_result,
                    validation=validation,
                    gate_reports=[gate_map[k] for k in sorted(gate_map)],
                    transitions=transitions,
                    backtrack_count=backtrack_count,
                    llm_metas=llm_metas,
                )

            # --- Stage 2 + Gate 2 (Incremental dirty parsing) ---
            prev_headers: list[str] | None = None
            prev_pg: int | None = None
            for pg in sorted(pin_pages):
                gap = (pg - prev_pg) if prev_pg is not None else 1
                if pg not in parsed_pin_tables:
                    raw_tbl = table_parser.parse_page(
                        pdf_path,
                        pages_by_num[pg],
                        prev_headers=prev_headers,
                        page_gap=gap,
                        password=password,
                    )
                    parsed_pin_tables[pg] = self._maybe_escalate_ocr(
                        pdf_path,
                        pages_by_num[pg],
                        raw_tbl,
                        preflight,
                        password=password,
                    )
                res = parsed_pin_tables[pg]
                if res.detected_headers:
                    prev_headers = res.detected_headers
                prev_pg = pg

            prev_af_headers: list[str] | None = None
            prev_af_pg: int | None = None
            for pg in sorted(af_pages):
                gap = (pg - prev_af_pg) if prev_af_pg is not None else 1
                if pg not in parsed_af_tables:
                    parsed_af_tables[pg] = table_parser.parse_page(
                        pdf_path,
                        pages_by_num[pg],
                        prev_headers=prev_af_headers,
                        page_gap=gap,
                        password=password,
                    )
                res = parsed_af_tables[pg]
                if res.detected_headers:
                    prev_af_headers = res.detected_headers
                prev_af_pg = pg

            ordered_pin_tables = [parsed_pin_tables[pg] for pg in sorted(pin_pages) if pg in parsed_pin_tables]
            ordered_af_tables = [parsed_af_tables[pg] for pg in sorted(af_pages) if pg in parsed_af_tables]

            g2 = Stage2Gate().evaluate(ordered_pin_tables, expected_pages=sorted(pin_pages))
            self._record_gate(active_run_id, gate_map, g2, commit_ledger=False)

            if not _record_transition(2, 3, "Stage 2 multi-track parsing complete", sorted(pin_pages)):
                return PipelineRunResult(
                    run_id=active_run_id,
                    status="BUDGET_OR_LIMIT_EXCEEDED",
                    exit_code=3,
                    preflight=preflight,
                    routing=routing,
                    extraction_result=final_result,
                    validation=validation,
                    gate_reports=[gate_map[k] for k in sorted(gate_map)],
                    transitions=transitions,
                    backtrack_count=backtrack_count,
                    llm_metas=llm_metas,
                )

            # --- Stage 3 + Gate 3 ---
            try:
                pins = extract_pinout_deterministic(ordered_pin_tables, target_package=resolved_pkg)

                if not pins and self.provider is not None and ordered_pin_tables:
                    windows = build_chunk_windows([t.page_number for t in ordered_pin_tables], chunk_size=4)
                    md_map = {t.page_number: t.markdown for t in ordered_pin_tables}
                    img_map: dict[int, bytes] = {}
                    for t in ordered_pin_tables:
                        if t.telemetry.require_visual_assist:
                            png, _ = renderer.render_page(pdf_path, pages_by_num[t.page_number], password=password)
                            img_map[t.page_number] = png
                    pins, chunk_metas = extract_pinout_llm_fallback(
                        provider=self.provider,
                        windows=windows,
                        page_markdowns=md_map,
                        target_package=resolved_pkg,
                        page_images=img_map or None,
                    )
                    llm_metas.extend(chunk_metas)

                af_map = extract_af_matrix_deterministic(ordered_af_tables)
                pins = join_af_matrix(pins, af_map)

                visual_entries = None
                if use_visual_check and diag_pages:
                    matched_diagrams = match_diagram_pages_for_package(
                        pdf_path,
                        diag_pages,
                        target_package=resolved_pkg,
                        password=password,
                    )
                    vis_list, vis_metas = extract_visual_track(
                        pdf_path,
                        matched_diagrams,
                        pages_by_num,
                        target_package=resolved_pkg,
                        vector_parser=vector_parser,
                        renderer=renderer,
                        provider=self.provider,
                        password=password,
                    )
                    llm_metas.extend(vis_metas)
                    if vis_list:
                        visual_entries = vis_list
            except BudgetExceededError as exc:
                return PipelineRunResult(
                    run_id=active_run_id,
                    status="BUDGET_OR_LIMIT_EXCEEDED",
                    exit_code=3,
                    preflight=preflight,
                    routing=routing,
                    gate_reports=[gate_map[k] for k in sorted(gate_map)],
                    transitions=transitions,
                    backtrack_count=backtrack_count,
                    llm_metas=llm_metas,
                    error_message=str(exc),
                )

            g3 = Stage3Gate().evaluate(
                item_count=len(pins),
                item_source_pages=[p.source_pages for p in pins],
                allowed_pages=set(pin_pages) | set(af_pages),
            )
            self._record_gate(active_run_id, gate_map, g3, commit_ledger=False)

            if not _record_transition(3, 4, f"Extracted {len(pins)} pins for {resolved_pkg}"):
                return PipelineRunResult(
                    run_id=active_run_id,
                    status="BUDGET_OR_LIMIT_EXCEEDED",
                    exit_code=3,
                    preflight=preflight,
                    routing=routing,
                    extraction_result=final_result,
                    validation=validation,
                    gate_reports=[gate_map[k] for k in sorted(gate_map)],
                    transitions=transitions,
                    backtrack_count=backtrack_count,
                    llm_metas=llm_metas,
                )

            # --- Stage 4 + Gate 4 ---
            family, _expected_n = parse_package_spec(resolved_pkg)
            raw_result = DatasheetPinoutResult(
                package_name=resolved_pkg,
                package_family=family,
                source_file=str(pdf_path),
                source_sha256=preflight.source_sha256,
                pins=pins,
            )
            final_result, validation = validate_pinout(raw_result, visual_entries=visual_entries)
            g4 = Stage4Gate().evaluate(validation, policy_mode=self.settings.policy_mode)
            self._record_gate(active_run_id, gate_map, g4, commit_ledger=False)

            if validation.passed:
                # Commit final Stage 1..4 immutable decisions to Run Store ledger
                for st in (1, 2, 3, 4):
                    if st in gate_map:
                        self._record_gate(active_run_id, gate_map, gate_map[st], commit_ledger=True)
                self._record_flywheel_sample(
                    run_id=active_run_id,
                    profile_id="datasheet.pinout",
                    pdf_path=pdf_path,
                    preflight=preflight,
                    page_markdowns={
                        pg: parsed_pin_tables[pg].markdown
                        for pg in sorted(pin_pages)
                        if pg in parsed_pin_tables
                    },
                    result_model=final_result,
                    validation=validation,
                )
                manifest = self._build_manifest(
                    run_id=active_run_id,
                    profile_id="datasheet.pinout",
                    profile_version="0.3.0",
                    pdf_path=pdf_path,
                    preflight=preflight,
                    gate_map=gate_map,
                    transitions=transitions,
                    llm_metas=llm_metas,
                )
                return PipelineRunResult(
                    run_id=active_run_id,
                    status="PASSED",
                    exit_code=0,
                    preflight=preflight,
                    routing=routing,
                    extraction_result=final_result,
                    validation=validation,
                    gate_reports=[gate_map[k] for k in sorted(gate_map)],
                    audit_manifest=manifest,
                    transitions=transitions,
                    backtrack_count=backtrack_count,
                    llm_metas=llm_metas,
                )

            # --- Bounded Cross-Stage Auto-Backtracking (S4 -> S1 on Missing Pins) ---
            issue_codes = {i.code for i in validation.issues}
            missing_pin_signal = (
                "MISSING_PIN" in issue_codes
                or (
                    "PIN_COUNT_MISMATCH" in issue_codes
                    and validation.expected_item_count is not None
                    and validation.actual_item_count < validation.expected_item_count
                )
            )
            if (
                self.settings.allow_backtrack
                and missing_pin_signal
                and edge_backtracks[(4, 1)] < self.settings.max_backtracks_per_edge
            ):
                extra_pages = _compute_backtrack_candidate_pages(pin_pages, preflight, expand_radius=2)
                if extra_pages:
                    edge_backtracks[(4, 1)] += 1
                    backtrack_count += 1
                    existing_added = list(overrides.get("add_pages", {}).get("pin_def_pages", []))
                    overrides["add_pages"] = {
                        **dict(overrides.get("add_pages", {})),
                        "pin_def_pages": sorted(set(existing_added) | set(extra_pages)),
                    }
                    if not _record_transition(
                        4,
                        1,
                        f"Auto-backtrack S4->S1: missing pins detected; adding candidate pages {extra_pages}",
                        extra_pages,
                    ):
                        return PipelineRunResult(
                            run_id=active_run_id,
                            status="BUDGET_OR_LIMIT_EXCEEDED",
                            exit_code=3,
                            preflight=preflight,
                            routing=routing,
                            extraction_result=final_result,
                            validation=validation,
                            gate_reports=[gate_map[k] for k in sorted(gate_map)],
                            transitions=transitions,
                            backtrack_count=backtrack_count,
                            llm_metas=llm_metas,
                        )
                    continue

            # Finalize decisions and manifest on non-passing termination
            for st in (1, 2, 3, 4):
                if st in gate_map:
                    self._record_gate(active_run_id, gate_map, gate_map[st], commit_ledger=True)
            manifest = self._build_manifest(
                run_id=active_run_id,
                profile_id="datasheet.pinout",
                profile_version="0.1.0",
                pdf_path=pdf_path,
                preflight=preflight,
                gate_map=gate_map,
                transitions=transitions,
                llm_metas=llm_metas,
            )
            return PipelineRunResult(
                run_id=active_run_id,
                status="FAILED_VALIDATION",
                exit_code=2,
                preflight=preflight,
                routing=routing,
                extraction_result=final_result,
                validation=validation,
                gate_reports=[gate_map[k] for k in sorted(gate_map)],
                audit_manifest=manifest,
                transitions=transitions,
                backtrack_count=backtrack_count,
                llm_metas=llm_metas,
            )
