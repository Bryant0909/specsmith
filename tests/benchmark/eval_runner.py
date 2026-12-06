"""Reproducible multi-vendor benchmark runner for SpecSmith (supports --subset quick|full)."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from specsmith.config import SpecSmithSettings
from specsmith.core.preflight import run_preflight
from specsmith.core.router import (
    default_datasheet_pinout_rules,
    detect_package_candidates,
    run_router,
)
from specsmith.parsers.pdfplumber_parser import PdfPlumberParser

DEFAULT_MANIFEST = Path("tests/benchmark/corpus_200_manifest.json")
QUICK_PARTS: frozenset[str] = frozenset(
    {"ESP32-C3", "STM32G071CB", "MSPM0G3507", "AD7124-4", "BME280"}
)


def run_benchmark(manifest_path: Path, subset: str = "quick") -> dict[str, Any]:
    entries: list[dict[str, Any]] = json.loads(manifest_path.read_text(encoding="utf-8"))
    if subset == "quick":
        entries = [e for e in entries if str(e.get("part", "")).upper() in QUICK_PARTS]

    settings = SpecSmithSettings(max_pages=4000, max_file_size_mb=250)
    t_parser = PdfPlumberParser()
    t0 = time.perf_counter()

    evaluated = 0
    pin_routed = 0
    diag_routed = 0
    tables_ok = 0
    missing_local = 0

    for entry in entries:
        pdf_path = Path(str(entry["file"]))
        if not pdf_path.is_file():
            missing_local += 1
            continue
        evaluated += 1
        pf = run_preflight(pdf_path, settings=settings)
        rt = run_router(
            pdf_path,
            pf,
            profile_id="datasheet.pinout",
            bucket_rules=default_datasheet_pinout_rules(),
            metadata_extractor=lambda texts: {"detected_packages": detect_package_candidates(texts)},
        )
        pin_pages = rt.buckets.get("pin_def_pages", [])
        if pin_pages:
            pin_routed += 1
            by_num = {p.page_number: p for p in pf.pages}
            tbl = t_parser.parse_page(pdf_path, by_num[pin_pages[0]])
            if tbl.raw_rows:
                tables_ok += 1
        if rt.buckets.get("diagram_pages"):
            diag_routed += 1

    return {
        "subset": subset,
        "evaluated": evaluated,
        "missing_local": missing_local,
        "pin_routed": pin_routed,
        "diag_routed": diag_routed,
        "first_page_tables_ok": tables_ok,
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run SpecSmith multi-vendor PDF benchmark.")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--subset", choices=["quick", "full"], default="quick")
    args = parser.parse_args()
    summary = run_benchmark(args.manifest, subset=args.subset)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
