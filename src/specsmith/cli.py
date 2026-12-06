"""SpecSmith Unix-pipeline CLI (clean JSON on stdout; progress/warnings strictly on stderr)."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
from pydantic import BaseModel
from rich.console import Console

from specsmith import __version__
from specsmith.config import AirGapViolationError, GatePolicyMode, ProviderKind, SpecSmithSettings
from specsmith.core.cache import ImmutableLedgerError, SpecSmithCache
from specsmith.core.pipeline import SpecSmithPipeline
from specsmith.core.preflight import PreflightError, run_preflight
from specsmith.core.router import (
    default_datasheet_pinout_rules,
    detect_package_candidates,
    run_router,
)
from specsmith.core.schemas import GateDecision
from specsmith.exporters.audit_exporter import export_audit_manifest
from specsmith.exporters.excel_exporter import ExcelTableBuilder
from specsmith.exporters.json_exporter import export_json, model_to_json_str
from specsmith.flywheel.exporter import export_verified_dataset, inspect_flywheel_stats
from specsmith.flywheel.modelfile import write_ollama_modelfile
from specsmith.gates.base import build_auto_decision, compute_report_sha256
from specsmith.gates.stage0_gate import Stage0Gate
from specsmith.gates.stage1_gate import Stage1Gate
from specsmith.gates.stage5_gate import Stage5Gate
from specsmith.profiles import build_default_registry
from specsmith.profiles.base import ProfileNotFoundError
from specsmith.providers.base import BaseLLMProvider
from specsmith.providers.ollama_provider import OllamaProvider

err_console = Console(stderr=True)

app = typer.Typer(
    name="specsmith",
    help="Local-first, zero-paid-API, stage-gated PDF parsing engine.",
    no_args_is_help=True,
)
gate_app = typer.Typer(help="Inspect and commit immutable Stage Gate verification decisions.")
cache_app = typer.Typer(help="Inspect disk usage or purge SpecSmith's Merkle CAS cache.")
dataset_app = typer.Typer(help="Zero-cost verified data flywheel: export SFT JSONL & Ollama Modelfiles.")
app.add_typer(gate_app, name="gate")
app.add_typer(cache_app, name="cache")
app.add_typer(dataset_app, name="dataset")


def _parse_kv_params(params: list[str] | None) -> dict[str, Any]:
    parsed: dict[str, Any] = {}
    for item in params or []:
        if "=" not in item:
            raise typer.BadParameter(f"Invalid --param '{item}'; expected key=value format.")
        key, val = item.split("=", 1)
        parsed[key.strip()] = val.strip()
    return parsed


@app.command()
def version() -> None:
    """Print SpecSmith version."""
    typer.echo(f"specsmith {__version__}")


@app.command()
def profiles() -> None:
    """List installed domain profiles."""
    registry = build_default_registry()
    for profile_id in registry.list_profiles():
        profile = registry.get(profile_id)
        typer.echo(f"{profile.profile_id} ({profile.version}) - {profile.description}")


@app.command()
def inspect(
    pdf_path: Annotated[Path, typer.Argument(help="Path to the input PDF file.")],
    profile: Annotated[str, typer.Option("--profile", help="Target domain profile ID.")] = "datasheet.pinout",
    air_gap: Annotated[bool, typer.Option("--air-gap", help="Enable fail-closed offline Air-Gap mode.")] = False,
) -> None:
    """Run Stage 0 Preflight + Stage 1 Routing (0 LLM cost) and print clean JSON to stdout."""
    settings = SpecSmithSettings(air_gap=air_gap)
    settings.apply_air_gap_env()
    try:
        pf = run_preflight(pdf_path, settings=settings)
    except PreflightError as exc:
        err_console.print(f"[red]Preflight error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    registry = build_default_registry()
    try:
        prof = registry.get(profile)
    except ProfileNotFoundError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    g0 = Stage0Gate().evaluate(pf)
    rules = (
        default_datasheet_pinout_rules()
        if profile == "datasheet.pinout"
        else prof.bucket_rules()
    )
    rt = run_router(
        pdf_path,
        pf,
        profile_id=profile,
        routing_mode=prof.routing_mode,
        bucket_rules=rules,
        metadata_extractor=(
            (lambda texts: {"detected_packages": detect_package_candidates(texts)})
            if profile == "datasheet.pinout"
            else None
        ),
    )
    g1 = Stage1Gate().evaluate(rt, pf)

    payload = {
        "source_file": pf.source_file,
        "source_sha256": pf.source_sha256,
        "page_count": pf.page_count,
        "encryption": pf.encryption.value,
        "typologies": dict(Counter(p.typology.value for p in pf.pages)),
        "routing_method": rt.routing_method,
        "toc_page_offset": rt.toc_page_offset,
        "buckets": rt.buckets,
        "profile_metadata": rt.profile_metadata,
        "gate0_status": g0.status.value,
        "gate1_status": g1.status.value,
    }
    typer.echo(json.dumps(payload, indent=2))


@app.command()
def run(
    pdf_path: Annotated[Path, typer.Argument(help="Path to the input PDF file.")],
    profile: Annotated[str, typer.Option("--profile", help="Domain profile ID.")] = "datasheet.pinout",
    param: Annotated[list[str] | None, typer.Option("--param", help="Repeatable key=value profile params.")] = None,
    provider: Annotated[ProviderKind, typer.Option("--provider", help="LLM provider ('none' for 0-LLM, 'ollama' local).")] = "none",
    base_url: Annotated[str | None, typer.Option("--base-url", help="Local Ollama/OpenAI-compat base URL.")] = None,
    model: Annotated[str | None, typer.Option("--model", help="Model ID for local provider.")] = None,
    policy: Annotated[GatePolicyMode, typer.Option("--policy", help="Gate policy mode.")] = "strict",
    air_gap: Annotated[bool, typer.Option("--air-gap", help="Enable fail-closed offline Air-Gap mode.")] = False,
    ephemeral: Annotated[bool, typer.Option("--ephemeral", help="Wipe temporary cache immediately on exit.")] = False,
    no_backtrack: Annotated[bool, typer.Option("--no-backtrack", help="Disable S4->S1 auto-backtracking.")] = False,
    no_visual: Annotated[bool, typer.Option("--no-visual", help="Skip Track B diagram cross-verification.")] = False,
    output_format: Annotated[Literal["json", "excel"], typer.Option("--format", help="Output format.")] = "json",
    out: Annotated[Path | None, typer.Option("--out", "-o", help="Output file path (.json or .xlsx).")] = None,
    audit_out: Annotated[Path | None, typer.Option("--audit-out", help="Optional path to write audit_manifest.json.")] = None,
    cache_dir: Annotated[Path, typer.Option("--cache-dir", help="Cache root directory.")] = Path(".specsmith_cache"),
) -> None:
    """Execute the full Stage 0..5 gated pipeline and output JSON (stdout) or Excel workbook."""
    settings = SpecSmithSettings(
        cache_dir=cache_dir,
        ephemeral=ephemeral,
        policy_mode=policy,
        allow_backtrack=(not no_backtrack),
        provider=provider,
        air_gap=air_gap,
    )
    try:
        settings.validate_provider_allowed(provider)
    except AirGapViolationError as exc:
        err_console.print(f"[red]Air-Gap violation:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    registry = build_default_registry()
    try:
        prof = registry.get(profile)
    except ProfileNotFoundError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    kv_params = _parse_kv_params(param)
    llm_provider: BaseLLMProvider | None = None
    if provider in ("ollama", "openai_compat"):
        llm_provider = OllamaProvider(settings=settings, model_id=model, base_url=base_url)

    with SpecSmithCache(settings.cache_dir, max_cache_size_mb=settings.max_cache_size_mb, ephemeral=settings.ephemeral) as cache:
        pipeline = SpecSmithPipeline(settings=settings, cache=cache, provider=llm_provider)

        if profile == "generic":
            run_res = pipeline.run_generic(pdf_path)
            result_model: BaseModel | None = run_res.generic_result
            primary_sheet = prof.primary_sheet_name
            expected_items = prof.expected_item_count(result_model) if result_model else 0
            summary_meta: dict[str, Any] = {
                "Run ID": run_res.run_id,
                "Profile": "generic",
                "Source File": str(pdf_path),
            }
        elif profile == "datasheet.pinout":
            target_pkg = str(kv_params["package"]) if "package" in kv_params else None
            run_res = pipeline.run_datasheet_pinout(
                pdf_path,
                target_package=target_pkg,
                use_visual_check=(not no_visual),
            )
            result_model = run_res.extraction_result
            primary_sheet = prof.primary_sheet_name
            expected_items = prof.expected_item_count(result_model) if result_model else 0
            summary_meta = {
                "Run ID": run_res.run_id,
                "Profile": "datasheet.pinout",
                "Target Package": run_res.extraction_result.package_name if run_res.extraction_result else (target_pkg or ""),
                "Source File": str(pdf_path),
            }
        else:
            parsed_params = prof.parse_params(kv_params)
            run_res = pipeline.run_profile(pdf_path, prof, params=parsed_params)
            result_model = run_res.profile_result if isinstance(run_res.profile_result, BaseModel) else None
            primary_sheet = prof.primary_sheet_name
            expected_items = prof.expected_item_count(result_model) if result_model else 0
            summary_meta = {
                "Run ID": run_res.run_id,
                "Profile": prof.profile_id,
                "Source File": str(pdf_path),
            }

        if run_res.status == "ABORTED" or result_model is None or run_res.validation is None:
            err_console.print(f"[red]Run {run_res.run_id} failed ({run_res.status}):[/red] {run_res.error_message}")
            raise typer.Exit(code=run_res.exit_code)

        # Stage 5 Export + Gate 5 Verification
        written_json: Path | None = None
        written_excel: Path | None = None
        written_audit: Path | None = None

        if audit_out is not None and run_res.audit_manifest is not None:
            written_audit = export_audit_manifest(run_res.audit_manifest, audit_out)

        if output_format == "excel":
            excel_target = out or Path(f"{pdf_path.stem}_specsmith.xlsx")
            sheets = prof.to_tabular_views(result_model, run_res.validation)
            written_excel = ExcelTableBuilder().export(
                excel_target,
                summary_metadata=summary_meta,
                validation=run_res.validation,
                sheets=sheets,
                gate_reports=run_res.gate_reports,
                audit_manifest=run_res.audit_manifest,
            )
            g5 = Stage5Gate().evaluate(
                expected_item_count=expected_items,
                excel_path=written_excel,
                excel_primary_sheet=primary_sheet,
                audit_manifest_path=written_audit,
            )
            cache.write_gate_report(run_res.run_id, g5)
            cache.commit_gate_decision(build_auto_decision(run_id=run_res.run_id, report=g5, policy_mode=policy))
            err_console.print(f"[green]Exported Excel:[/green] {written_excel} (Gate 5: {g5.status.value})")
            typer.echo(
                json.dumps(
                    {
                        "run_id": run_res.run_id,
                        "status": run_res.status,
                        "excel_path": str(written_excel),
                        "audit_manifest_path": str(written_audit) if written_audit else None,
                        "gate5_status": g5.status.value,
                        "validation": run_res.validation.model_dump(),
                    },
                    indent=2,
                )
            )
        else:
            if out is not None:
                written_json = export_json(result_model, out)
                g5 = Stage5Gate().evaluate(
                    expected_item_count=expected_items,
                    json_path=written_json,
                    audit_manifest_path=written_audit,
                )
                cache.write_gate_report(run_res.run_id, g5)
                cache.commit_gate_decision(build_auto_decision(run_id=run_res.run_id, report=g5, policy_mode=policy))
                err_console.print(f"[green]Exported JSON:[/green] {written_json} (Gate 5: {g5.status.value})")
            else:
                # Pure JSON to stdout for seamless `| jq` piping!
                typer.echo(model_to_json_str(result_model))

        raise typer.Exit(code=run_res.exit_code)


@app.command()
def validate(
    json_path: Annotated[Path, typer.Argument(help="Path to an exported extraction result JSON file.")],
    profile: Annotated[str, typer.Option("--profile", help="Domain profile ID.")] = "datasheet.pinout",
) -> None:
    """Re-run 100% deterministic Stage 4 rules on an existing or manually edited JSON result."""
    if not json_path.is_file():
        err_console.print(f"[red]File not found:[/red] {json_path}")
        raise typer.Exit(code=1)

    raw = json_path.read_bytes()
    registry = build_default_registry()
    try:
        prof = registry.get(profile)
    except ProfileNotFoundError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    model: BaseModel = prof.result_model.model_validate_json(raw)
    report = prof.validate_extraction(model)
    typer.echo(model_to_json_str(report))
    raise typer.Exit(code=0 if report.passed else 2)


@gate_app.command("verify")
def gate_verify(
    run_id: Annotated[str, typer.Argument(help="Run ID inside .specsmith_cache/runs/.")],
    stage: Annotated[int, typer.Option("--stage", min=0, max=5, help="Stage number (0..5).")],
    cache_dir: Annotated[Path, typer.Option("--cache-dir")] = Path(".specsmith_cache"),
) -> None:
    """Print the persisted StageGateReport JSON (incl. AgentAuditPacket) for a stage."""
    cache = SpecSmithCache(cache_dir)
    report = cache.read_gate_report(run_id, stage)
    if report is None:
        err_console.print(f"[red]No Stage {stage} gate report found for run '{run_id}'.[/red]")
        raise typer.Exit(code=1)
    typer.echo(model_to_json_str(report))


@gate_app.command("commit")
def gate_commit(
    run_id: Annotated[str, typer.Argument(help="Run ID inside .specsmith_cache/runs/.")],
    stage: Annotated[int, typer.Option("--stage", min=0, max=5, help="Stage number (0..5).")],
    verdict: Annotated[Literal["PASS", "WARN_APPROVED", "FAIL"], typer.Option("--verdict")],
    evidence: Annotated[str, typer.Option("--evidence", help="Audit evidence summary.")],
    decided_by: Annotated[Literal["agent_skill", "human"], typer.Option("--by")] = "agent_skill",
    cache_dir: Annotated[Path, typer.Option("--cache-dir")] = Path(".specsmith_cache"),
) -> None:
    """Commit an immutable GateDecision into the run ledger."""
    cache = SpecSmithCache(cache_dir)
    report = cache.read_gate_report(run_id, stage)
    if report is None:
        err_console.print(f"[red]Cannot commit decision: no Stage {stage} report found for '{run_id}'.[/red]")
        raise typer.Exit(code=1)
    decision = GateDecision(
        run_id=run_id,
        stage=stage,
        verdict=verdict,
        decided_by=decided_by,
        gate_report_sha256=compute_report_sha256(report),
        evidence_summary=evidence,
    )
    try:
        cache.commit_gate_decision(decision)
    except ImmutableLedgerError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    typer.echo(model_to_json_str(decision))


@cache_app.command("status")
def cache_status(
    cache_dir: Annotated[Path, typer.Option("--cache-dir")] = Path(".specsmith_cache"),
) -> None:
    """Report Merkle CAS cache disk usage (JSON vs PNG images)."""
    cache = SpecSmithCache(cache_dir)
    typer.echo(model_to_json_str(cache.status()))


@cache_app.command("purge")
def cache_purge(
    images_only: Annotated[bool, typer.Option("--images-only", help="Only delete cached PNGs; keep JSON.")] = False,
    older_than_days: Annotated[float | None, typer.Option("--older-than-days")] = None,
    include_runs: Annotated[bool, typer.Option("--include-runs")] = False,
    cache_dir: Annotated[Path, typer.Option("--cache-dir")] = Path(".specsmith_cache"),
) -> None:
    """Purge cached SpecSmith artifacts to reclaim disk space."""
    cache = SpecSmithCache(cache_dir)
    result = cache.purge(
        images_only=images_only,
        older_than_days=older_than_days,
        include_runs=include_runs,
    )
    typer.echo(model_to_json_str(result))


@dataset_app.command("stats")
def dataset_stats(
    profile: Annotated[str | None, typer.Option("--profile", help="Optional profile ID filter.")] = None,
    cache_dir: Annotated[Path, typer.Option("--cache-dir")] = Path(".specsmith_cache"),
) -> None:
    """Report how many Stage-4-verified gold samples are ready in the local flywheel cache."""
    stats = inspect_flywheel_stats(cache_dir, profile_filter=profile)
    typer.echo(model_to_json_str(stats))


@dataset_app.command("export")
def dataset_export(
    out: Annotated[Path, typer.Option("--out", "-o", help="Destination ChatML SFT .jsonl file.")],
    profile: Annotated[str | None, typer.Option("--profile", help="Optional profile ID filter.")] = None,
    cache_dir: Annotated[Path, typer.Option("--cache-dir")] = Path(".specsmith_cache"),
) -> None:
    """Export Stage-4-verified (0 errors, 0 conflicts) gold runs to ChatML SFT JSONL."""
    stats = export_verified_dataset(cache_dir, out, profile_filter=profile)
    err_console.print(
        f"[green]Exported {stats.exported_samples} verified sample(s) -> {out}[/green]"
    )
    typer.echo(model_to_json_str(stats))


@dataset_app.command("modelfile")
def dataset_modelfile(
    out: Annotated[Path, typer.Option("--out", "-o", help="Destination Ollama Modelfile path.")] = Path("Modelfile"),
    base_model: Annotated[str, typer.Option("--base-model", help="Base Ollama model ID.")] = "qwen2.5:3b",
    adapter_path: Annotated[str | None, typer.Option("--adapter-path", help="Optional LoRA adapter directory/file.")] = None,
    gguf_path: Annotated[str | None, typer.Option("--gguf-path", help="Optional merged GGUF weights file.")] = None,
    num_ctx: Annotated[int, typer.Option("--num-ctx", min=2048)] = 8192,
    profile: Annotated[str | None, typer.Option("--profile", help="Optional target domain profile.")] = None,
) -> None:
    """Generate an Ollama Modelfile for `ollama create specsmith-3b -f Modelfile`."""
    try:
        written = write_ollama_modelfile(
            out,
            base_model=base_model,
            adapter_path=adapter_path,
            gguf_path=gguf_path,
            num_ctx=num_ctx,
            profile_id=profile,
        )
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps({"modelfile_path": str(written), "base_model": base_model, "num_ctx": num_ctx}, indent=2))
