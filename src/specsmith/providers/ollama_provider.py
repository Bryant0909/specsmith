"""Local-first free OpenAI-compatible provider (Ollama / vLLM / llama.cpp) using core httpx."""

from __future__ import annotations

import base64
from typing import Any

import httpx

from specsmith.config import SpecSmithSettings
from specsmith.providers.base import BaseLLMProvider, ProviderError


class OllamaProvider(BaseLLMProvider):
    """Zero-paid-API provider targeting local Ollama / vLLM OpenAI-compatible endpoints."""

    provider_id = "ollama"

    def __init__(
        self,
        *,
        settings: SpecSmithSettings | None = None,
        model_id: str | None = None,
        base_url: str | None = None,
        api_key: str = "ollama",
        timeout_seconds: float = 120.0,
        max_tokens: int = 2048,
        client: httpx.Client | None = None,
    ) -> None:
        super().__init__(settings=settings, model_id=model_id)
        self.base_url = (base_url or self.settings.ollama_base_url).rstrip("/")
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.max_tokens = max_tokens
        self._client = client

    def _build_user_content(self, text: str, images: list[bytes] | None) -> str | list[dict[str, Any]]:
        if not images:
            return text
        parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
        for img_bytes in images:
            b64 = base64.b64encode(img_bytes).decode("ascii")
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{b64}"},
                }
            )
        return parts

    def _post_chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}/chat/completions"
        self.settings.validate_endpoint_allowed(url)

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if self._client is not None:
            resp = self._client.post(url, json=payload, headers=headers)
        else:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                resp = client.post(url, json=payload, headers=headers)

        if resp.status_code >= 400:
            raise ProviderError(f"Local endpoint HTTP {resp.status_code}: {resp.text[:400]}")
        data = resp.json()
        if not isinstance(data, dict):
            raise ProviderError("Unexpected non-dict JSON response from local endpoint.")
        return data

    def _complete_raw(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, object],
        images: list[bytes] | None = None,
    ) -> tuple[str, str | None, int, int, float]:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": self._build_user_content(user_prompt, images)},
        ]
        payload: dict[str, Any] = {
            "model": self.model_id,
            "temperature": 0.0,
            "max_tokens": self.max_tokens,
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "specsmith_output",
                    "strict": True,
                    "schema": json_schema,
                },
            },
        }

        try:
            data = self._post_chat(payload)
        except ProviderError:
            # Graceful fallback for older Ollama/llama.cpp servers that only accept json_object
            payload["response_format"] = {"type": "json_object"}
            data = self._post_chat(payload)

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderError("Empty choices returned by local endpoint.")
        message = choices[0].get("message", {})
        raw_text = str(message.get("content", "") or "")

        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
        completion_tokens = int(usage.get("completion_tokens", 0) or 0)
        resolved = str(data.get("model") or self.model_id)
        if data.get("system_fingerprint"):
            resolved = f"{resolved}@{data['system_fingerprint']}"

        # Local inference cost is always $0.00
        return (raw_text, resolved, prompt_tokens, completion_tokens, 0.0)
