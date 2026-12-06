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

# 4. Universal parsing for ANY PDF (0 LLM default, or add `--provider ollama` for local semantic summary)
specsmith run report.pdf --profile generic --format excel --out report_dir.xlsx
specsmith run report.pdf --profile generic --provider ollama --model qwen2.5:7b

# 5. Built-in cross-domain deterministic profiles (all 0-LLM default!)
specsmith run regmap.pdf --profile ic.registers --format excel --out registers.xlsx
specsmith run form_10k.pdf --profile finance.10k --format excel --out financials.xlsx
specsmith run nda.pdf --profile legal.contract --format excel --out contract_audit.xlsx

# 6. Zero-cost Verified Data Flywheel (export Stage-4-verified ChatML JSONL + Ollama Modelfile)
specsmith dataset stats
specsmith dataset export --out specsmith_sft.jsonl
specsmith dataset modelfile --base-model qwen2.5:3b --adapter-path ./lora_adapters --out Modelfile
# ollama create specsmith-3b -f Modelfile

# 7. Inspect Stage Gate reports, validate edited JSON, or manage cache
specsmith gate verify <run_id> --stage 4
specsmith validate pinout.json --profile datasheet.pinout
specsmith cache status
specsmith cache purge --images-only
```

### Built-in Domain Profiles (`specsmith profiles`)

| Profile ID | Routing Mode | Deterministic Stage 4 Verification (0 LLM) |
| :--- | :--- | :--- |
| `datasheet.pinout` | `SELECTIVE_BUCKETS` | Pin counts, QFN/DFN Exposed Pad, 1..N continuity, JEDEC BGA grid, 3-Tier Track A vs Track B diagram diff |
| `ic.registers` | `SELECTIVE_BUCKETS` | Register offset uniqueness & alignment, bit-field overlap & range bounds, reset-value bit-width overflow |
| `finance.10k` | `SELECTIVE_BUCKETS` | Fundamental accounting identity (`Assets = Liabilities + Equity`), section subtotal conservation, negative `(x)` parsing |
| `legal.contract` | `FULL_DOCUMENT` | Hierarchical clause tree (`1`, `1.1`, `1.1.1`), defined-term extraction, broken cross-reference (`Section X.Y`) detection |
| `generic` | `FULL_DOCUMENT` | Universal preflight, layout telemetry, Markdown, headings, `Key: Value` specs, plus optional local Ollama semantic summary |

### Exit Codes
- `0`: Pipeline completed and Stage 4/5 validation passed.
- `1`: Hard preflight, Air-Gap, or runtime error.
- `2`: Pipeline completed, but deterministic validation reported errors/conflicts.
- `3`: Terminated by cycle guard, transition cap, or cost budget ceiling.

---

## Real-World Stress-Test Proven (200 Multi-Vendor PDFs)

Validated across **200 distinct public datasheets (12 semiconductor vendors, 15 component categories, 15,799 pages)** with **0 crashes**, **99.7% table extraction yield**, **88.3% zero-LLM vector diagram extraction**, and **100% 0-LLM full pass** across flagship multi-vendor datasheets:
- **Espressif `ESP32-C3` (QFN32)**: 33/33 pins (32 regular + 1 EP), **32/32 `VERIFIED_EXACT`**, `errors=0`, `PASSED`.
- **STMicroelectronics `STM32G071` (LQFP64, 140 pages)**: 64/64 pins (`missing=[]`), `errors=0`, `PASSED`.
- **Texas Instruments `MSPM0G3507` (LQFP64, 120 pages)**: 64/64 pins (`missing=[]`), `errors=0`, `PASSED`.

---

## Release History

- **v0.3 (Autonomous Offline OCR, QuadrantTiler VLM Fallback & Zero-Cost Data Flywheel)**:
  - **Stage 2 Auto-OCR Escalation**: Automatically escalates `SCANNED_RASTER`, `GARBLED_CMAP`, and `VECTOR_OUTLINED` pages to offline `RapidOCR` (`[ocr]`) with Merkle CAS caching and `OCRTextBox` (`NormBBox`) coordinates; degrades gracefully when `[ocr]` is absent.
  - **Tier-3 `QuadrantTiler` + Local VLM Fallback**: `extract_visual_track` crops high-res 200 DPI tiles so small local VLMs (`qwen2.5vl:3b`) stay well inside 4096 context windows; `OllamaProvider` enforces `max_tokens` to prevent runaway generation.
  - **Zero-Cost Verified Data Flywheel (`specsmith dataset`)**: Automatically records Stage-4-verified (`passed=True`, 0 errors, 0 conflicts) runs and exports deduplicated ChatML SFT JSONL (`specsmith dataset export`) plus ready-to-run Ollama `Modelfile` (`specsmith dataset modelfile`).
- **v0.2 (Universal Multi-Domain & Visual Scalability)**:
  - Multi-table page isolation (`TableParseResult.tables`), horizontal `colspan` pin recovery, prose-preserving Markdown + borderless mid-word slice guard (`STM32G071` & `TI MSPM0G3507` hit 64/64 pins `PASSED`).
  - OOM-safe `QuadrantTiler` using native `pypdfium2` viewport `crop=(left, bottom, right, top)` + `NormBBox` page-space projection for dense 256+ BGA & A0/A1 CAD sheets.
  - Upgraded `generic` v0.2 with deterministic headings + `Key: Value` extraction and optional free local Ollama chunked semantic synthesis (`--provider ollama`).
  - Pluggable zero-core-leak `SpecSmithPipeline.run_profile()` powering 3 new cross-domain profiles: `ic.registers`, `finance.10k`, and `legal.contract` (across CLI, Excel, `validate`, and MCP).
- **v0.1 (Milestones 1–5 Foundation)**:
  - Core schemas, geometry, Merkle CAS cache + LRU GC, Air-Gap config, `BaseDomainProfile` registry, 3-Tier Diff engine, fast pure-`pypdf` Preflight, multi-label Router, 3-tier `PdfPlumber` + zero-LLM `VectorGeometryParser`, local `OllamaProvider`, bounded `S4 → S1` auto-backtracking, Gates 0–5 + immutable ledger, formula-safe Excel & `AuditManifest`, 6+1 Agent Verification SKILLs, sandboxed `specsmith-mcp`, and GitHub Actions CI.
