"""Flagship v0.1 domain profile: Electronic component datasheet pinout & alternate functions."""

from __future__ import annotations

from specsmith.profiles.datasheet_pinout.profile import DatasheetPinoutProfile
from specsmith.profiles.datasheet_pinout.rules import validate_pinout
from specsmith.profiles.datasheet_pinout.schemas import (
    AlternateFunction,
    ComponentPin,
    DatasheetPinoutParams,
    DatasheetPinoutResult,
    PackageFamily,
    PinType,
    VerificationStatus,
    VisualPinEntry,
)

__all__ = [
    "AlternateFunction",
    "ComponentPin",
    "DatasheetPinoutParams",
    "DatasheetPinoutProfile",
    "DatasheetPinoutResult",
    "PackageFamily",
    "PinType",
    "VerificationStatus",
    "VisualPinEntry",
    "validate_pinout",
]
