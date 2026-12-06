"""Stage 2 multi-track parsers (Table, Programmatic Vector Geometry, Visual Renderer, Optional Docling/OCR)."""

from __future__ import annotations

from specsmith.parsers.base import (
    BaseOCRParser,
    BaseTableParser,
    BaseVisualDiagramParser,
    DiagramParseResult,
    DiagramPinCandidate,
    OptionalDependencyError,
    TableParseResult,
)
from specsmith.parsers.docling_parser import DoclingParser
from specsmith.parsers.ocr_parser import OCRTextBox, RapidOCRParser
from specsmith.parsers.pdfplumber_parser import PdfPlumberParser
from specsmith.parsers.vector_geometry_parser import VectorGeometryParser
from specsmith.parsers.visual_renderer import QuadrantTiler, TileArtifact, VisualRenderer

__all__ = [
    "BaseOCRParser",
    "BaseTableParser",
    "BaseVisualDiagramParser",
    "DiagramParseResult",
    "DiagramPinCandidate",
    "DoclingParser",
    "OCRTextBox",
    "OptionalDependencyError",
    "PdfPlumberParser",
    "QuadrantTiler",
    "RapidOCRParser",
    "TableParseResult",
    "TileArtifact",
    "VectorGeometryParser",
    "VisualRenderer",
]
