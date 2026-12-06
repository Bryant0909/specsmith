"""Unit tests for v0.2 upgraded `generic` profile (deterministic KV/headings + Ollama semantic)."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from specsmith.config import SpecSmithSettings
from specsmith.core.cache import SpecSmithCache
from specsmith.core.pipeline import SpecSmithPipeline
from specsmith.core.schemas import PageTelemetry, PageTypology
from specsmith.profiles.generic.extractor import extract_generic_deterministic
from specsmith.profiles.generic.schemas import GenericPageExtract
from specsmith.providers.base import BaseLLMProvider, BudgetExceededError, LLMGenerationMeta
from tests.fixtures.pdf_factory import build_mcu_datasheet_pdf

ModelT = TypeVar("ModelT", bound=BaseModel)


class _StubLocalOllamaProvider(BaseLLMProvider):
    """Deterministic in-memory stand-in for local Ollama (`http://localhost:11434/v1`)."""

    provider_id = "ollama"

    def __init__(self, *, fail_budget: bool = False) -> None:
        self.model_id = "qwen2.5:7b"
        self.calls = 0
        self.fail_budget = fail_budget

    def _complete_raw(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        images: list[bytes] | None = None,
    ) -> tuple[str, int, int, str]:
        return ("{}", 0, 0, self.model_id)

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_data: str,
        task_instruction: str,
        response_model: type[ModelT],
        images: list[bytes] | None = None,
    ) -> tuple[ModelT, LLMGenerationMeta]:
        self.calls += 1
        if self.fail_budget:
            raise BudgetExceededError("Simulated token budget cap exceeded.")
        payload = {
            "title": "STM32-Style Synthetic MCU Datasheet",
            "summary": "Covers LQFP8 and LFBGA12 pinouts and alternate functions.",
            "key_points": ["Supports LQFP8 package", "Contains 8 numbered pins"],
            "entities": [
                {
                    "name": "LQFP8",
                    "category": "package",
                    "context": "8-pin quad flat package",
                    "source_pages": [1],
                }
            ],
            "key_values": [
                {
                    "key": "Supply Voltage",
                    "value": "3.3V",
                    "source_pages": [1],
                }
            ],
        }
        parsed = response_model.model_validate(payload)
        meta = LLMGenerationMeta(
            provider="ollama",
            model_id=self.model_id,
            resolved_model_version=self.model_id,
            prompt_sha256="a" * 64,
            schema_sha256="b" * 64,
            input_tokens=120,
            output_tokens=60,
            cost_usd=0.0,
        )
        return parsed, meta


def test_generic_deterministic_extracts_headings_and_kv_pairs() -> None:
    pages = [
        GenericPageExtract(
            page_number=1,
            typology=PageTypology.NATIVE_VECTOR,
            markdown=(
                "# Hardware Specification\n"
                "1.1 Electrical Ratings\n"
                "Operating Voltage: 1.8V to 3.6V\n"
                "Reference URL: https://example.com/spec\n"
                "http://should-be-ignored.com\n"
                "Temperature Range: -40C to +85C\n"
            ),
            telemetry=PageTelemetry(page_number=1),
        )
    ]
    headings, kvs = extract_generic_deterministic(pages)
    assert len(headings) == 2
    assert headings[0].text == "Hardware Specification"
    assert headings[1].text == "1.1 Electrical Ratings"
    kv_map = {kv.key: kv for kv in kvs}
    assert kv_map["Operating Voltage"].value == "1.8V to 3.6V"
    assert kv_map["Operating Voltage"].source_pages == [1]
    assert kv_map["Temperature Range"].value == "-40C to +85C"
    assert "http" not in kv_map


def test_pipeline_run_generic_with_local_ollama_semantic_and_cache(tmp_path: Path) -> None:
    pdf = build_mcu_datasheet_pdf(tmp_path / "doc.pdf")
    provider = _StubLocalOllamaProvider()
    with SpecSmithCache(tmp_path / ".cache") as cache:
        pipe = SpecSmithPipeline(
            settings=SpecSmithSettings(provider="ollama"),
            cache=cache,
            provider=provider,
        )
        res1 = pipe.run_generic(pdf, max_pages_to_parse=2)
        assert res1.status == "PASSED"
        assert res1.exit_code == 0
        assert res1.generic_result is not None
        assert res1.generic_result.semantic_summary is not None
        assert res1.generic_result.semantic_summary.title == "STM32-Style Synthetic MCU Datasheet"
        assert any(e.name == "LQFP8" for e in res1.generic_result.semantic_summary.entities)
        assert any(kv.key == "Supply Voltage" for kv in res1.generic_result.key_values)
        assert res1.audit_manifest is not None
        assert res1.audit_manifest.total_cost_usd == 0.0
        assert provider.calls == 1

        # Second run hits Merkle CAS Stage 3 cache -> 0 new LLM calls!
        res2 = pipe.run_generic(pdf, max_pages_to_parse=2)
        assert res2.status == "PASSED"
        assert provider.calls == 1


def test_pipeline_run_generic_handles_budget_exceeded(tmp_path: Path) -> None:
    pdf = build_mcu_datasheet_pdf(tmp_path / "doc.pdf")
    provider = _StubLocalOllamaProvider(fail_budget=True)
    pipe = SpecSmithPipeline(settings=SpecSmithSettings(provider="ollama"), provider=provider)
    res = pipe.run_generic(pdf, max_pages_to_parse=2)
    assert res.status == "BUDGET_OR_LIMIT_EXCEEDED"
    assert res.exit_code == 3
