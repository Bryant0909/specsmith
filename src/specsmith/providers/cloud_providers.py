"""Optional `[cloud]` provider helpers (strictly disabled by default and blocked in --air-gap)."""

from __future__ import annotations

import importlib

from specsmith.config import SpecSmithSettings
from specsmith.parsers.base import OptionalDependencyError


def ensure_cloud_provider_installed(provider_id: str, settings: SpecSmithSettings) -> object:
    """Fail closed in --air-gap mode, or lazy-import optional `[cloud]` SDK."""
    settings.validate_provider_allowed(provider_id)
    module_name = "google.genai" if provider_id == "gemini" else "openai"
    try:
        return importlib.import_module(module_name)
    except ImportError as exc:
        raise OptionalDependencyError(
            f"Cloud provider '{provider_id}' requires the optional `[cloud]` extra. "
            "SpecSmith defaults to free local execution (deterministic + Ollama). "
            "Install cloud extras only if needed: pip install 'specsmith[cloud]'"
        ) from exc
