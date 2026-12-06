"""Stage 1: Domain-agnostic multi-label router with Outline -> Printed TOC -> Scoring fallback."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from pypdf import PdfReader

from specsmith.core.cache import SpecSmithCache, stage1_key
from specsmith.core.schemas import (
    PageTypology,
    PreflightReport,
    RoutingMode,
    RoutingReport,
)

logging.getLogger("pypdf").setLevel(logging.ERROR)

_TOC_HEADER_RE = re.compile(r"\b(?:table\s+of\s+contents|contents)\b", re.IGNORECASE)
_TOC_LINE_RE = re.compile(
    r"^\s*(?:[\d.]+\s+)?([A-Za-z][A-Za-z0-9 /\-()&,+]{2,80}?)\s*(?:\.{2,}\s*|\s{2,})(\d{1,4})\s*$"
)
# Forward package notation (NO bare space to avoid thermal resistance like 'SOIC 107 C/W' or TOC page numbers!)
_PACKAGE_FORWARD_RE = re.compile(
    r"\b((?:UFQFPN|VQFN|WQFN|HVQFN|UQFN|X2QFN|LFCSP|LQFP|TQFP|PQFP|MQFP|QFP|QFN|MLF|"
    r"WDFN|UDFN|TDFN|DFN|WSON|VSON|X2SON|USON|SON|LGA|"
    r"UFBGA|TFBGA|LFBGA|VFBGA|NFBGA|DSBGA|FBGA|BGA|WLCSP|WCSP|"
    r"HTSSOP|TSSOP|SOIC|VSSOP|QSOP|SSOP|MSOP|HSOP|SOP|SO|CERDIP|PDIP|CDIP|DIP)"
    r"-?\d{1,4})\b(?!\s*(?:°?C|C/W|K/W|mW|W\b|mm|MHz|kHz|Hz|mV|V\b|mA|uA|Ω|%))",
    re.IGNORECASE,
)
# Lead-first package notation (ADI / Maxim / TI / NXP: '8-lead SOIC', '48-lead, 7 mm x 7 mm LFCSP', '16-Pin QFN')
_PACKAGE_LEAD_FIRST_RE = re.compile(
    r"\b(\d{1,4})[- ]?(?:lead|pin|ball|terminal)s?(?:,?\s*\d+(?:\.\d+)?\s*(?:mm)?\s*[x\u00d7]\s*\d+(?:\.\d+)?\s*(?:mm)?)?,?\s+"
    r"(UFQFPN|VQFN|WQFN|HVQFN|UQFN|X2QFN|LFCSP|LQFP|TQFP|PQFP|QFP|QFN|MLF|"
    r"WDFN|TDFN|DFN|WSON|VSON|SON|LGA|UFBGA|TFBGA|LFBGA|DSBGA|FBGA|BGA|WLCSP|"
    r"HTSSOP|TSSOP|SOIC|VSSOP|QSOP|SSOP|MSOP|SOP|SO|CERDIP|PDIP|DIP|TSOT|SOT)\b",
    re.IGNORECASE,
)
# Standard small-outline / power discrete package codes ('SOT-23', 'SOT23-5', 'SOT-223', 'SC-70', 'TO-220', 'DPAK', 'D2PAK')
_PACKAGE_DISCRETE_RE = re.compile(
    r"\b((?:T?SOT-?(?:23|323|363|563|89|223)(?:-\d{1,2})?|SC-?70(?:-\d)?|"
    r"TO-(?:92|126|220(?:AB|FP)?|247|251|252|262|263)|D2PAK|D²PAK|DPAK))\b",
    re.IGNORECASE,
)
_FAMILY_MIN_PINS: dict[str, int] = {
    "SO": 6, "SOP": 6, "SOIC": 6, "MSOP": 6, "VSSOP": 6, "QSOP": 14, "SSOP": 8,
    "TSSOP": 8, "HTSSOP": 8, "DIP": 4, "PDIP": 4, "CDIP": 4, "CERDIP": 4,
    "DFN": 4, "WDFN": 4, "TDFN": 4, "UDFN": 4, "SON": 4, "WSON": 4, "VSON": 4,
    "QFN": 8, "VQFN": 8, "WQFN": 8, "UQFN": 8, "HVQFN": 8, "UFQFPN": 8, "LFCSP": 6,
    "LGA": 4, "LQFP": 8, "TQFP": 8, "QFP": 8, "WLCSP": 4, "BGA": 4,
}
_FAMILY_MAX_PINS: dict[str, int] = {
    "SO": 32, "SOP": 32, "SOIC": 32, "MSOP": 16, "VSSOP": 16, "QSOP": 28, "SSOP": 56,
    "TSSOP": 64, "HTSSOP": 64, "DIP": 64, "PDIP": 64, "CDIP": 64, "CERDIP": 64,
    "DFN": 32, "WDFN": 32, "TDFN": 32, "UDFN": 32, "SON": 32, "WSON": 32, "VSON": 32,
    "QFN": 144, "VQFN": 144, "WQFN": 144, "UQFN": 144, "HVQFN": 144, "UFQFPN": 100, "LFCSP": 144,
    "LGA": 64, "LQFP": 256, "TQFP": 256, "QFP": 256, "WLCSP": 256, "BGA": 2000,
}


class BucketRule(BaseModel):
    """Declarative routing specification provided by a DomainProfile."""

    bucket_name: str = Field(..., min_length=1)
    outline_patterns: list[str] = Field(default_factory=list)
    text_patterns: list[str] = Field(default_factory=list)
    min_keyword_hits: int = Field(default=2, ge=1)
    max_pages: int | None = Field(default=None, ge=1)


def default_datasheet_pinout_rules() -> list[BucketRule]:
    """Standard declarative routing rules covering ST, TI, ADI, NXP, Espressif, Diodes, onsemi, Bosch."""
    return [
        BucketRule(
            bucket_name="pin_def_pages",
            outline_patterns=[
                r"pin\s+definitions?",
                r"pin\s+descriptions?",
                r"pin\s+assignments?",
                r"pin\s+overview",
                r"pin\s+attributes?",
                r"pin\s+functions?",
                r"pin\s+configurations?\s+and\s+function",
                r"function\s+descriptions?",
                r"signal\s+descriptions?",
                r"terminal\s+functions?",
                r"terminal\s+descriptions?",
                r"\bpinning\b",
                r"lead\s+assignments?",
            ],
            text_patterns=[
                r"\bpin\s+name\b",
                r"\bpin\s+no\.?\b",
                r"\bpin\s+number\b",
                r"\bpin\s+function",
                r"\bpin\s+description",
                r"\bterminal\s+name\b",
                r"\bi/o\s+structure\b",
                r"\bpin\s+definition",
                r"\bpin\s+attributes?\b",
                r"\bpin\s+type\b",
                r"\bpinning\b",
                r"\bmnemonic\b",
                r"\bdescription\b",
            ],
            min_keyword_hits=2,
        ),
        BucketRule(
            bucket_name="af_matrix_pages",
            outline_patterns=[
                r"alternate\s+function",
                r"io\s+mux",
                r"pin\s+multiplex",
                r"gpio\s+matrix",
                r"peripheral\s+pin\s+assignment",
            ],
            text_patterns=[
                r"\balternate\s+function",
                r"\bio\s+mux\b",
                r"\bAF0\b",
                r"\bAF1\b",
                r"\bAF7\b",
                r"\bUSART\d",
                r"\bSPI\d",
            ],
            min_keyword_hits=2,
        ),
        BucketRule(
            bucket_name="diagram_pages",
            outline_patterns=[
                r"pinout",
                r"ballout",
                r"ball\s+map",
                r"pin\s+layout",
                r"pin\s+diagrams?",
                r"pin\s+configurations?",
                r"pin\s+connection",
                r"connection\s+diagrams?",
                r"package\s+pin",
                r"\bpinning\b",
            ],
            text_patterns=[
                r"\btop\s+view\b",
                r"\bbottom\s+view\b",
                r"\bpinout\b",
                r"\bball\s+map\b",
                r"\bpin\s+layout\b",
                r"\bpin\s+configuration",
                r"\bconnection\s+diagram",
                r"\b(?:LQFP|QFN|LFCSP|BGA|WLCSP|SOIC|MSOP|TSSOP|SOT-?23)\d*",
            ],
            min_keyword_hits=2,
        ),
    ]


def _flatten_outline(
    reader: PdfReader,
    items: list[Any],
    out: list[tuple[int, str, int]],
    depth: int = 0,
) -> None:
    for item in items:
        if isinstance(item, list):
            _flatten_outline(reader, item, out, depth + 1)
            continue
        title = str(getattr(item, "title", "") or "").strip()
        if not title:
            continue
        try:
            page_idx = reader.get_destination_page_number(item)
        except Exception:
            continue
        if isinstance(page_idx, int) and page_idx >= 0:
            out.append((depth, title, page_idx + 1))


def _route_via_outline(
    reader: PdfReader,
    page_count: int,
    rules: list[BucketRule],
) -> dict[str, list[int]]:
    try:
        raw_outline = reader.outline
    except Exception:
        return {}
    if not raw_outline:
        return {}

    flat: list[tuple[int, str, int]] = []
    _flatten_outline(reader, list(raw_outline), flat)
    if not flat:
        return {}

    # Compute child ranges and determine which nodes have descendants that match rules
    node_matches: list[list[str]] = [
        [
            rule.bucket_name
            for rule in rules
            if any(re.search(pat, title, re.IGNORECASE) for pat in rule.outline_patterns)
        ]
        for _depth, title, _pg in flat
    ]

    buckets: dict[str, set[int]] = {r.bucket_name: set() for r in rules}
    for idx, (depth, _title, start_page) in enumerate(flat):
        matched_buckets = node_matches[idx]
        if not matched_buckets:
            continue

        # Find end index of this node's subtree (stops at next node with depth <= current depth)
        subtree_end_idx = len(flat)
        has_matching_child = False
        for j in range(idx + 1, len(flat)):
            if flat[j][0] <= depth:
                subtree_end_idx = j
                break
            if node_matches[j]:
                has_matching_child = True

        # If a container chapter has more specific matching children (e.g. "4 Pinouts, pin description
        # and alternate functions" containing Figure 3..10 + Table 12 + Table 13..17), defer to children!
        if has_matching_child:
            continue

        # Section ends before the next sibling/uncle node that advances past start_page
        end_page = page_count
        for j in range(subtree_end_idx, len(flat)):
            next_start = flat[j][2]
            if next_start > start_page:
                end_page = next_start - 1
                break
            if next_start == start_page:
                end_page = start_page
                break

        for bucket_name in matched_buckets:
            for pg in range(start_page, min(end_page, page_count) + 1):
                buckets[bucket_name].add(pg)

    return {k: sorted(v) for k, v in buckets.items() if v}


def _extract_page_texts(reader: PdfReader) -> list[str]:
    texts: list[str] = []
    for page in reader.pages:
        try:
            texts.append(page.extract_text() or "")
        except Exception:
            texts.append("")
    return texts


def _calibrate_toc_offset(
    toc_entries: list[tuple[str, int]],
    page_texts: list[str],
    toc_end_page: int,
) -> int:
    """Estimate `pdf_page - printed_page` by matching TOC titles against actual body pages."""
    offsets: list[int] = []
    for title, printed_page in toc_entries[:10]:
        clean_title = re.sub(r"\s+", " ", title).strip().lower()
        if len(clean_title) < 4:
            continue
        for pdf_idx in range(toc_end_page, len(page_texts)):
            body = re.sub(r"\s+", " ", page_texts[pdf_idx]).lower()
            if clean_title in body:
                offsets.append((pdf_idx + 1) - printed_page)
                break
    if not offsets:
        return 0
    # Use the most common offset (mode) for robustness
    return max(set(offsets), key=offsets.count)


def _route_via_printed_toc(
    page_texts: list[str],
    rules: list[BucketRule],
    *,
    max_toc_scan_pages: int = 15,
) -> tuple[dict[str, list[int]], int | None]:
    toc_entries: list[tuple[str, int]] = []
    toc_end_page = 0

    for idx, text in enumerate(page_texts[:max_toc_scan_pages]):
        if not _TOC_HEADER_RE.search(text) and not toc_entries:
            continue
        matched_on_page = 0
        for line in text.splitlines():
            match = _TOC_LINE_RE.match(line)
            if match:
                toc_entries.append((match.group(1).strip(), int(match.group(2))))
                matched_on_page += 1
        if matched_on_page > 0:
            toc_end_page = idx + 1

    if not toc_entries:
        return ({}, None)

    offset = _calibrate_toc_offset(toc_entries, page_texts, toc_end_page)
    page_count = len(page_texts)
    buckets: dict[str, set[int]] = {r.bucket_name: set() for r in rules}

    for idx, (title, printed_start) in enumerate(toc_entries):
        pdf_start = max(1, min(page_count, printed_start + offset))
        pdf_end = page_count
        for _next_title, next_printed in toc_entries[idx + 1 :]:
            candidate_start = next_printed + offset
            if candidate_start > pdf_start:
                pdf_end = min(page_count, candidate_start - 1)
                break
            if candidate_start == pdf_start:
                pdf_end = pdf_start
                break

        for rule in rules:
            if any(re.search(pat, title, re.IGNORECASE) for pat in rule.outline_patterns):
                for pg in range(pdf_start, pdf_end + 1):
                    buckets[rule.bucket_name].add(pg)

    non_empty = {k: sorted(v) for k, v in buckets.items() if v}
    return (non_empty, offset if non_empty else None)


def _route_via_keyword_scoring(
    page_texts: list[str],
    rules: list[BucketRule],
) -> dict[str, list[int]]:
    buckets: dict[str, list[int]] = {r.bucket_name: [] for r in rules}
    for rule in rules:
        scored: list[tuple[int, int]] = []
        for idx, text in enumerate(page_texts):
            hits = sum(
                1 for pat in rule.text_patterns if re.search(pat, text, re.IGNORECASE)
            )
            if hits >= rule.min_keyword_hits:
                scored.append((idx + 1, hits))
        if rule.max_pages is not None and len(scored) > rule.max_pages:
            scored.sort(key=lambda item: (-item[1], item[0]))
            scored = sorted(scored[: rule.max_pages], key=lambda item: item[0])
        if scored:
            buckets[rule.bucket_name] = [pg for pg, _ in scored]
    return {k: v for k, v in buckets.items() if v}


def _is_plausible_package(prefix: str, count: int) -> bool:
    if count < 2:
        return False
    upper = prefix.upper()
    min_pins = 2
    for key, mn in _FAMILY_MIN_PINS.items():
        if upper == key or upper.endswith(key):
            min_pins = mn
            break
    if count < min_pins:
        return False
    for key, max_pins in _FAMILY_MAX_PINS.items():
        if upper == key or upper.endswith(key):
            return count <= max_pins
    return count <= 2000


def detect_package_candidates(page_texts: list[str]) -> list[str]:
    """Scan document text for candidate packages (forward, lead-first, and discrete SOT/TO/DPAK)."""
    found: set[str] = set()
    for text in page_texts:
        for match in _PACKAGE_FORWARD_RE.findall(text):
            cleaned = re.sub(r"[\s\-]+", "", match.upper())
            parts = re.fullmatch(r"([A-Z]+)(\d+)", cleaned)
            if parts and _is_plausible_package(parts.group(1), int(parts.group(2))):
                found.add(cleaned)

        for count_str, family_str in _PACKAGE_LEAD_FIRST_RE.findall(text):
            count_val = int(count_str)
            fam = family_str.upper()
            if _is_plausible_package(fam, count_val):
                found.add(f"{fam}{count_val}")

        for match in _PACKAGE_DISCRETE_RE.findall(text):
            cleaned = match.upper().replace("²", "2")
            found.add(cleaned)

    return sorted(found)


def run_router(
    pdf_path: Path,
    preflight: PreflightReport,
    *,
    profile_id: str,
    profile_version: str = "0.1.0",
    routing_mode: RoutingMode = RoutingMode.SELECTIVE_BUCKETS,
    bucket_rules: list[BucketRule] | None = None,
    params: Mapping[str, Any] | None = None,
    overrides: Mapping[str, Any] | None = None,
    metadata_extractor: Callable[[list[str]], dict[str, Any]] | None = None,
    cache: SpecSmithCache | None = None,
    s0_cache_key: str | None = None,
    password: str | None = None,
) -> RoutingReport:
    """Execute Stage 1 multi-label routing with Outline -> Printed TOC -> Keyword Scoring cascade."""
    cache_key: str | None = None
    if cache is not None and s0_cache_key is not None:
        cache_key = stage1_key(
            s0_key=s0_cache_key,
            profile_id=profile_id,
            profile_version=profile_version,
            canonical_params=params or {},
            overrides=overrides,
        )
        cached = cache.get_model(cache_key, RoutingReport)
        if cached is not None:
            return cached

    reader = PdfReader(str(pdf_path))
    if reader.is_encrypted:
        reader.decrypt(password if password is not None else "")

    page_texts = _extract_page_texts(reader)
    profile_meta = metadata_extractor(page_texts) if metadata_extractor is not None else {}

    if routing_mode == RoutingMode.FULL_DOCUMENT:
        non_blank_pages = [
            p.page_number for p in preflight.pages if p.typology != PageTypology.BLANK
        ]
        report = RoutingReport(
            profile_id=profile_id,
            routing_mode=routing_mode,
            routing_method="full_document",
            buckets={"all_pages": non_blank_pages},
            profile_metadata=profile_meta,
        )
    else:
        rules = bucket_rules or []
        toc_offset: int | None = None
        buckets = _route_via_outline(reader, preflight.page_count, rules)
        method = "outline"

        if not buckets:
            buckets, toc_offset = _route_via_printed_toc(page_texts, rules)
            method = "printed_toc"

        if not buckets:
            buckets = _route_via_keyword_scoring(page_texts, rules)
            method = "keyword_scoring"
        else:
            # Hybrid Backfill: if Outline/TOC populated some buckets but left others empty,
            # backfill only the empty buckets via lightweight keyword scoring (never overwriting outline hits).
            missing_rules = [r for r in rules if not buckets.get(r.bucket_name)]
            if missing_rules:
                backfilled = _route_via_keyword_scoring(page_texts, missing_rules)
                if backfilled:
                    for b_name, b_pages in backfilled.items():
                        buckets[b_name] = b_pages
                    method = f"{method}+keyword_backfill"

        # Apply explicit page additions/overrides (used by Stage 4 -> Stage 1 backtracking!)
        if overrides and "add_pages" in overrides:
            add_map = overrides["add_pages"]
            if isinstance(add_map, Mapping):
                for bucket_name, extra_pages in add_map.items():
                    merged = set(buckets.get(str(bucket_name), []))
                    for pg in extra_pages:
                        pg_int = int(pg)
                        if 1 <= pg_int <= preflight.page_count:
                            merged.add(pg_int)
                    buckets[str(bucket_name)] = sorted(merged)

        # Ensure every declared bucket key exists (even if empty) for predictable downstream gates
        for rule in rules:
            buckets.setdefault(rule.bucket_name, [])

        report = RoutingReport(
            profile_id=profile_id,
            routing_mode=routing_mode,
            routing_method=method,
            toc_page_offset=toc_offset,
            buckets=buckets,
            profile_metadata=profile_meta,
        )

    if cache is not None and cache_key is not None:
        cache.put_model(cache_key, report)
    return report
