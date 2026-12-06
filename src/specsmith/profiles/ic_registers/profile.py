"""ICRegistersProfile registration, routing rules, extraction hook, and tabular Excel views."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from specsmith.core.router import BucketRule
from specsmith.core.schemas import PreflightReport, RoutingMode, RoutingReport, ValidationReport
from specsmith.profiles.base import BaseDomainProfile, SheetSpec
from specsmith.profiles.ic_registers.extractor import extract_register_map_deterministic
from specsmith.profiles.ic_registers.rules import validate_register_map
from specsmith.profiles.ic_registers.schemas import RegisterMapParams, RegisterMapResult

if TYPE_CHECKING:
    from specsmith.core.cache import SpecSmithCache
    from specsmith.parsers.base import TableParseResult
    from specsmith.providers.base import BaseLLMProvider, LLMGenerationMeta


class ICRegistersProfile(BaseDomainProfile):
    """Hardware Register Map & Bit-Field verification profile (`ic.registers`)."""

    profile_id = "ic.registers"
    version = "0.2.0"
    description = (
        "Memory-mapped IC hardware register map and bit-field extractor with "
        "bit-overlap, range, offset uniqueness, and reset-overflow verification."
    )
    routing_mode = RoutingMode.SELECTIVE_BUCKETS
    params_model = RegisterMapParams
    result_model = RegisterMapResult
    primary_sheet_name = "Register_Map"

    def bucket_rules(self) -> list[BucketRule]:
        return [
            BucketRule(
                bucket_name="register_maps",
                outline_patterns=[
                    r"register\s+map",
                    r"register\s+summary",
                    r"register\s+descriptions?",
                    r"memory\s+map",
                ],
                text_patterns=[
                    r"register\s+map",
                    r"register\s+summary",
                    r"address\s+offset",
                    r"bit\s*fields?",
                    r"reset\s+value",
                    r"0x[0-9a-f]{2,4}",
                ],
                min_keyword_hits=2,
            )
        ]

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
        width = params.default_width_bits if isinstance(params, RegisterMapParams) else 32
        result = extract_register_map_deterministic(
            parsed_tables,
            source_file=str(pdf_path),
            source_sha256=preflight.source_sha256,
            default_width_bits=width,
        )
        return result, []

    def item_provenance_pages(self, result: BaseModel) -> list[list[int]]:
        if isinstance(result, RegisterMapResult):
            return [r.source_pages for r in result.registers]
        return []

    def validate_extraction(
        self,
        result: BaseModel,
        params: BaseModel | None = None,
    ) -> ValidationReport:
        if not isinstance(result, RegisterMapResult):
            raise TypeError(f"Expected RegisterMapResult, got {type(result).__name__}")
        return validate_register_map(result)

    def to_tabular_views(
        self,
        result: BaseModel,
        validation: ValidationReport,
    ) -> list[SheetSpec]:
        if not isinstance(result, RegisterMapResult):
            raise TypeError(f"Expected RegisterMapResult, got {type(result).__name__}")

        reg_rows = [
            [
                r.name,
                r.offset,
                r.width_bits,
                r.reset_value or "",
                len(r.bit_fields),
                ",".join(str(p) for p in r.source_pages),
                r.description,
            ]
            for r in result.registers
        ]
        bf_rows = [
            [
                r.name,
                r.offset,
                f"[{bf.msb}:{bf.lsb}]" if bf.msb != bf.lsb else f"[{bf.msb}]",
                bf.name,
                bf.access.value,
                bf.reset_value if bf.reset_value is not None else "",
                bf.description,
            ]
            for r in result.registers
            for bf in r.bit_fields
        ]
        return [
            SheetSpec(
                name="Register_Map",
                headers=[
                    "Register",
                    "Offset",
                    "Width (bits)",
                    "Reset Value",
                    "Bit Fields",
                    "Source Pages",
                    "Description",
                ],
                rows=reg_rows,
            ),
            SheetSpec(
                name="Bit_Fields",
                headers=[
                    "Register",
                    "Offset",
                    "Bits",
                    "Field Name",
                    "Access",
                    "Reset",
                    "Description",
                ],
                rows=bf_rows,
            ),
        ]
