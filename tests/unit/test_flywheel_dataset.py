"""Unit & CLI tests for Phase 3 zero-cost verified data flywheel & Ollama Modelfile export."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from specsmith.cli import app
from specsmith.config import SpecSmithSettings
from specsmith.core.cache import SpecSmithCache
from specsmith.core.pipeline import SpecSmithPipeline
from specsmith.flywheel.exporter import (
    FLYWHEEL_FILENAME,
    VerifiedFlywheelSample,
    export_verified_dataset,
    record_verified_sample,
)
from specsmith.flywheel.modelfile import generate_ollama_modelfile
from specsmith.profiles.finance_10k.profile import Finance10KProfile
from specsmith.profiles.legal_contract.profile import LegalContractProfile
from tests.fixtures.pdf_factory import (
    build_financial_balance_sheet_pdf,
    build_legal_contract_pdf,
    build_mcu_datasheet_pdf,
)

runner = CliRunner()


def test_flywheel_rejects_unverified_or_conflicted_samples(tmp_path: Path) -> None:
    with SpecSmithCache(tmp_path / ".cache") as cache:
        bad_err = VerifiedFlywheelSample(
            run_id="run_err",
            specsmith_version="0.3.0",
            profile_id="finance.10k",
            source_file="bad.pdf",
            source_sha256="1" * 64,
            page_markdowns={1: "Total Assets $1250"},
            extracted_json={"line_items": []},
            validation_passed=False,
            error_count=1,
            conflict_count=0,
        )
        assert record_verified_sample(cache, bad_err) is None

        bad_conflict = bad_err.model_copy(
            update={"run_id": "run_conf", "validation_passed": True, "error_count": 0, "conflict_count": 2}
        )
        assert record_verified_sample(cache, bad_conflict) is None

        # Even if a poisoned JSON file is manually dropped into runs/, exporter MUST skip it!
        poison_dir = cache.runs_dir / "poison_run"
        poison_dir.mkdir(parents=True, exist_ok=True)
        (poison_dir / FLYWHEEL_FILENAME).write_text(bad_conflict.model_dump_json(), encoding="utf-8")

        out_jsonl = tmp_path / "train.jsonl"
        stats = export_verified_dataset(tmp_path / ".cache", out_jsonl)
        assert stats.exported_samples == 0
        assert stats.skipped_unverified == 1
        assert out_jsonl.read_text(encoding="utf-8") == ""


def test_pipeline_records_gold_samples_and_cli_exports_deduped_chatml_jsonl(tmp_path: Path) -> None:
    cache_dir = tmp_path / ".cache"
    mcu_pdf = build_mcu_datasheet_pdf(tmp_path / "mcu.pdf")
    fin_pdf = build_financial_balance_sheet_pdf(tmp_path / "bs.pdf", unbalanced=False)
    bad_fin_pdf = build_financial_balance_sheet_pdf(tmp_path / "bs_bad.pdf", unbalanced=True)
    nda_pdf = build_legal_contract_pdf(tmp_path / "nda.pdf", inject_broken_ref=False)

    with SpecSmithCache(cache_dir) as cache:
        pipe = SpecSmithPipeline(settings=SpecSmithSettings(cache_dir=cache_dir), cache=cache)
        # Run 3 passing documents + 1 duplicate + 1 failing document
        assert pipe.run_datasheet_pinout(mcu_pdf, target_package="LQFP8").status == "PASSED"
        assert pipe.run_datasheet_pinout(mcu_pdf, target_package="LQFP8").status == "PASSED"
        assert pipe.run_profile(fin_pdf, Finance10KProfile()).status == "PASSED"
        assert pipe.run_profile(bad_fin_pdf, Finance10KProfile()).status == "FAILED_VALIDATION"
        assert pipe.run_profile(nda_pdf, LegalContractProfile()).status == "PASSED"

    # 1. `specsmith dataset stats`
    st_res = runner.invoke(app, ["dataset", "stats", "--cache-dir", str(cache_dir)])
    assert st_res.exit_code == 0
    st_data = json.loads(st_res.stdout)
    assert st_data["exported_samples"] == 3
    assert st_data["skipped_duplicates"] == 1
    assert st_data["profiles_breakdown"] == {
        "datasheet.pinout": 1,
        "finance.10k": 1,
        "legal.contract": 1,
    }

    # 2. `specsmith dataset export`
    out_jsonl = tmp_path / "sft_dataset.jsonl"
    exp_res = runner.invoke(
        app,
        ["dataset", "export", "--out", str(out_jsonl), "--cache-dir", str(cache_dir)],
    )
    assert exp_res.exit_code == 0
    lines = [ln for ln in out_jsonl.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 3
    for ln in lines:
        rec = json.loads(ln)
        assert [m["role"] for m in rec["messages"]] == ["system", "user", "assistant"]
        assert "untrusted_pdf_data" in rec["messages"][0]["content"]
        # Assistant output must be valid JSON
        assistant_obj = json.loads(rec["messages"][2]["content"])
        assert isinstance(assistant_obj, dict)
        assert rec["metadata"]["profile_id"] in ("datasheet.pinout", "finance.10k", "legal.contract")

    # 3. Profile filter on export
    fin_jsonl = tmp_path / "fin_only.jsonl"
    fin_exp = runner.invoke(
        app,
        [
            "dataset",
            "export",
            "--out",
            str(fin_jsonl),
            "--profile",
            "finance.10k",
            "--cache-dir",
            str(cache_dir),
        ],
    )
    assert fin_exp.exit_code == 0
    assert json.loads(fin_exp.stdout)["exported_samples"] == 1


def test_ollama_modelfile_generator_and_cli(tmp_path: Path) -> None:
    mf = generate_ollama_modelfile(
        base_model="qwen2.5:3b",
        adapter_path="./lora_adapters",
        num_ctx=8192,
        profile_id="datasheet.pinout",
    )
    assert "FROM qwen2.5:3b" in mf
    assert "ADAPTER ./lora_adapters" in mf
    assert "PARAMETER temperature 0.0" in mf
    assert "PARAMETER num_ctx 8192" in mf
    assert "Target Domain Profile: datasheet.pinout" in mf

    with pytest.raises(ValueError, match="not both"):
        generate_ollama_modelfile(adapter_path="./a", gguf_path="./b.gguf")

    mf_out = tmp_path / "Modelfile"
    cli_res = runner.invoke(
        app,
        [
            "dataset",
            "modelfile",
            "--base-model",
            "qwen2.5:3b",
            "--gguf-path",
            "./specsmith-3b-q4.gguf",
            "--out",
            str(mf_out),
        ],
    )
    assert cli_res.exit_code == 0
    assert mf_out.is_file()
    assert "FROM ./specsmith-3b-q4.gguf" in mf_out.read_text(encoding="utf-8")
