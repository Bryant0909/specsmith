"""Unit tests covering all 7 M3 backlog items (M3-01..M3-07) in datasheet.pinout extractor."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from specsmith.core.extractor import build_chunk_windows, deduplicate_chunk_items
from specsmith.core.preflight import run_preflight
from specsmith.core.schemas import PageTelemetry
from specsmith.parsers.base import TableParseResult
from specsmith.profiles.datasheet_pinout.extractor import (
    clean_pin_field,
    expand_pin_numbers,
    extract_af_matrix_deterministic,
    extract_pinout_deterministic,
    extract_visual_track,
    flatten_table_headers,
    join_af_matrix,
    match_diagram_pages_for_package,
)
from specsmith.profiles.datasheet_pinout.schemas import ComponentPin, PackageFamily, PinType
from specsmith.providers.ollama_provider import OllamaProvider
from tests.fixtures.pdf_factory import build_edge_case_preflight_pdf, build_mcu_datasheet_pdf


def _tbl(page: int, rows: list[list[str]]) -> TableParseResult:
    return TableParseResult(
        page_number=page,
        parser_id="pdfplumber",
        raw_rows=rows,
        telemetry=PageTelemetry(page_number=page),
    )


def test_m3_01_match_diagram_pages_for_package(tmp_path: Path) -> None:
    pdf = build_mcu_datasheet_pdf(tmp_path / "mcu.pdf")
    lqfp_matches = match_diagram_pages_for_package(pdf, [3, 4], target_package="LQFP8")
    assert lqfp_matches == [(3, PackageFamily.LQFP)]

    bga_matches = match_diagram_pages_for_package(pdf, [3, 4], target_package="LFBGA12")
    assert bga_matches == [(4, PackageFamily.BGA)]


def test_m3_02_flatten_multi_row_headers_st_ti_espressif() -> None:
    # Espressif ESP32-C3 2-row merged header
    esp_rows = [
        ["Pin", "Pin", "Pin", "Pin Providing", "5Pin Settings", ""],
        ["No.", "Name", "Type", "2-4Power", "At Reset", "After Reset"],
        ["1", "LNA_IN", "Analog", "", "", ""],
    ]
    esp_hdrs, esp_data = flatten_table_headers(esp_rows)
    assert esp_hdrs[:4] == ["Pin No.", "Pin Name", "Pin Type", "Pin Providing Power"]
    assert len(esp_data) == 1

    # ST STM32G071 2-row merged header
    st_rows = [
        ["Pin number", "", "", "Pin name", "Pin type", "I/O structure"],
        ["WLCSP25", "UFQFPN28", "LQFP64", "", "", ""],
        ["-", "7", "12", "PA0", "I/O", "FT"],
    ]
    st_hdrs, st_data = flatten_table_headers(st_rows)
    assert st_hdrs == ["WLCSP25", "UFQFPN28", "LQFP64", "Pin name", "Pin type", "I/O structure"]
    assert len(st_data) == 1

    # TI MSPM0G3507 2-row merged header
    ti_rows = [
        ["", "", "SIGNAL NAMES", "", "PIN NUMBER", ""],
        ["PINCMx", "PIN NAME", "ANALOG", "DIGITAL [PIN FUNCTION] (1)", "64 LQFP", "48 LQFP, VQFN"],
        ["21", "PA10", "", "UART0_TX [2] / SPI0_POCI [3]", "56", "18"],
    ]
    ti_hdrs, ti_data = flatten_table_headers(ti_rows)
    assert ti_hdrs[1] == "PIN NAME"
    assert ti_hdrs[4] == "64 LQFP"
    assert len(ti_data) == 1


def test_m3_03_m3_04_m3_05_deterministic_extract_expand_clean_and_af_join() -> None:
    # Clean leading range superscripts & trailing parenthesized notes
    assert clean_pin_field("2-4Power") == ("Power", ["footnote(2-4)"])
    assert clean_pin_field("Standard drive with wake(2)") == (
        "Standard drive with wake",
        ["footnote(2)"],
    )
    # Must NOT strip legitimate voltage rail names like '5V' or '3V3'
    assert clean_pin_field("5V")[0] == "5V"
    assert clean_pin_field("3V3")[0] == "3V3"

    # M3-04 Multi-pin & range expansion
    assert expand_pin_numbers("12, 24, 36, 48") == ["12", "24", "36", "48"]
    assert expand_pin_numbers("1-4") == ["1", "2", "3", "4"]
    assert expand_pin_numbers("A1-A3") == ["A1", "A2", "A3"]
    assert expand_pin_numbers("-") == []

    # TI-style table with inline AF + grouped GND row + skipped '-' row
    ti_tbl = _tbl(
        12,
        [
            ["", "", "SIGNAL NAMES", "", "PIN NUMBER", ""],
            ["PINCMx", "PIN NAME", "ANALOG", "DIGITAL [PIN FUNCTION] (1)", "64 LQFP", "48 LQFP, VQFN"],
            ["21", "PA10", "ADC0_IN1", "UART0_TX [2] / SPI0_POCI [3]", "56", "18"],
            ["5", "PA30", "", "I2C1_SDA [2]", "37", "\u2013"],
            ["-", "VSS", "", "", "1, 2", "1, 2"],
        ],
    )
    pins_48 = extract_pinout_deterministic([ti_tbl], target_package="LQFP48")
    # Pin 37 (PA30) has en-dash for 48 LQFP -> must be filtered out!
    assert [p.pin_number for p in pins_48] == ["18", "1", "2"]
    pa10 = pins_48[0]
    assert pa10.pin_name == "PA10"
    assert [af.function_name for af in pa10.alternate_functions] == ["UART0_TX", "SPI0_POCI"]
    assert [af.peripheral_group for af in pa10.alternate_functions] == ["UART", "SPI"]

    # Standalone ST-style AF Matrix Left Join + source_pages aggregation
    af_tbl = _tbl(
        49,
        [
            ["Pin Name", "AF0", "AF7"],
            ["PA10", "SYS_TRACED0", "USART1_RX"],
        ],
    )
    af_map = extract_af_matrix_deterministic([af_tbl])
    joined = join_af_matrix(pins_48, af_map)
    pa10_joined = joined[0]
    assert pa10_joined.source_pages == [12, 49]
    assert any(af.function_name == "USART1_RX" and af.af_index == "AF7" for af in pa10_joined.alternate_functions)


def test_m3_06_visual_track_escalates_to_local_ollama_vlm_on_scanned_page(tmp_path: Path) -> None:
    edge_pdf = build_edge_case_preflight_pdf(tmp_path / "edge.pdf")
    pf = run_preflight(edge_pdf)
    pages_by_num = {p.page_number: p for p in pf.pages}

    # Page 3 is SCANNED_RASTER -> Track B1 skips -> escalates cleanly to mocked local Ollama VLM!
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "qwen2.5vl:7b",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "entries": [
                                        {"pin_number": "1", "pin_name": "VDD", "source_page": 3},
                                        {"pin_number": "2", "pin_name": "VSS", "source_page": 3},
                                    ]
                                }
                            )
                        }
                    }
                ],
            },
        )

    provider = OllamaProvider(client=httpx.Client(transport=httpx.MockTransport(handler)))
    entries, metas = extract_visual_track(
        edge_pdf,
        [(3, PackageFamily.QFN)],
        pages_by_num,
        target_package="QFN2",
        provider=provider,
    )
    assert len(entries) == 2
    assert entries[0].pin_name == "VDD"
    # QuadrantTiler splits A4 scanned pages into 4 overlapping 200 DPI tiles & deduplicates pins
    assert len(metas) == 4

    # When use_quadrant_tiler=False, falls back to single 120 DPI full-page call
    entries_full, metas_full = extract_visual_track(
        edge_pdf,
        [(3, PackageFamily.QFN)],
        pages_by_num,
        target_package="QFN2",
        provider=provider,
        use_quadrant_tiler=False,
    )
    assert len(entries_full) == 2
    assert len(metas_full) == 1
    assert metas[0].provider == "ollama"


def test_m3_07_chunk_windows_and_overlap_dedup_and_discrete_component() -> None:
    windows = build_chunk_windows([42, 43, 44, 45, 46, 47], chunk_size=4, context_overlap=1)
    assert len(windows) == 2
    assert windows[0].context_pages == []
    assert windows[0].emit_pages == [42, 43, 44, 45]
    assert windows[1].context_pages == [45]
    assert windows[1].emit_pages == [46, 47]

    # Overlap dedup prefers richer record
    sparse = ComponentPin(pin_number="1", pin_name="G", pin_type=PinType.UNKNOWN, source_pages=[1])
    rich = ComponentPin(
        pin_number="1", pin_name="GATE", pin_type=PinType.INPUT, notes="MOSFET Gate", source_pages=[1]
    )
    merged = deduplicate_chunk_items([sparse, rich], key_fn=lambda p: p.pin_number)
    assert len(merged) == 1
    assert merged[0].pin_name == "GATE"
