"""Legal Contract & Agreement (`legal.contract`) domain profile for SpecSmith."""

from __future__ import annotations

from specsmith.profiles.legal_contract.profile import LegalContractProfile
from specsmith.profiles.legal_contract.schemas import (
    ClauseCrossReference,
    ContractClause,
    DefinedTerm,
    LegalContractParams,
    LegalContractResult,
)

__all__ = [
    "ClauseCrossReference",
    "ContractClause",
    "DefinedTerm",
    "LegalContractParams",
    "LegalContractProfile",
    "LegalContractResult",
]
