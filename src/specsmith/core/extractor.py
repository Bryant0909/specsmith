"""Stage 3: Domain-agnostic chunk window planner, Nonce-isolated LLM chunk runner, and overlap merger."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from pydantic import BaseModel, Field

from specsmith.core.cache import SpecSmithCache, sha256_bytes, stage3_chunk_key
from specsmith.providers.base import BaseLLMProvider, LLMGenerationMeta

ItemT = TypeVar("ItemT", bound=BaseModel)
ModelT = TypeVar("ModelT", bound=BaseModel)


class ChunkWindow(BaseModel):
    """Explicit separation of Context Window (read-only boundary) vs Emit Window (output target).

    Prevents duplicate extraction across overlapping chunk boundaries.
    """

    chunk_index: int = Field(..., ge=0)
    context_pages: list[int] = Field(default_factory=list)
    emit_pages: list[int] = Field(..., min_length=1)


def build_chunk_windows(
    pages: list[int],
    *,
    chunk_size: int = 4,
    context_overlap: int = 1,
) -> list[ChunkWindow]:
    """Partition sorted page numbers into disjoint emit windows with preceding context pages."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    ordered = sorted(set(pages))
    if not ordered:
        return []

    windows: list[ChunkWindow] = []
    idx = 0
    chunk_idx = 0
    while idx < len(ordered):
        emit = ordered[idx : idx + chunk_size]
        ctx_start = max(0, idx - context_overlap)
        ctx = ordered[ctx_start:idx]
        windows.append(ChunkWindow(chunk_index=chunk_idx, context_pages=ctx, emit_pages=emit))
        idx += chunk_size
        chunk_idx += 1
    return windows


def deduplicate_chunk_items(
    items: list[ItemT],
    *,
    key_fn: Callable[[ItemT], str],
    score_fn: Callable[[ItemT], int] | None = None,
) -> list[ItemT]:
    """Deterministic chunk merger: resolves residual boundary duplicates by preferring richer records."""
    best_by_key: dict[str, ItemT] = {}
    order: list[str] = []

    def _default_score(obj: ItemT) -> int:
        return len(obj.model_dump_json())

    scorer = score_fn or _default_score
    for item in items:
        key = key_fn(item)
        if key not in best_by_key:
            best_by_key[key] = item
            order.append(key)
        elif scorer(item) > scorer(best_by_key[key]):
            best_by_key[key] = item

    return [best_by_key[k] for k in order]


def run_llm_chunk_extraction(
    *,
    provider: BaseLLMProvider,
    window: ChunkWindow,
    page_markdowns: dict[int, str],
    system_prompt: str,
    task_instruction: str,
    response_model: type[ModelT],
    profile_id: str,
    profile_version: str,
    mapping_hash: str,
    page_images: dict[int, bytes] | None = None,
    s2_page_keys: list[str] | None = None,
    cache: SpecSmithCache | None = None,
) -> tuple[ModelT, LLMGenerationMeta | None]:
    """Execute one structured LLM chunk with explicit context-vs-emit framing and Merkle CAS cache."""
    sections: list[str] = []
    if window.context_pages:
        sections.append("=== CONTEXT-ONLY PAGES (DO NOT EMIT RECORDS FROM THESE PAGES) ===")
        for pg in window.context_pages:
            sections.append(f"--- Page {pg} (CONTEXT ONLY) ---\n{page_markdowns.get(pg, '')}")

    sections.append("=== TARGET EMIT PAGES (EXTRACT ALL RECORDS FROM THESE PAGES) ===")
    for pg in window.emit_pages:
        sections.append(f"--- Page {pg} (EMIT) ---\n{page_markdowns.get(pg, '')}")

    combined_data = "\n\n".join(sections)
    prompt_sha = sha256_bytes(f"{system_prompt}\n{task_instruction}".encode())
    schema_sha = sha256_bytes(str(response_model.model_json_schema()).encode())

    cache_key: str | None = None
    if cache is not None and s2_page_keys:
        cache_key = stage3_chunk_key(
            s2_page_keys=s2_page_keys,
            profile_id=profile_id,
            profile_version=profile_version,
            schema_sha256=schema_sha,
            prompt_sha256=prompt_sha,
            provider=provider.provider_id,
            model_id=provider.model_id,
            mapping_hash=mapping_hash,
        )
        cached = cache.get_model(cache_key, response_model)
        if cached is not None:
            return (cached, None)

    images_list: list[bytes] = []
    if page_images:
        for pg in window.emit_pages:
            if pg in page_images:
                images_list.append(page_images[pg])

    parsed, meta = provider.generate_structured(
        system_prompt=system_prompt,
        user_data=combined_data,
        task_instruction=task_instruction,
        response_model=response_model,
        images=images_list or None,
    )
    if cache is not None and cache_key is not None:
        cache.put_model(cache_key, parsed)
    return (parsed, meta)
