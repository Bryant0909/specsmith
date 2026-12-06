"""Pydantic v2 schemas for the `ic.registers` hardware register map profile."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from specsmith.core.schemas import ValidationReport


class AccessMode(StrEnum):
    """Standard hardware register bit-field access semantics."""

    RW = "RW"
    RO = "RO"
    WO = "WO"
    W1C = "W1C"
    W1S = "W1S"
    RC = "RC"
    RESERVED = "RESERVED"
    UNKNOWN = "UNKNOWN"


class BitField(BaseModel):
    """Single bit or contiguous bit-slice inside a hardware register."""

    name: str = Field(..., min_length=1)
    msb: int = Field(..., ge=0)
    lsb: int = Field(..., ge=0)
    access: AccessMode = AccessMode.RW
    reset_value: int | None = Field(default=None, ge=0)
    description: str = ""


class HardwareRegister(BaseModel):
    """Memory-mapped hardware register record with strict page provenance."""

    name: str = Field(..., min_length=1)
    offset: str = Field(..., min_length=1)
    width_bits: int = Field(default=32, ge=8, le=128)
    reset_value: str | None = None
    description: str = ""
    bit_fields: list[BitField] = Field(default_factory=list)
    source_pages: list[int] = Field(default_factory=list)


class RegisterMapParams(BaseModel):
    """Optional `--param` schema for `ic.registers`."""

    default_width_bits: int = Field(default=32, ge=8, le=128)


class RegisterMapResult(BaseModel):
    """Structured hardware register map extraction output."""

    source_file: str
    source_sha256: str
    peripheral_name: str | None = None
    registers: list[HardwareRegister] = Field(default_factory=list)
    validation: ValidationReport | None = None
