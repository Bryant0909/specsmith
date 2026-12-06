"""Pydantic v2 schemas for the `legal.contract` hierarchical clause & cross-reference profile."""

from __future__ import annotations

from pydantic import BaseModel, Field

from specsmith.core.schemas import ValidationReport


class ContractClause(BaseModel):
    """Single numbered clause node in a legal agreement hierarchy."""

    clause_id: str = Field(..., min_length=1)
    title: str = ""
    parent_id: str | None = None
    level: int = Field(default=1, ge=1, le=8)
    text: str = ""
    source_pages: list[int] = Field(default_factory=list)


class DefinedTerm(BaseModel):
    """Capitalized legal term explicitly defined within the contract."""

    term: str = Field(..., min_length=1)
    definition_clause_id: str | None = None
    definition_excerpt: str = ""
    source_pages: list[int] = Field(default_factory=list)


class ClauseCrossReference(BaseModel):
    """Internal reference from one clause to another (e.g., 'Section 2.1')."""

    source_clause_id: str = Field(..., min_length=1)
    target_clause_id: str = Field(..., min_length=1)
    raw_citation: str = Field(..., min_length=1)
    source_pages: list[int] = Field(default_factory=list)


class LegalContractParams(BaseModel):
    """Optional `--param` schema for `legal.contract`."""

    require_defined_terms: bool = False


class LegalContractResult(BaseModel):
    """Structured legal contract extraction output with deterministic audit status."""

    source_file: str
    source_sha256: str
    title: str | None = None
    clauses: list[ContractClause] = Field(default_factory=list)
    defined_terms: list[DefinedTerm] = Field(default_factory=list)
    cross_references: list[ClauseCrossReference] = Field(default_factory=list)
    validation: ValidationReport | None = None
