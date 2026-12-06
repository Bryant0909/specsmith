"""Unit tests for SpecSmithSettings and fail-closed Air-Gap security guardrails."""

from __future__ import annotations

import pytest

from specsmith.config import AIR_GAP_ENV_OVERRIDES, AirGapViolationError, SpecSmithSettings


def test_default_local_first_settings() -> None:
    settings = SpecSmithSettings()
    assert settings.provider == "ollama"
    assert settings.allow_backtrack is True
    assert settings.max_cache_size_mb == 2048
    assert settings.ephemeral is False
    assert settings.air_gap is False
    assert settings.max_cost_usd == 0.0
    assert settings.audit_all_stages is False


def test_air_gap_blocks_cloud_providers() -> None:
    settings = SpecSmithSettings(air_gap=True)
    settings.validate_provider_allowed("none")
    settings.validate_provider_allowed("ollama")
    settings.validate_provider_allowed("openai_compat")

    with pytest.raises(AirGapViolationError):
        settings.validate_provider_allowed("gemini")
    with pytest.raises(AirGapViolationError):
        settings.validate_provider_allowed("openai")


def test_air_gap_blocks_non_allowlisted_hosts() -> None:
    settings = SpecSmithSettings(air_gap=True, allowed_hosts=["localhost", "127.0.0.1"])
    settings.validate_endpoint_allowed("http://localhost:11434/v1")
    settings.validate_endpoint_allowed("http://127.0.0.1:8000/v1")

    with pytest.raises(AirGapViolationError):
        settings.validate_endpoint_allowed("https://generativelanguage.googleapis.com/v1")
    with pytest.raises(AirGapViolationError):
        settings.validate_endpoint_allowed("https://huggingface.co/models")


def test_air_gap_injects_offline_env_vars() -> None:
    env: dict[str, str] = {}
    off_settings = SpecSmithSettings(air_gap=False)
    assert off_settings.apply_air_gap_env(env) == {}
    assert env == {}

    on_settings = SpecSmithSettings(air_gap=True)
    applied = on_settings.apply_air_gap_env(env)
    assert applied == AIR_GAP_ENV_OVERRIDES
    assert env["HF_HUB_OFFLINE"] == "1"
    assert env["TRANSFORMERS_OFFLINE"] == "1"
    assert env["HF_HUB_DISABLE_TELEMETRY"] == "1"
    assert env["DO_NOT_TRACK"] == "1"
