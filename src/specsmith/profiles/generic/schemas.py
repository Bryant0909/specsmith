"""Pydantic v2 schemas for the universal `generic` v0.2 profile (deterministic + optional Ollama)."""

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


class GenericHeading(BaseModel):
    """Document section heading detected deterministically from page text/Markdown."""

    level: int = Field(default=1, ge=1, le=6)
    text: str = Field(..., min_length=1)
    page_number: int = Field(..., ge=1)


class GenericKeyValuePair(BaseModel):
    """Deterministic `Key: Value` specification pair extracted with page provenance."""

    key: str = Field(..., min_length=1)
    value: str = Field(..., min_length=1)
    source_pages: list[int] = Field(default_factory=list)


class GenericEntity(BaseModel):
    """Named entity or key domain concept extracted via optional local Ollama pass."""

    name: str = Field(..., min_length=1)
    category: str = Field(default="concept", min_length=1)
    context: str | None = None
    source_pages: list[int] = Field(default_factory=list)


class GenericSemanticSummary(BaseModel):
    """Structured semantic synthesis produced by optional free local Ollama (`--provider ollama`)."""

    title: str | None = None
    summary: str = ""
    key_points: list[str] = Field(default_factory=list)
    entities: list[GenericEntity] = Field(default_factory=list)
    source_pages: list[int] = Field(default_factory=list)


class GenericDocumentResult(BaseModel):
    """Universal extraction output for arbitrary PDFs (0-LLM default; optional Ollama semantic)."""

    source_file: str
    source_sha256: str
    page_count: int = Field(..., ge=0)
    pages: list[GenericPageExtract] = Field(default_factory=list)
    headings: list[GenericHeading] = Field(default_factory=list)
    key_values: list[GenericKeyValuePair] = Field(default_factory=list)
    semantic_summary: GenericSemanticSummary | None = None
    validation: ValidationReport | None = None
