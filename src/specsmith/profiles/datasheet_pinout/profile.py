"""DatasheetPinoutProfile registration and tabular view definitions."""

from __future__ import annotations

from pydantic import BaseModel

from specsmith.core.schemas import RoutingMode, ValidationReport
from specsmith.profiles.base import BaseDomainProfile, SheetSpec
from specsmith.profiles.datasheet_pinout.rules import validate_pinout
from specsmith.profiles.datasheet_pinout.schemas import (
    DatasheetPinoutParams,
    DatasheetPinoutResult,
)


class DatasheetPinoutProfile(BaseDomainProfile):
    """Flagship v0.1 domain profile for semiconductor IC datasheet pinouts."""

    profile_id = "datasheet.pinout"
    version = "0.2.0"
    description = "Semiconductor IC pinout, alternate function, and package diagram verifier."
    routing_mode = RoutingMode.SELECTIVE_BUCKETS
    params_model = DatasheetPinoutParams
    result_model = DatasheetPinoutResult
    primary_sheet_name = "Pinout_Table"

    def expected_item_count(self, result: BaseModel) -> int:
        if isinstance(result, DatasheetPinoutResult):
            return len(result.pins)
        return 0

    def validate_extraction(
        self,
        result: BaseModel,
        params: BaseModel | None = None,
    ) -> ValidationReport:
        if not isinstance(result, DatasheetPinoutResult):
            raise TypeError(
                f"Expected DatasheetPinoutResult, got {type(result).__name__}"
            )
        _, report = validate_pinout(result)
        return report

    def to_tabular_views(
        self,
        result: BaseModel,
        validation: ValidationReport,
    ) -> list[SheetSpec]:
        if not isinstance(result, DatasheetPinoutResult):
            raise TypeError(
                f"Expected DatasheetPinoutResult, got {type(result).__name__}"
            )

        pinout_rows = [
            [
                pin.pin_number,
                pin.pin_name,
                pin.diagram_pin_name or "",
                pin.verification_status.value,
                pin.pin_type.value,
                pin.io_structure or "",
                pin.default_function or "",
                ", ".join(pin.additional_functions),
                ",".join(str(p) for p in pin.source_pages),
                pin.diagram_source_page or "",
                pin.notes or "",
            ]
            for pin in result.pins
        ]

        af_rows = [
            [
                pin.pin_number,
                pin.pin_name,
                af.af_index or "",
                af.function_name,
                af.peripheral_group or "",
                af.notes or "",
            ]
            for pin in result.pins
            for af in pin.alternate_functions
        ]

        return [
            SheetSpec(
                name="Pinout_Table",
                headers=[
                    "Pin #",
                    "Pin Name (Table)",
                    "Pin Name (Diagram)",
                    "Status",
                    "Type",
                    "I/O Structure",
                    "Default Function",
                    "Additional Functions",
                    "Table Pages",
                    "Diagram Page",
                    "Notes",
                ],
                rows=pinout_rows,
                status_column_index=3,
            ),
            SheetSpec(
                name="Alternate_Functions",
                headers=[
                    "Pin #",
                    "Pin Name",
                    "AF Index",
                    "Function Name",
                    "Peripheral Group",
                    "Notes",
                ],
                rows=af_rows,
            ),
        ]
