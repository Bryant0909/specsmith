"""Pydantic v2 schemas for the universal deterministic `generic` v0.1 profile."""

from __future__ import annotations

from pydantic import BaseModel, Field

from specsmith.core.schemas import PageTelemetry, PageTypology, ValidationReport


class GenericPageExtract(BaseModel):
    """Structured deterministic extraction output for a single page of any PDF."""

    page_number: int = Field(..., ge=1)
    typology: PageTypology
    markdown: str = ""
    detected_headers: list[str] = Field(default_factory=list)
    table_row_count: int = Field(default=0, ge=0)
    footnotes: list[str] = Field(default_factory=list)
    telemetry: PageTelemetry


class GenericDocumentResult(BaseModel):
    """Universal deterministic extraction output for arbitrary PDFs (0 LLM in v0.1)."""

    source_file: str
    source_sha256: str
    page_count: int = Field(..., ge=0)
    pages: list[GenericPageExtract] = Field(default_factory=list)
    validation: ValidationReport | None = None
