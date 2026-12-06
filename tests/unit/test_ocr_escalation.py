"""Unit & integration tests for Stage 2 offline OCR auto-escalation and Ollama max_tokens guard."""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image
from pydantic import BaseModel

from specsmith.config import SpecSmithSettings
from specsmith.core.cache import SpecSmithCache
from specsmith.core.pipeline import SpecSmithPipeline
from specsmith.parsers.base import BaseOCRParser, OptionalDependencyError
from specsmith.parsers.ocr_parser import RapidOCRParser
from specsmith.providers.ollama_provider import OllamaProvider
from tests.fixtures.pdf_factory import build_edge_case_preflight_pdf, build_legal_contract_pdf


class _StubOCRParser(BaseOCRParser):
    parser_id = "rapidocr"

    def __init__(self, *, text: str = "Recovered OCR Line: Value=42", unavailable: bool = False) -> None:
        self.text = text
        self.unavailable = unavailable
        self.calls = 0

    def ocr_image(self, image_bytes: bytes, *, page_number: int) -> str:
        self.calls += 1
        if self.unavailable:
            raise OptionalDependencyError("Simulated missing [ocr] extra")
        assert image_bytes.startswith(b"\x89PNG")
        return self.text


def _make_tiny_png() -> bytes:
    img = Image.new("RGB", (200, 100), color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_rapidocr_parser_handles_v3_tuple_output_with_normalized_boxes() -> None:
    class _FakeV3Output:
        txts = ("Pin 1", "VDD3P3")
        scores = (0.98, 0.95)
        boxes = (
            [[20.0, 10.0], [80.0, 10.0], [80.0, 30.0], [20.0, 30.0]],
            [[100.0, 50.0], [180.0, 50.0], [180.0, 80.0], [100.0, 80.0]],
        )

    parser = RapidOCRParser()
    parser._engine = lambda _img: _FakeV3Output()

    text, boxes = parser.ocr_image_with_boxes(_make_tiny_png(), page_number=1)
    assert text == "Pin 1\nVDD3P3"
    assert len(boxes) == 2
    assert boxes[0].text == "Pin 1"
    assert abs(boxes[0].norm_bbox.x0 - 0.10) < 1e-4
    assert abs(boxes[0].norm_bbox.y0 - 0.10) < 1e-4
    assert abs(boxes[1].norm_bbox.x1 - 0.90) < 1e-4
    assert abs(boxes[1].confidence - 0.95) < 1e-4


def test_pipeline_stage2_auto_escalates_scanned_pages_to_ocr_with_cache(tmp_path: Path) -> None:
    pdf = build_edge_case_preflight_pdf(tmp_path / "stress.pdf")
    ocr = _StubOCRParser(text="# Scanned Specification\nSupply Voltage: 3.3V")

    with SpecSmithCache(tmp_path / ".cache") as cache:
        pipe = SpecSmithPipeline(settings=SpecSmithSettings(), cache=cache, ocr_parser=ocr)
        res1 = pipe.run_generic(pdf)
        assert res1.status == "PASSED"
        assert res1.generic_result is not None
        # Page 3 in stress.pdf is SCANNED_RASTER -> recovered via OCR
        p3 = next(p for p in res1.generic_result.pages if p.page_number == 3)
        assert "Supply Voltage: 3.3V" in p3.markdown
        assert p3.telemetry.require_visual_assist is False
        assert any(kv.key == "Supply Voltage" for kv in res1.generic_result.key_values)
        calls_after_first = ocr.calls
        assert calls_after_first >= 1

        # Second run hits Merkle CAS s2_ocr cache -> 0 additional OCR calls
        res2 = pipe.run_generic(pdf)
        assert res2.status == "PASSED"
        assert ocr.calls == calls_after_first


def test_pipeline_gracefully_skips_ocr_when_extra_missing(tmp_path: Path) -> None:
    pdf = build_edge_case_preflight_pdf(tmp_path / "stress.pdf")
    ocr = _StubOCRParser(unavailable=True)
    pipe = SpecSmithPipeline(settings=SpecSmithSettings(), ocr_parser=ocr)
    res = pipe.run_generic(pdf)
    assert res.status == "PASSED"
    assert ocr.calls == 1


def test_ollama_provider_enforces_max_tokens_in_payload() -> None:
    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        import json

        captured.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "model": "qwen2.5:3b",
                "choices": [{"message": {"content": '{"answer": "ok"}'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    class _Ans(BaseModel):
        answer: str

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    prov = OllamaProvider(
        settings=SpecSmithSettings(provider="ollama", air_gap=True),
        model_id="qwen2.5:3b",
        max_tokens=777,
        client=client,
    )
    parsed, _meta = prov.generate_structured(
        system_prompt="Return JSON.",
        user_data="Hello",
        task_instruction="Say ok",
        response_model=_Ans,
    )
    assert parsed.answer == "ok"
    assert captured["max_tokens"] == 777


@pytest.mark.skipif(
    importlib.util.find_spec("rapidocr") is None,
    reason="Optional [ocr] extra not installed",
)
def test_live_rapidocr_recovers_text_from_rasterized_contract_page(tmp_path: Path) -> None:
    """End-to-end proof on real RapidOCR when [ocr] is installed locally."""
    from specsmith.core.preflight import run_preflight
    from specsmith.parsers.visual_renderer import VisualRenderer

    pdf = build_legal_contract_pdf(tmp_path / "nda.pdf")
    pf = run_preflight(pdf)
    png_bytes, _ = VisualRenderer().render_page(pdf, pf.pages[0], dpi=180.0)
    ocr = RapidOCRParser()
    text, boxes = ocr.ocr_image_with_boxes(png_bytes, page_number=1)
    assert "NON-DISCLOSURE" in text.upper()
    assert "Confidential Information" in text
    assert len(boxes) >= 5
