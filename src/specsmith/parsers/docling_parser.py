"""Optional Track A advanced parser using Docling TableFormer (Lazy-Imported `[docling]` extra)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from specsmith.config import SpecSmithSettings
from specsmith.core.schemas import PagePreflightInfo, PageTelemetry
from specsmith.parsers.base import BaseTableParser, OptionalDependencyError, TableParseResult


class DoclingParser(BaseTableParser):
    """Lazy-imported wrapper for Docling TableFormer layout & complex multi-page table parsing."""

    parser_id = "docling"
    parser_version = "lazy"

    def __init__(self, *, settings: SpecSmithSettings | None = None) -> None:
        self._settings = settings or SpecSmithSettings()
        self._converter: Any = None

    def _ensure_installed(self) -> Any:
        if self._converter is not None:
            return self._converter
        self._settings.apply_air_gap_env()
        try:
            docling_conv = importlib.import_module("docling.document_converter")
            docling_pkg = importlib.import_module("docling")
        except ImportError as exc:
            raise OptionalDependencyError(
                "DoclingParser requires the optional `[docling]` extra. "
                "Install it with: pip install 'specsmith[docling]'"
            ) from exc

        self.parser_version = str(getattr(docling_pkg, "__version__", "installed"))
        self._converter = docling_conv.DocumentConverter()
        return self._converter

    def parse_page(
        self,
        pdf_path: Path,
        page_info: PagePreflightInfo,
        *,
        prev_headers: list[str] | None = None,
        page_gap: int = 1,
        password: str | None = None,
    ) -> TableParseResult:
        converter = self._ensure_installed()
        conv_res = converter.convert(
            str(pdf_path),
            page_range=(page_info.page_number, page_info.page_number),
        )
        doc = conv_res.document
        markdown = str(doc.export_to_markdown())

        raw_rows: list[list[str]] = []
        for tbl in getattr(doc, "tables", []):
            grid = getattr(getattr(tbl, "data", None), "grid", None)
            if isinstance(grid, list):
                for row in grid:
                    raw_rows.append([str(getattr(cell, "text", "")).strip() for cell in row])

        detected_headers = list(raw_rows[0]) if raw_rows else []
        telemetry = PageTelemetry(
            page_number=page_info.page_number,
            table_confidence=0.92 if raw_rows else 0.5,
            geometry_confidence=1.0,
            rotated_text_ratio=0.0,
            empty_cell_ratio=0.0,
            column_variance=0.0,
            hidden_text_detected=page_info.has_suspicious_hidden_text,
            require_visual_assist=(not bool(raw_rows)),
        )
        return TableParseResult(
            page_number=page_info.page_number,
            parser_id=self.parser_id,
            markdown=markdown,
            detected_headers=detected_headers,
            inherited_headers=False,
            raw_rows=raw_rows,
            footnotes=[],
            telemetry=telemetry,
        )
