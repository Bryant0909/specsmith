"""Track C offline OCR parser using optional `[ocr]` extra (`rapidocr` + `onnxruntime`)."""

from __future__ import annotations

import importlib
import io
import os
from pathlib import Path
from typing import Any

from PIL import Image

from specsmith.config import SpecSmithSettings
from specsmith.parsers.base import BaseOCRParser, OptionalDependencyError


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

    def ocr_image(self, image_bytes: bytes, *, page_number: int) -> str:
        """Run offline RapidOCR on a rendered PNG page and return line-ordered text."""
        engine = self._ensure_engine()
        with Image.open(io.BytesIO(image_bytes)) as img:
            result = engine(img)

        # RapidOCR v2 returns an object with `.txts`; v1 returns `(list_of_tuples, elapsed)`
        txts = getattr(result, "txts", None)
        if isinstance(txts, list):
            return "\n".join(str(t) for t in txts if t)
        if isinstance(result, tuple) and result and isinstance(result[0], list):
            return "\n".join(str(row[1]) for row in result[0] if len(row) >= 2 and row[1])
        return ""
