"""Hardware Register Map (`ic.registers`) domain profile for SpecSmith."""

from __future__ import annotations

from specsmith.profiles.ic_registers.profile import ICRegistersProfile
from specsmith.profiles.ic_registers.schemas import (
    AccessMode,
    BitField,
    HardwareRegister,
    RegisterMapParams,
    RegisterMapResult,
)

__all__ = [
    "AccessMode",
    "BitField",
    "HardwareRegister",
    "ICRegistersProfile",
    "RegisterMapParams",
    "RegisterMapResult",
]
