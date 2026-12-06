"""Pydantic v2 domain schemas for the `datasheet.pinout` profile."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from specsmith.core.schemas import ValidationReport


class PackageFamily(StrEnum):
    """Supported semiconductor IC & discrete package families."""

    LQFP = "LQFP"
    QFN = "QFN"
    DFN = "DFN"
    SON = "SON"
    LGA = "LGA"
    BGA = "BGA"
    WLCSP = "WLCSP"
    SOIC = "SOIC"
    TSSOP = "TSSOP"
    SOT = "SOT"
    DIP = "DIP"
    TO = "TO"
    OTHER = "OTHER"


class PinType(StrEnum):
    """Canonical electrical pin type classification."""

    IO = "I/O"
    INPUT = "Input"
    OUTPUT = "Output"
    POWER = "Power"
    GROUND = "Ground"
    RESET = "Reset"
    BOOT = "Boot"
    CLOCK = "Clock"
    ANALOG = "Analog"
    NC = "NC"
    EP = "ExposedPad"
    UNKNOWN = "Unknown"


class VerificationStatus(StrEnum):
    """Per-pin 3-tier cross-track verification status."""

    VERIFIED_EXACT = "VERIFIED_EXACT"
    VERIFIED_ALIAS = "VERIFIED_ALIAS"
    CONFLICT = "CONFLICT"
    TABLE_ONLY = "TABLE_ONLY"
    DIAGRAM_ONLY = "DIAGRAM_ONLY"
    UNVERIFIED = "UNVERIFIED"


class AlternateFunction(BaseModel):
    """Single multiplexed peripheral alternate function on a pin."""

    af_index: str | None = Field(default=None, description="AF index, e.g. AF0, AF7, MUX1")
    function_name: str = Field(..., min_length=1, description="Function name, e.g. USART1_TX")
    peripheral_group: str | None = Field(default=None, description="Peripheral group, e.g. UART")
    notes: str | None = None


class ComponentPin(BaseModel):
    """Single physical pin or BGA ball extracted from Track A (and optionally verified by Track B)."""

    pin_number: str = Field(..., min_length=1, description="Pin/ball ID, e.g. '1', '48', 'A1', 'EP'")
    pin_name: str = Field(..., min_length=1, description="Primary pin name, e.g. 'PA0', 'VDD_1'")
    pin_type: PinType = Field(default=PinType.UNKNOWN)
    io_structure: str | None = Field(default=None, description="I/O structure code, e.g. 'FT', 'TTa'")
    default_function: str | None = Field(default=None, description="Default function after reset")
    alternate_functions: list[AlternateFunction] = Field(default_factory=list)
    additional_functions: list[str] = Field(default_factory=list)
    notes: str | None = None
    source_pages: list[int] = Field(
        default_factory=list,
        description="1-indexed PDF source pages (supports multi-table PinDef + AF join provenance)",
    )
    diagram_pin_name: str | None = Field(
        default=None, description="Pin name read from Track B diagram"
    )
    diagram_source_page: int | None = Field(default=None, ge=1)
    verification_status: VerificationStatus = Field(default=VerificationStatus.UNVERIFIED)


class VisualPinEntry(BaseModel):
    """Independent pin entry extracted from Track B (vector geometry, CV+OCR, or local VLM)."""

    pin_number: str = Field(..., min_length=1)
    pin_name: str = Field(..., min_length=1)
    source_page: int = Field(..., ge=1)


class DatasheetPinoutParams(BaseModel):
    """Profile-specific parameters passed via CLI `--param package=...`."""

    package: str | None = Field(
        default=None,
        description="Target package variant, e.g. LQFP64, QFN48, TFBGA100, or ALL",
    )
    use_visual_check: bool = True


class DatasheetPinoutResult(BaseModel):
    """Complete structured pinout extraction output for one target IC package."""

    part_number: str | None = None
    manufacturer: str | None = None
    package_name: str = Field(..., min_length=1)
    package_family: PackageFamily = PackageFamily.OTHER
    source_file: str
    source_sha256: str
    pins: list[ComponentPin] = Field(default_factory=list)
    validation: ValidationReport | None = None
