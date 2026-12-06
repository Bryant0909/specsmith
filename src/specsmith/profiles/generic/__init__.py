"""Generic v0.1 deterministic PDF profile (handles any arbitrary PDF at $0 LLM cost)."""

from __future__ import annotations

from specsmith.profiles.generic.profile import GenericDocumentProfile
from specsmith.profiles.generic.schemas import GenericDocumentResult, GenericPageExtract

__all__ = ["GenericDocumentProfile", "GenericDocumentResult", "GenericPageExtract"]
