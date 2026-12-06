"""Abstract contracts and result schemas for Stage 2 multi-track parsers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from pydantic import BaseModel, Field

from specsmith.core.schemas import NormBBox, PagePreflightInfo, PageTelemetry
from specsmith.profiles.datasheet_pinout.schemas import PackageFamily


class OptionalDependencyError(ImportError):
    """Raised when an optional extra (e.g. [docling] or [ocr]) is requested but not installed."""


class TableParseResult(BaseModel):
    """Structured output of Track A table/text parsing for a single page."""

    page_number: int = Field(..., ge=1)
    parser_id: str
    markdown: str = ""
    detected_headers: list[str] = Field(default_factory=list)
    inherited_headers: bool = False
    raw_rows: list[list[str]] = Field(default_factory=list)
    tables: list[list[list[str]]] = Field(
        default_factory=list,
        description="Per-table isolated row grids (preserves multiple distinct tables on one page).",
    )
    footnotes: list[str] = Field(default_factory=list)
    telemetry: PageTelemetry


class DiagramPinCandidate(BaseModel):
    """Single pin/ball extracted programmatically from a package diagram page."""

    pin_number: str = Field(..., min_length=1)
    pin_name: str = Field(..., min_length=1)
    source_page: int = Field(..., ge=1)
    bbox: NormBBox | None = None


class DiagramParseResult(BaseModel):
    """Structured output of Track B visual/vector diagram parsing for a single page."""

    page_number: int = Field(..., ge=1)
    parser_id: str
    package_family: PackageFamily
    entries: list[DiagramPinCandidate] = Field(default_factory=list)
    geometry_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    method: str = "vector_geometry"
    notes: list[str] = Field(default_factory=list)


class BaseTableParser(ABC):
    """Abstract interface for Track A structured table/text parsers."""

    parser_id: str
    parser_version: str

    @abstractmethod
    def parse_page(
        self,
        pdf_path: Path,
        page_info: PagePreflightInfo,
        *,
        prev_headers: list[str] | None = None,
        page_gap: int = 1,
        password: str | None = None,
    ) -> TableParseResult:
        """Parse a single page into Markdown, raw rows, footnotes, and quality telemetry."""


class BaseVisualDiagramParser(ABC):
    """Abstract interface for Track B programmatic or VLM diagram parsers."""

    parser_id: str
    parser_version: str

    @abstractmethod
    def parse_diagram_page(
        self,
        pdf_path: Path,
        page_info: PagePreflightInfo,
        *,
        package_family: PackageFamily,
        password: str | None = None,
    ) -> DiagramParseResult:
        """Extract pin coordinates/labels from a package diagram page."""


class BaseOCRParser(ABC):
    """Abstract interface for Track C offline OCR parsers (implemented in M5 `[ocr]`)."""

    parser_id: str
    parser_version: str

    @abstractmethod
    def ocr_image(self, image_bytes: bytes, *, page_number: int) -> str:
        """Run offline OCR on a rendered PNG page."""
