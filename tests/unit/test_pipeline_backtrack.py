"""End-to-end tests for Bounded Auto-Backtracking Pipeline (Stage 0 -> 4, S4->S1 recovery, cycle guard)."""

from __future__ import annotations

from pathlib import Path

from specsmith.config import SpecSmithSettings
from specsmith.core.cache import SpecSmithCache
from specsmith.core.pipeline import SpecSmithPipeline
from specsmith.core.router import BucketRule
from specsmith.profiles.datasheet_pinout.schemas import VerificationStatus
from tests.fixtures.pdf_factory import build_mcu_datasheet_pdf


def test_pipeline_zero_llm_full_run_passes_with_af_join_and_visual_verification(tmp_path: Path) -> None:
    pdf = build_mcu_datasheet_pdf(tmp_path / "mcu.pdf", include_outline=True)
    cache = SpecSmithCache(tmp_path / ".cache")
    pipeline = SpecSmithPipeline(settings=SpecSmithSettings(provider="none"), cache=cache)

    run = pipeline.run_datasheet_pinout(pdf, target_package="LQFP8")

    assert run.status == "PASSED"
    assert run.exit_code == 0
    assert run.backtrack_count == 0
    assert run.llm_metas == []  # 100% Zero-LLM!
    assert run.validation is not None
    assert run.validation.passed is True
    assert run.validation.verified_exact_count == 7
    assert run.validation.verified_alias_count == 1

    assert run.extraction_result is not None
    by_pin = {p.pin_number: p for p in run.extraction_result.pins}
    # Verify M3-03 AF Matrix Left Join merged Page 8 AFs onto Pin 3 (PA0-WKUP from Page 5)!
    assert by_pin["3"].verification_status == VerificationStatus.VERIFIED_ALIAS
    assert by_pin["3"].source_pages == [5, 8]
    assert {af.function_name for af in by_pin["3"].alternate_functions} == {
        "SYS_WKUP",
        "TIM2_CH1",
        "USART2_CTS",
    }


def test_pipeline_auto_backtracks_s4_to_s1_and_recovers_missing_page(tmp_path: Path) -> None:
    """Deliberately starve Stage 1 of Page 7 (Pins 5..8) -> Stage 4 triggers S4->S1 auto-backtrack -> PASS!"""
    pdf = build_mcu_datasheet_pdf(tmp_path / "mcu_no_outline.pdf", include_outline=False)

    # Custom rule that ONLY hits Page 5 (missing Page 7 where Pins 5..8 live!)
    starved_rules = [
        BucketRule(
            bucket_name="pin_def_pages",
            outline_patterns=[],
            text_patterns=[r"Decouple VDD"],  # Only present on Page 5!
            min_keyword_hits=1,
        ),
        BucketRule(
            bucket_name="af_matrix_pages",
            outline_patterns=[],
            text_patterns=[r"Alternate Function Mapping", r"AF7"],
            min_keyword_hits=2,
        ),
        BucketRule(
            bucket_name="diagram_pages",
            outline_patterns=[],
            text_patterns=[r"LQFP8 Top View"],
            min_keyword_hits=1,
        ),
    ]

    # 1) With allow_backtrack=False -> fails validation (missing pins 5..8)
    no_bt_pipeline = SpecSmithPipeline(settings=SpecSmithSettings(allow_backtrack=False, provider="none"))
    failed_run = no_bt_pipeline.run_datasheet_pinout(
        pdf, target_package="LQFP8", bucket_rules=starved_rules
    )
    assert failed_run.status == "FAILED_VALIDATION"
    assert failed_run.exit_code == 2
    assert failed_run.backtrack_count == 0
    assert failed_run.validation is not None
    assert any(i.code == "MISSING_PIN" for i in failed_run.validation.issues)

    # 2) With allow_backtrack=True (default) -> S4 detects missing pins -> S4->S1 adds p.6, p.7 -> PASS!
    auto_bt_pipeline = SpecSmithPipeline(settings=SpecSmithSettings(allow_backtrack=True, provider="none"))
    recovered = auto_bt_pipeline.run_datasheet_pinout(
        pdf, target_package="LQFP8", bucket_rules=starved_rules
    )
    assert recovered.status == "PASSED"
    assert recovered.exit_code == 0
    assert recovered.backtrack_count == 1
    assert any(t.from_stage == 4 and t.to_stage == 1 for t in recovered.transitions)
    assert recovered.extraction_result is not None
    assert len(recovered.extraction_result.pins) == 8


def test_pipeline_fails_fast_when_multiple_packages_and_no_param_given(tmp_path: Path) -> None:
    pdf = build_mcu_datasheet_pdf(tmp_path / "mcu.pdf", include_outline=True)
    pipeline = SpecSmithPipeline(settings=SpecSmithSettings(provider="none"))

    run = pipeline.run_datasheet_pinout(pdf, target_package=None)
    assert run.status == "FAILED_VALIDATION"
    assert run.exit_code == 2
    assert run.error_message is not None
    assert "Multiple packages detected" in run.error_message
