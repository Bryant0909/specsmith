"""Configuration, policy limits, and fail-closed Air-Gap security guardrails."""

from __future__ import annotations

import os
from collections.abc import MutableMapping
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

GatePolicyMode = Literal["strict", "balanced", "audit_only"]
ProviderKind = Literal["none", "ollama", "openai_compat", "gemini", "openai"]

CLOUD_PROVIDERS: frozenset[str] = frozenset({"gemini", "openai"})

AIR_GAP_ENV_OVERRIDES: dict[str, str] = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "DO_NOT_TRACK": "1",
}


class AirGapViolationError(RuntimeError):
    """Raised when an operation violates fail-closed --air-gap constraints."""


class SpecSmithSettings(BaseSettings):
    """Centralized runtime settings for SpecSmith (loaded from SPECSMITH_* env vars)."""

    model_config = SettingsConfigDict(
        env_prefix="SPECSMITH_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Cache & disk quota (LRU image-first eviction)
    cache_dir: Path = Field(default=Path(".specsmith_cache"))
    max_cache_size_mb: int = Field(default=2048, ge=16)
    ephemeral: bool = Field(default=False)

    # Gate policy & verification intensity
    policy_mode: GatePolicyMode = Field(default="strict")
    audit_all_stages: bool = Field(default=False)

    # Bounded auto-backtracking & termination guarantees
    allow_backtrack: bool = Field(default=True)
    max_stage_retries: int = Field(default=2, ge=0, le=10)
    max_backtracks_per_edge: int = Field(default=1, ge=0, le=5)
    max_total_transitions: int = Field(default=12, ge=6, le=50)
    max_cost_usd: float = Field(default=0.0, ge=0.0)

    # Stage 0 / Stage 2 PDF physical & DoS guardrails
    max_file_size_mb: int = Field(default=200, ge=1)
    max_pages: int = Field(default=3000, ge=1)
    max_render_megapixels: float = Field(default=36.0, gt=1.0)
    default_render_dpi: int = Field(default=300, ge=72, le=1200)
    page_parse_timeout_seconds: float = Field(default=30.0, gt=0.0)
    allow_permission_locked: bool = Field(default=True)

    # Local-first, zero-paid-API provider defaults
    provider: ProviderKind = Field(default="ollama")
    ollama_base_url: str = Field(default="http://localhost:11434/v1")
    default_model: str = Field(default="qwen2.5vl:7b")
    allow_vision_fallback_without_ocr: bool = Field(default=False)

    # Fail-closed Air-Gap & NDA protection
    air_gap: bool = Field(default=False)
    allowed_hosts: list[str] = Field(default_factory=lambda: ["localhost", "127.0.0.1", "::1"])

    @field_validator("allowed_hosts")
    @classmethod
    def _normalize_hosts(cls, hosts: list[str]) -> list[str]:
        return [h.strip().lower() for h in hosts if h.strip()]

    def validate_provider_allowed(self, provider: str | None = None) -> None:
        """Fail closed if air-gap mode is enabled and a cloud provider is requested."""
        target = (provider or self.provider).strip().lower()
        if self.air_gap and target in CLOUD_PROVIDERS:
            raise AirGapViolationError(
                f"Provider '{target}' is blocked in --air-gap mode. "
                "Use 'none', 'ollama', or a local 'openai_compat' endpoint."
            )

    def validate_endpoint_allowed(self, url: str) -> None:
        """Fail closed if air-gap mode is enabled and the endpoint host is not allowlisted."""
        if not self.air_gap:
            return
        parsed = urlparse(url)
        host = (parsed.hostname or "").strip().lower()
        if not host or host not in self.allowed_hosts:
            raise AirGapViolationError(
                f"Endpoint host '{host or url}' is not in allowed_hosts={self.allowed_hosts} "
                "under --air-gap mode."
            )

    def apply_air_gap_env(
        self, env: MutableMapping[str, str] | None = None
    ) -> dict[str, str]:
        """Inject offline & no-telemetry environment variables when air-gap mode is active."""
        if not self.air_gap:
            return {}
        target = os.environ if env is None else env
        for key, value in AIR_GAP_ENV_OVERRIDES.items():
            target[key] = value
        return dict(AIR_GAP_ENV_OVERRIDES)
