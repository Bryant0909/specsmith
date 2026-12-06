"""LegalContractProfile registration, full-document routing, extraction hook, and Excel views."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from specsmith.core.schemas import PreflightReport, RoutingMode, RoutingReport, ValidationReport
from specsmith.profiles.base import BaseDomainProfile, SheetSpec
from specsmith.profiles.legal_contract.extractor import extract_legal_contract_deterministic
from specsmith.profiles.legal_contract.rules import validate_legal_contract
from specsmith.profiles.legal_contract.schemas import LegalContractParams, LegalContractResult

if TYPE_CHECKING:
    from specsmith.core.cache import SpecSmithCache
    from specsmith.parsers.base import TableParseResult
    from specsmith.providers.base import BaseLLMProvider, LLMGenerationMeta


class LegalContractProfile(BaseDomainProfile):
    """Legal contract & agreement verification profile (`legal.contract`)."""

    profile_id = "legal.contract"
    version = "0.2.0"
    description = (
        "Legal contract hierarchical clause parser with defined-term extraction "
        "and deterministic cross-reference integrity verification."
    )
    routing_mode = RoutingMode.FULL_DOCUMENT
    params_model = LegalContractParams
    result_model = LegalContractResult
    primary_sheet_name = "Contract_Clauses"

    def extract_from_tables(
        self,
        *,
        pdf_path: Path,
        preflight: PreflightReport,
        routing: RoutingReport,
        parsed_tables: list[TableParseResult],
        params: BaseModel | None = None,
        provider: BaseLLMProvider | None = None,
        cache: SpecSmithCache | None = None,
    ) -> tuple[BaseModel, list[LLMGenerationMeta]]:
        result = extract_legal_contract_deterministic(
            parsed_tables,
            source_file=str(pdf_path),
            source_sha256=preflight.source_sha256,
        )
        return result, []

    def item_provenance_pages(self, result: BaseModel) -> list[list[int]]:
        if isinstance(result, LegalContractResult):
            return [c.source_pages for c in result.clauses]
        return []

    def validate_extraction(
        self,
        result: BaseModel,
        params: BaseModel | None = None,
    ) -> ValidationReport:
        if not isinstance(result, LegalContractResult):
            raise TypeError(f"Expected LegalContractResult, got {type(result).__name__}")
        req_terms = (
            params.require_defined_terms if isinstance(params, LegalContractParams) else False
        )
        return validate_legal_contract(result, require_defined_terms=req_terms)

    def to_tabular_views(
        self,
        result: BaseModel,
        validation: ValidationReport,
    ) -> list[SheetSpec]:
        if not isinstance(result, LegalContractResult):
            raise TypeError(f"Expected LegalContractResult, got {type(result).__name__}")

        valid_ids = {c.clause_id for c in result.clauses}
        clause_rows = [
            [
                c.clause_id,
                c.parent_id or "",
                c.level,
                c.title,
                ",".join(str(p) for p in c.source_pages),
                c.text[:500],
            ]
            for c in result.clauses
        ]
        term_rows = [
            [
                t.term,
                t.definition_clause_id or "",
                ",".join(str(p) for p in t.source_pages),
                t.definition_excerpt,
            ]
            for t in result.defined_terms
        ]
        ref_rows = [
            [
                r.source_clause_id,
                r.target_clause_id,
                r.raw_citation,
                "PASS" if r.target_clause_id in valid_ids else "FAIL",
                ",".join(str(p) for p in r.source_pages),
            ]
            for r in result.cross_references
        ]
        return [
            SheetSpec(
                name="Contract_Clauses",
                headers=["Clause ID", "Parent ID", "Level", "Title", "Source Pages", "Text"],
                rows=clause_rows,
            ),
            SheetSpec(
                name="Defined_Terms",
                headers=["Term", "Defined In Clause", "Source Pages", "Excerpt"],
                rows=term_rows,
            ),
            SheetSpec(
                name="Cross_References",
                headers=["Source Clause", "Target Clause", "Citation", "Status", "Source Pages"],
                rows=ref_rows,
                status_column_index=3,
            ),
        ]
