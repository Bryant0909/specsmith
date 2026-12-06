"""Deterministic Heading/KV extractor + optional free local Ollama semantic extractor for `generic`."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from specsmith.core.cache import SpecSmithCache, sha256_bytes
from specsmith.core.extractor import (
    build_chunk_windows,
    deduplicate_chunk_items,
    run_llm_chunk_extraction,
)
from specsmith.profiles.generic.schemas import (
    GenericEntity,
    GenericHeading,
    GenericKeyValuePair,
    GenericPageExtract,
    GenericSemanticSummary,
)
from specsmith.providers.base import BaseLLMProvider, LLMGenerationMeta

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_NUM_HEADING_RE = re.compile(r"^(\d+(?:\.\d+){0,3})\.?\s+([A-Z][A-Za-z0-9 /\-(),&]{2,90})$")
_KV_LINE_RE = re.compile(r"^([A-Za-z][A-Za-z0-9 _/\-().#]{1,48})\s*:\s+(.{1,160})$")
_URL_PREFIX_RE = re.compile(r"^(?:https?|ftp|mailto)$", re.IGNORECASE)


class _ChunkSemanticExtract(BaseModel):
    """Structured per-chunk response schema requested from local Ollama."""

    title: str | None = None
    summary: str = ""
    key_points: list[str] = Field(default_factory=list)
    entities: list[GenericEntity] = Field(default_factory=list)
    key_values: list[GenericKeyValuePair] = Field(default_factory=list)


_GENERIC_SYSTEM_PROMPT = (
    "You are SpecSmith's grounded local document analyst. "
    "Extract ONLY facts directly supported by the provided TARGET EMIT PAGES. "
    "Never invent numbers, names, dates, or claims. "
    "Every entity and key_value MUST include the exact integer page number(s) in source_pages."
)


def extract_generic_deterministic(
    pages: list[GenericPageExtract],
) -> tuple[list[GenericHeading], list[GenericKeyValuePair]]:
    """Pure-Python 0-LLM extraction of section headings and `Key: Value` pairs with provenance."""
    headings: list[GenericHeading] = []
    seen_headings: set[tuple[int, str]] = set()
    kv_by_key: dict[str, GenericKeyValuePair] = {}
    kv_order: list[str] = []

    for page in pages:
        for raw_line in page.markdown.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("|") or line.startswith("```"):
                continue

            md_m = _MD_HEADING_RE.match(line)
            if md_m:
                level = len(md_m.group(1))
                text = md_m.group(2).strip()
                hk = (page.page_number, text.lower())
                if text and hk not in seen_headings:
                    seen_headings.add(hk)
                    headings.append(
                        GenericHeading(level=level, text=text, page_number=page.page_number)
                    )
                continue

            num_m = _NUM_HEADING_RE.match(line)
            if num_m and ":" not in line:
                num_prefix, title_part = num_m.group(1), num_m.group(2).strip()
                level = min(6, num_prefix.count(".") + 1)
                full_text = f"{num_prefix} {title_part}"
                hk = (page.page_number, full_text.lower())
                if hk not in seen_headings:
                    seen_headings.add(hk)
                    headings.append(
                        GenericHeading(level=level, text=full_text, page_number=page.page_number)
                    )
                continue

            kv_m = _KV_LINE_RE.match(line)
            if kv_m:
                key = kv_m.group(1).strip()
                val = kv_m.group(2).strip()
                if _URL_PREFIX_RE.match(key) or val.startswith("//"):
                    continue
                if key.lower() in ("note", "warning", "caution", "table", "figure"):
                    continue
                norm_key = key.lower()
                if norm_key not in kv_by_key:
                    kv_by_key[norm_key] = GenericKeyValuePair(
                        key=key,
                        value=val,
                        source_pages=[page.page_number],
                    )
                    kv_order.append(norm_key)
                else:
                    existing = kv_by_key[norm_key]
                    if page.page_number not in existing.source_pages:
                        existing.source_pages.append(page.page_number)

    return headings, [kv_by_key[k] for k in kv_order]


def extract_generic_semantic_llm(
    pages: list[GenericPageExtract],
    provider: BaseLLMProvider,
    *,
    profile_version: str = "0.2.0",
    chunk_size: int = 2,
    cache: SpecSmithCache | None = None,
    s2_page_keys: dict[int, str] | None = None,
) -> tuple[GenericSemanticSummary, list[GenericKeyValuePair], list[LLMGenerationMeta]]:
    """Run Nonce-isolated chunked semantic extraction via local Ollama (or compatible provider)."""
    if not pages:
        return GenericSemanticSummary(), [], []

    page_markdowns = {p.page_number: p.markdown for p in pages}
    page_nums = [p.page_number for p in pages]
    windows = build_chunk_windows(page_nums, chunk_size=chunk_size, context_overlap=1)

    titles: list[str] = []
    summaries: list[str] = []
    key_points: list[str] = []
    all_entities: list[GenericEntity] = []
    all_kvs: list[GenericKeyValuePair] = []
    metas: list[LLMGenerationMeta] = []

    for window in windows:
        chunk_s2_keys = (
            [s2_page_keys[pg] for pg in window.emit_pages if pg in s2_page_keys]
            if s2_page_keys
            else None
        )
        task_instruction = (
            f"Analyze TARGET EMIT PAGES {window.emit_pages}. "
            "Produce a concise grounded summary (2-3 sentences), at most 6 key_points, "
            "at most 10 key named entities, and at most 10 key_values "
            "with exact integer source_pages from the TARGET EMIT PAGES."
        )
        mapping_hash = sha256_bytes(f"generic_semantic:{window.emit_pages}".encode())
        chunk_res, meta = run_llm_chunk_extraction(
            provider=provider,
            window=window,
            page_markdowns=page_markdowns,
            system_prompt=_GENERIC_SYSTEM_PROMPT,
            task_instruction=task_instruction,
            response_model=_ChunkSemanticExtract,
            profile_id="generic",
            profile_version=profile_version,
            mapping_hash=mapping_hash,
            s2_page_keys=chunk_s2_keys,
            cache=cache,
        )
        if meta is not None:
            metas.append(meta)

        if chunk_res.title and chunk_res.title.strip():
            titles.append(chunk_res.title.strip())
        if chunk_res.summary and chunk_res.summary.strip():
            summaries.append(chunk_res.summary.strip())
        for kp in chunk_res.key_points:
            cleaned = kp.strip()
            if cleaned and cleaned not in key_points:
                key_points.append(cleaned)

        valid_emit = set(window.emit_pages)
        for ent in chunk_res.entities:
            grounded_pages = [pg for pg in ent.source_pages if pg in valid_emit] or list(
                window.emit_pages
            )
            all_entities.append(ent.model_copy(update={"source_pages": sorted(set(grounded_pages))}))

        for kv in chunk_res.key_values:
            grounded_pages = [pg for pg in kv.source_pages if pg in valid_emit] or list(
                window.emit_pages
            )
            all_kvs.append(kv.model_copy(update={"source_pages": sorted(set(grounded_pages))}))

    merged_entities = deduplicate_chunk_items(
        all_entities,
        key_fn=lambda e: f"{e.category.lower()}::{e.name.lower()}",
    )
    merged_kvs = deduplicate_chunk_items(
        all_kvs,
        key_fn=lambda kv: kv.key.lower(),
    )

    semantic = GenericSemanticSummary(
        title=titles[0] if titles else None,
        summary=" ".join(summaries).strip(),
        key_points=key_points,
        entities=merged_entities,
        source_pages=sorted(set(page_nums)),
    )
    return semantic, merged_kvs, metas
