"""Unit tests for Stage 1 multi-label router (Outline, Printed TOC + Offset, Keyword Scoring, Full-Doc)."""

from __future__ import annotations

from pathlib import Path

from specsmith.core.cache import SpecSmithCache, stage0_key
from specsmith.core.preflight import run_preflight
from specsmith.core.router import (
    default_datasheet_pinout_rules,
    detect_package_candidates,
    run_router,
)
from specsmith.core.schemas import RoutingMode
from tests.fixtures.pdf_factory import build_edge_case_preflight_pdf, build_mcu_datasheet_pdf


def test_router_via_pdf_outline_and_cache_hit(tmp_path: Path) -> None:
    pdf = build_mcu_datasheet_pdf(tmp_path / "mcu_outline.pdf", include_outline=True)
    cache = SpecSmithCache(tmp_path / ".cache")
    preflight = run_preflight(pdf, cache=cache)
    s0_k = stage0_key(preflight.source_sha256, "0.1.0", "1", "1")

    routing = run_router(
        pdf,
        preflight,
        profile_id="datasheet.pinout",
        bucket_rules=default_datasheet_pinout_rules(),
        params={"package": "LQFP8"},
        metadata_extractor=lambda texts: {"detected_packages": detect_package_candidates(texts)},
        cache=cache,
        s0_cache_key=s0_k,
    )

    assert routing.routing_method == "outline"
    assert routing.buckets["diagram_pages"] == [3, 4]
    assert routing.buckets["pin_def_pages"] == [5, 6, 7]
    assert routing.buckets["af_matrix_pages"] == [8]
    assert routing.profile_metadata["detected_packages"] == ["LFBGA12", "LQFP8"]

    # Second call hits Stage 1 Merkle cache
    cached = run_router(
        pdf,
        preflight,
        profile_id="datasheet.pinout",
        bucket_rules=default_datasheet_pinout_rules(),
        params={"package": "LQFP8"},
        cache=cache,
        s0_cache_key=s0_k,
    )
    assert cached.buckets == routing.buckets


def test_router_fallback_to_printed_toc_with_offset_calibration(tmp_path: Path) -> None:
    # No PDF bookmarks -> falls back to Printed TOC on page 2 with +2 offset!
    pdf = build_mcu_datasheet_pdf(tmp_path / "mcu_no_outline.pdf", include_outline=False)
    preflight = run_preflight(pdf)

    routing = run_router(
        pdf,
        preflight,
        profile_id="datasheet.pinout",
        bucket_rules=default_datasheet_pinout_rules(),
    )

    assert routing.routing_method == "printed_toc"
    assert routing.toc_page_offset == 2
    assert routing.buckets["diagram_pages"] == [3, 4]
    assert routing.buckets["pin_def_pages"] == [5, 6, 7]
    assert routing.buckets["af_matrix_pages"] == [8]


def test_router_full_document_mode_skips_blank_pages_and_supports_overrides(tmp_path: Path) -> None:
    edge_pdf = build_edge_case_preflight_pdf(tmp_path / "edge.pdf")
    preflight = run_preflight(edge_pdf)

    full = run_router(
        edge_pdf,
        preflight,
        profile_id="generic",
        routing_mode=RoutingMode.FULL_DOCUMENT,
    )
    assert full.routing_method == "full_document"
    # Page 5 is BLANK and excluded from full_document bucket
    assert full.buckets["all_pages"] == [1, 2, 3, 4]

    # Test backtrack override adding a missed page cleanly
    mcu_pdf = build_mcu_datasheet_pdf(tmp_path / "mcu.pdf", include_outline=True)
    mcu_pf = run_preflight(mcu_pdf)
    patched = run_router(
        mcu_pdf,
        mcu_pf,
        profile_id="datasheet.pinout",
        bucket_rules=default_datasheet_pinout_rules(),
        overrides={"add_pages": {"pin_def_pages": [2]}},
    )
    assert 2 in patched.buckets["pin_def_pages"]


def test_detect_package_candidates_handles_lead_first_and_rejects_thermal_specs() -> None:
    texts = [
        "Available in 8-lead SOIC, 10-lead MSOP, and 48-lead, 7 mm \u00d7 7 mm LFCSP packages.",
        "Also offered in SOT23-5, WSON-8, LGA-14, and TO-220.",
        # Thermal specs & bogus counts must NOT be misclassified as packages!
        "Thermal resistance: SOIC 107°C/W, WLCSP 500 mW, MSOP 138 C/W, SOIC-107.",
    ]
    detected = detect_package_candidates(texts)
    assert "SOIC8" in detected
    assert "MSOP10" in detected
    assert "LFCSP48" in detected
    assert "SOT23-5" in detected
    assert "WSON8" in detected
    assert "LGA14" in detected
    assert "TO-220" in detected
    assert "SOIC107" not in detected
    assert "WLCSP500" not in detected
    assert "MSOP138" not in detected
