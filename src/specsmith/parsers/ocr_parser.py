"""Track C offline OCR parser using optional `[ocr]` extra (`rapidocr` + `onnxruntime`)."""

from __future__ import annotations

import importlib
import io
import os
from pathlib import Path
from typing import Any

from PIL import Image
from pydantic import BaseModel, Field

from specsmith.config import SpecSmithSettings
from specsmith.core.schemas import NormBBox
from specsmith.parsers.base import BaseOCRParser, OptionalDependencyError


class OCRTextBox(BaseModel):
    """Single OCR-detected text region with normalized [0..1] top-left bounding box."""

    text: str
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    norm_bbox: NormBBox


def _quad_to_norm_bbox(quad: Any, img_w: int, img_h: int) -> NormBBox | None:
    """Convert a 4-point OCR polygon `[[x0,y0], [x1,y1], [x2,y2], [x3,y3]]` to NormBBox."""
    if img_w <= 0 or img_h <= 0:
        return None
    try:
        xs = [float(pt[0]) for pt in quad]
        ys = [float(pt[1]) for pt in quad]
    except (TypeError, ValueError, IndexError):
        return None
    if not xs or not ys:
        return None
    x0 = max(0.0, min(1.0, min(xs) / img_w))
    y0 = max(0.0, min(1.0, min(ys) / img_h))
    x1 = max(x0, min(1.0, max(xs) / img_w))
    y1 = max(y0, min(1.0, max(ys) / img_h))
    return NormBBox(x0=x0, y0=y0, x1=x1, y1=y1)


def _boxes_to_reading_lines(boxes: list[OCRTextBox], *, y_tol: float = 0.008) -> list[str]:
    """Reconstruct horizontal reading lines from OCR boxes sharing the same visual baseline.

    Prevents hanging-indent numbers (e.g. '1.' at x=0.11 and 'Confidential Information.' at x=0.17)
    or side-by-side table cells from being torn onto separate lines.
    """
    if not boxes:
        return []
    ordered = sorted(
        boxes,
        key=lambda b: ((b.norm_bbox.y0 + b.norm_bbox.y1) / 2.0, b.norm_bbox.x0),
    )
    grouped: list[list[OCRTextBox]] = []
    line_ys: list[float] = []
    for box in ordered:
        y_mid = (box.norm_bbox.y0 + box.norm_bbox.y1) / 2.0
        if not grouped or abs(y_mid - line_ys[-1]) > y_tol:
            grouped.append([box])
            line_ys.append(y_mid)
        else:
            grouped[-1].append(box)
            line_ys[-1] = sum((b.norm_bbox.y0 + b.norm_bbox.y1) / 2.0 for b in grouped[-1]) / len(
                grouped[-1]
            )
    return [
        " ".join(b.text for b in sorted(grp, key=lambda item: item.norm_bbox.x0))
        for grp in grouped
    ]


class RapidOCRParser(BaseOCRParser):
    """Offline Apache-2.0 OCR wrapper for scanned/garbled/vector-outlined PDF pages."""

    parser_id = "rapidocr"
    parser_version = "lazy"

    def __init__(
        self,
        *,
        settings: SpecSmithSettings | None = None,
        model_dir: Path | None = None,
    ) -> None:
        self._settings = settings or SpecSmithSettings()
        self._model_dir = model_dir or (
            Path(os.environ["SPECSMITH_RAPIDOCR_MODEL_DIR"])
            if "SPECSMITH_RAPIDOCR_MODEL_DIR" in os.environ
            else None
        )
        self._engine: Any = None

    def _ensure_engine(self) -> Any:
        if self._engine is not None:
            return self._engine
        self._settings.apply_air_gap_env()
        if self._settings.air_gap and self._model_dir is not None and not self._model_dir.exists():
            raise OptionalDependencyError(
                f"Air-Gap mode requires pre-downloaded RapidOCR models at '{self._model_dir}'."
            )
        try:
            rapidocr_mod = importlib.import_module("rapidocr")
        except ImportError as exc:
            raise OptionalDependencyError(
                "RapidOCRParser requires the optional `[ocr]` extra. "
                "Install it with: pip install 'specsmith[ocr]'"
            ) from exc

        engine_cls = rapidocr_mod.RapidOCR
        self._engine = engine_cls()
        self.parser_version = str(getattr(rapidocr_mod, "__version__", "installed"))
        return self._engine

    def ocr_image_with_boxes(
        self,
        image_bytes: bytes,
        *,
        page_number: int,
    ) -> tuple[str, list[OCRTextBox]]:
        """Run offline RapidOCR and return `(line_ordered_text, normalized_text_boxes)`."""
        engine = self._ensure_engine()
        with Image.open(io.BytesIO(image_bytes)) as img:
            img_w, img_h = img.size
            result = engine(img)

        boxes_out: list[OCRTextBox] = []
        lines: list[str] = []

        # RapidOCR v2/v3 returns RapidOCROutput with `.txts` (tuple or list), `.boxes`, `.scores`
        txts = getattr(result, "txts", None)
        if isinstance(txts, (list, tuple)):
            raw_boxes = getattr(result, "boxes", None)
            raw_scores = getattr(result, "scores", None)
            for idx, txt in enumerate(txts):
                text_str = str(txt).strip()
                if not text_str:
                    continue
                lines.append(text_str)
                conf = 1.0
                if raw_scores is not None and idx < len(raw_scores):
                    conf = max(0.0, min(1.0, float(raw_scores[idx])))
                if raw_boxes is not None and idx < len(raw_boxes):
                    nb = _quad_to_norm_bbox(raw_boxes[idx], img_w, img_h)
                    if nb is not None:
                        boxes_out.append(OCRTextBox(text=text_str, confidence=conf, norm_bbox=nb))
            merged_lines = _boxes_to_reading_lines(boxes_out) if boxes_out else lines
            return ("\n".join(merged_lines), boxes_out)

        # Legacy RapidOCR v1 returns `(list_of_[quad, text, score], elapsed)`
        if isinstance(result, tuple) and result and isinstance(result[0], list):
            for row in result[0]:
                if len(row) >= 2 and row[1]:
                    text_str = str(row[1]).strip()
                    if not text_str:
                        continue
                    lines.append(text_str)
                    conf = max(0.0, min(1.0, float(row[2]))) if len(row) >= 3 else 1.0
                    nb = _quad_to_norm_bbox(row[0], img_w, img_h)
                    if nb is not None:
                        boxes_out.append(OCRTextBox(text=text_str, confidence=conf, norm_bbox=nb))
            merged_lines = _boxes_to_reading_lines(boxes_out) if boxes_out else lines
            return ("\n".join(merged_lines), boxes_out)

        return ("", [])

    def ocr_image(self, image_bytes: bytes, *, page_number: int) -> str:
        """Run offline RapidOCR on a rendered PNG page and return line-ordered text."""
        text, _ = self.ocr_image_with_boxes(image_bytes, page_number=page_number)
        return text
