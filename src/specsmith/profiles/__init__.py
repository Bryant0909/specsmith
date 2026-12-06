"""Domain profile contracts and built-in + entry_points plugin registry."""

from __future__ import annotations

from specsmith.profiles.base import (
    BaseDomainProfile,
    ProfileNotFoundError,
    ProfileRegistry,
    SheetSpec,
)


def build_default_registry() -> ProfileRegistry:
    """Create a ProfileRegistry populated with all built-in profiles and installed entry points."""
    from specsmith.profiles.datasheet_pinout.profile import DatasheetPinoutProfile
    from specsmith.profiles.finance_10k.profile import Finance10KProfile
    from specsmith.profiles.generic.profile import GenericDocumentProfile
    from specsmith.profiles.ic_registers.profile import ICRegistersProfile
    from specsmith.profiles.legal_contract.profile import LegalContractProfile

    registry = ProfileRegistry()
    registry.register(DatasheetPinoutProfile)
    registry.register(GenericDocumentProfile)
    registry.register(ICRegistersProfile)
    registry.register(Finance10KProfile)
    registry.register(LegalContractProfile)
    registry.discover_entry_points()
    return registry


__all__ = [
    "BaseDomainProfile",
    "ProfileNotFoundError",
    "ProfileRegistry",
    "SheetSpec",
    "build_default_registry",
]
