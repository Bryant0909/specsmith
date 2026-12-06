# SpecSmith

**100% Free, Local-First, Stage-Gated PDF Parsing Engine with Deterministic Verification & Per-Stage Agent Audit SKILLs.**

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)

## Why SpecSmith?

Most PDF extraction tools either trust brittle heuristics silently or dump hundreds of pages into paid cloud LLMs and hope they don't hallucinate. **SpecSmith** takes a strict systems-engineering approach:

1. **Zero-Paid-API First**: Pure Python deterministic parsing + **programmatic vector diagram geometry** (`VectorGeometryParser`) first, escalating to offline OCR (`[ocr]`), Docling (`[docling]`), and local **Ollama** (`http://localhost:11434/v1`) only when needed.
2. **6-Stage Bounded Auto-Backtracking Pipeline**:
   - **Stage 0 (Preflight & Security)**: DoS limits, encryption classification, 6-class page typology (including `vector_outlined` & `garbled_cmap`), and `Tr=3` prompt-injection detection.
   - **Stage 1 (Multi-Label Routing)**: `Outline → Printed TOC (+ Page Offset) → Keyword Scoring + Hybrid Backfill` across `SELECTIVE_BUCKETS` or `FULL_DOCUMENT` modes.
   - **Stage 2 (Multi-Track Parsing & `NormBBox` DIR)**: 3-tier `pdfplumber` table cascade (ruled → horizontal-lines → borderless), 90° rotated header reconstruction, superscript footnote stripping, zero-LLM `VectorGeometryParser`, and `pypdfium2` OOM-clamped PNG rendering.
   - **Stage 3 (Profile-Driven Extraction)**: Multi-row merged header flattening, deterministic table extraction, multi-pin range expansion (`12, 24, 36`, `A1-A4`), AF Matrix Left Join, and Nonce-isolated local Ollama fallback with Pydantic auto-repair.
   - **Stage 4 (100% Deterministic Validation)**: Pin counts, QFN/DFN Exposed Pad allowance, linear 1..N continuity, JEDEC BGA coordinate & depopulated-center rules, 3-tier `VERIFIED_EXACT / VERIFIED_ALIAS / CONFLICT` cross-track diff, and automatic `S4 → S1` incremental backtracking on missing pages.
   - **Stage 5 (Safe Export & Audit Trail)**: `jq`-clean `stdout` JSON, formula-injection-neutralized color-coded Excel (`ExcelTableBuilder`), and reproducible `audit_manifest.json`.
3. **Per-Stage Verification Gates & 6+1 Agent SKILLs**: Every stage (0..5) runs a Single-Source-of-Truth Python gate (`src/specsmith/gates/`), commits an immutable `gate_N_decision.json` ledger entry, and pairs with thin `skills/specsmith-verify-stage0..5/SKILL.md` protocols + a sandboxed MCP server (`specsmith-mcp`).
4. **Commercial-Friendly License Hygiene & Air-Gap Ready**: Apache-2.0 licensed, zero GPL/AGPL/LGPL dependencies (enforced in CI via `scripts/check_licenses.py`), `--air-gap` fail-closed mode, and LRU image-first disk cache cap (`max_cache_size_mb`).

---

## Quick Start

```bash
# Core install (zero paid API keys required!)
pip install -e .

# Optional local extras
pip install -e ".[ocr]"       # Offline RapidOCR + ONNXRuntime for scanned PDFs
pip install -e ".[docling]"   # Docling TableFormer for complex layouts
pip install -e ".[mcp]"       # Sandboxed step-by-step MCP Server (`specsmith-mcp`)
pip install -e ".[dev]"       # pytest, ruff, mypy, pip-licenses
```

### CLI Examples

```bash
# 1. Inspect any PDF (Stage 0 + Stage 1, 0 LLM)
specsmith inspect datasheet.pdf --profile datasheet.pinout

# 2. Extract & cross-verify pinout to color-coded Excel + Audit Manifest (0 LLM)
specsmith run datasheet.pdf \
  --profile datasheet.pinout \
  --param package=QFN32 \
  --provider none \
  --format excel \
  --out pinout_review.xlsx \
  --audit-out audit_manifest.json

# 3. Clean JSON directly to stdout for Unix / jq piping
specsmith run datasheet.pdf --profile datasheet.pinout --param package=QFN32 --provider none | jq '.validation'

# 4. Universal deterministic parsing for ANY PDF (0 LLM)
specsmith run report.pdf --profile generic --format excel --out report_dir.xlsx

# 5. Inspect Stage Gate reports, validate edited JSON, or manage cache
specsmith gate verify <run_id> --stage 4
specsmith validate pinout.json --profile datasheet.pinout
specsmith cache status
specsmith cache purge --images-only
```

### Exit Codes
- `0`: Pipeline completed and Stage 4/5 validation passed.
- `1`: Hard preflight, Air-Gap, or runtime error.
- `2`: Pipeline completed, but deterministic validation reported errors/conflicts.
- `3`: Terminated by cycle guard, transition cap, or cost budget ceiling.

---

## Real-World Stress-Test Proven (200 Multi-Vendor PDFs)

Validated across **200 distinct public datasheets (12 semiconductor vendors, 15 component categories, 15,799 pages)** with **0 crashes**, **99.7% table extraction yield**, **88.3% zero-LLM vector diagram extraction**, and **32/32 `VERIFIED_EXACT` zero-LLM full pass** on official Espressif `ESP32-C3` QFN32.

---

## v0.1 Release Checklist

- [x] **Milestone 1**: Core schemas (`NormBBox`, `GateDecision`), coordinate geometry, Merkle CAS cache + LRU GC, Air-Gap config, `BaseDomainProfile` registry, 3-Tier Diff engine, and `datasheet.pinout` deterministic Stage 4 validator (96% coverage).
- [x] **Milestone 2**: Stage 0 fast pure-`pypdf` Preflight, Stage 1 multi-label Router + hybrid backfill, Stage 2 3-tier `PdfPlumber` + zero-LLM `VectorGeometryParser` + `pypdfium2` + synthetic fixtures (battle-tested on 200 real PDFs).
- [x] **Milestone 3**: Stage 3 deterministic extractor (`M3-01`..`M3-07`), local `OllamaProvider` (Nonce isolation + Pydantic repair), AF Matrix Join, and bounded `S4 → S1` auto-backtracking state machine.
- [x] **Milestone 4**: Gates 0–5 + immutable ledger, Stage 5 formula-safe Excel & AuditManifest exporters, Unix CLI, and `generic` v0.1 profile.
- [x] **Milestone 5**: 6+1 thin Agent Verification SKILLs + zero-drift contract test, sandboxed `specsmith-mcp` server, `[ocr]`/`[docling]` extras, benchmark runner, and GitHub Actions CI with SPDX license hygiene gate.
