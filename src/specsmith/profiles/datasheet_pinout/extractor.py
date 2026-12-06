"""Stage 3 deterministic-first extractor for `datasheet.pinout` covering M3-01 through M3-07."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field
from pypdf import PdfReader

from specsmith.core.extractor import ChunkWindow, deduplicate_chunk_items, run_llm_chunk_extraction
from specsmith.core.schemas import PagePreflightInfo
from specsmith.parsers.base import TableParseResult
from specsmith.parsers.vector_geometry_parser import VectorGeometryParser
from specsmith.parsers.visual_renderer import QuadrantTiler, VisualRenderer
from specsmith.profiles.datasheet_pinout.rules import parse_package_spec
from specsmith.profiles.datasheet_pinout.schemas import (
    AlternateFunction,
    ComponentPin,
    PackageFamily,
    PinType,
    VisualPinEntry,
)
from specsmith.providers.base import BaseLLMProvider, LLMGenerationMeta
from specsmith.validators.diff import normalize_pin_key

_DASH_VALUES: frozenset[str] = frozenset({"", "-", "\u2013", "\u2014", "N/A", "NA"})
_LEADING_FOOTNOTE_RANGE_RE = re.compile(r"^(\d+(?:[-\u2013,]\d+)?)(?=[A-Za-z])")
_INLINE_PAREN_NOTE_RE = re.compile(r"\s*\((\d+)\)\s*$")
_INLINE_AF_ITEM_RE = re.compile(r"([A-Za-z0-9_]+)\s*\[(\d+)\]")
_AF_HEADER_RE = re.compile(r"^(?:AF|MUX)\s*(\d{1,2})$", re.IGNORECASE)
_PERIPHERAL_PREFIX_RE = re.compile(
    r"^(USART|UART|LPUART|SPI|QSPI|OSPI|I2C|I2S|SAI|CAN|FDCAN|USB|TIM|LPTIM|ADC|DAC|COMP|OPAMP|RTC|SYS|JTAG|SWD|ETH|SDMMC|FMC|DMA|GPIO|CLK|PWM|MCO)",
    re.IGNORECASE,
)


class PinChunkResponse(BaseModel):
    """Structured LLM output wrapper for fallback chunk extraction."""

    pins: list[ComponentPin] = Field(default_factory=list)


class VisualPinListResponse(BaseModel):
    """Structured VLM output wrapper for Track B3 local Ollama diagram fallback."""

    entries: list[VisualPinEntry] = Field(default_factory=list)


def clean_pin_field(raw: str) -> tuple[str, list[str]]:
    """M3-05: Strip leading footnote range digits (e.g. '2-4Power') and trailing '(2)' notes."""
    text = re.sub(r"\s+", " ", raw).strip()
    notes: list[str] = []

    if not text:
        return ("", notes)

    # Strip trailing parenthesized footnote indices like 'Standard drive with wake(2)'
    trail_match = _INLINE_PAREN_NOTE_RE.search(text)
    if trail_match:
        notes.append(f"footnote({trail_match.group(1)})")
        text = text[: trail_match.start()].strip()

    # Strip leading superscript footnote digits ONLY when followed by words (not pin names like '5V' or '3V3')
    lead_match = _LEADING_FOOTNOTE_RANGE_RE.match(text)
    if lead_match:
        remainder = text[lead_match.end() :]
        if len(remainder) >= 3 and remainder[:2].isalpha():
            notes.append(f"footnote({lead_match.group(1)})")
            text = remainder.strip()

    return (text, notes)


def expand_pin_numbers(raw_pin: str) -> list[str]:
    """M3-04: Expand grouped pin lists ('12, 24, 36') and ranges ('1-4', 'A1-A4') deterministically."""
    cleaned = raw_pin.strip()
    if cleaned in _DASH_VALUES:
        return []

    expanded: list[str] = []
    # Split on commas or semicolons first
    for part in re.split(r"[,;/]+", cleaned):
        token = part.strip()
        if not token or token in _DASH_VALUES:
            continue

        # Numeric range: '1-4' or en-dash range
        num_range = re.fullmatch(r"(\d+)\s*[-\u2013]\s*(\d+)", token)
        if num_range:
            start_n, end_n = int(num_range.group(1)), int(num_range.group(2))
            if 0 < start_n <= end_n and (end_n - start_n) <= 64:
                expanded.extend(str(n) for n in range(start_n, end_n + 1))
                continue

        # BGA same-row range: 'A1-A4'
        bga_range = re.fullmatch(r"([A-Za-z]{1,2})(\d+)\s*[-\u2013]\s*([A-Za-z]{1,2})(\d+)", token)
        if bga_range and bga_range.group(1).upper() == bga_range.group(3).upper():
            row_lbl = bga_range.group(1).upper()
            c_start, c_end = int(bga_range.group(2)), int(bga_range.group(4))
            if 0 < c_start <= c_end and (c_end - c_start) <= 64:
                expanded.extend(f"{row_lbl}{c}" for c in range(c_start, c_end + 1))
                continue

        expanded.append(normalize_pin_key(token))
    return expanded


def _looks_like_data_row(row: list[str]) -> bool:
    non_empty = [c.strip() for c in row if c.strip()]
    if not non_empty:
        return False
    # Check if row contains actual pin numbers (digits, BGA coords, or '-' across package cols)
    first = non_empty[0]
    if first.isdigit() or first in ("-", "\u2013"):
        return True
    if re.fullmatch(r"[A-Z]{1,2}\d+", first):
        return True
    # Also handle TI Pin Attributes rows where col 0 is PINCMx integer & col 1 is PA0/PB1
    return bool(len(non_empty) >= 2 and re.fullmatch(r"P[A-K]\d+(?:[-/].*)?", non_empty[1]))


def flatten_table_headers(rows: list[list[str]]) -> tuple[list[str], list[list[str]]]:
    """M3-02: Deterministically flatten 1-row or 2-row merged headers (ST, TI, Espressif styles)."""
    if not rows:
        return ([], [])
    col_count = max(len(r) for r in rows)
    padded = [r + [""] * (col_count - len(r)) for r in rows]

    if len(padded) == 1:
        cleaned = [clean_pin_field(c)[0] for c in padded[0]]
        return (cleaned, [])

    row0 = [clean_pin_field(c)[0] for c in padded[0]]
    row1 = [clean_pin_field(c)[0] for c in padded[1]]

    # Check if row1 is a sub-header row (not data!) — e.g. ESP32 ('Pin' + 'No.'), ST ('Pin number' + 'LQFP64'),
    # TI ('SIGNAL NAMES' + 'PIN NAME', 'PIN NUMBER' + '64 LQFP')
    if not _looks_like_data_row(row1):
        # Forward-fill non-empty group headers across empty spans in row0
        filled_parent: list[str] = []
        last_parent = ""
        for cell in row0:
            if cell:
                last_parent = cell
            filled_parent.append(last_parent)

        merged: list[str] = []
        group_containers = {"pin number", "pin numbers", "signal names"}
        for idx in range(col_count):
            p_val = row0[idx]
            c_val = row1[idx]
            group_val = filled_parent[idx]
            if c_val and (p_val.lower() in group_containers or (not p_val and group_val.lower() in group_containers)):
                merged.append(c_val)
            elif c_val and p_val and p_val.lower() not in c_val.lower():
                merged.append(f"{p_val} {c_val}".strip())
            elif c_val:
                if group_val and group_val.lower() not in c_val.lower() and not p_val:
                    merged.append(f"{group_val} {c_val}".strip())
                else:
                    merged.append(c_val)
            else:
                merged.append(p_val)
        return (merged, padded[2:])

    return (row0, padded[1:])


def _normalize_pkg_token(text: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "", text.upper())


def _header_matches_package(header: str, target_package: str) -> bool:
    """Match 'LQFP64' against 'LQFP64', '64 LQFP', 'LQFP64 / UFBGA64', '48 LQFP, VQFN', etc."""
    norm_target = _normalize_pkg_token(target_package)
    norm_header = _normalize_pkg_token(header)
    if not norm_target or not norm_header:
        return False
    if norm_target in norm_header:
        return True

    # Also match inverted TI style: '64 LQFP' or '48 LQFP, VQFN' for target 'LQFP64' / 'LQFP48' / 'VQFN48'
    family, count = parse_package_spec(target_package)
    if count is not None and family != PackageFamily.OTHER:
        count_re = rf"\b{count}\b"
        if re.search(count_re, header) and family.value.lower() in header.lower():
            return True
    return False


def infer_pin_type(raw_type: str, pin_name: str) -> PinType:
    """Map vendor-specific pin type codes (ST 'S'/'I/O', TI/Espressif 'IO'/'Power') to PinType."""
    t = raw_type.strip().upper()
    name = pin_name.strip().upper()
    compact = re.sub(r"\s+", "", name).replace("\u2212", "-")

    # Check explicit pin name cues for Power / Ground / Reset / NC / EP
    if name in ("EP", "EPAD", "PAD", "THERMAL PAD", "EXPOSED PAD") or "THERMAL" in name:
        return PinType.EP
    if compact in ("NC", "N.C.", "N/C", "DNC", "NOCONNECT"):
        return PinType.NC
    if any(
        compact.startswith(p)
        for p in (
            "VDD",
            "VCC",
            "VBAT",
            "VREF+",
            "AVDD",
            "DVDD",
            "VBUS",
            "VIN",
            "VREG",
            "+VS",
            "VS+",
            "VPOS",
            "PVDD",
            "IOVDD",
            "VDDIO",
        )
    ) or compact in ("VS", "VP", "IN", "V+"):
        return PinType.POWER
    if any(
        compact.startswith(g)
        for g in (
            "VSS",
            "GND",
            "AGND",
            "DGND",
            "VREF-",
            "AVSS",
            "PGND",
            "CPGND",
            "EPGND",
            "-VS",
            "VS-",
            "VNEG",
            "VEE",
        )
    ) or compact in ("COM", "V-"):
        return PinType.GROUND
    if name in ("NRST", "RESET", "RST", "CHIP_EN", "EN", "NRESET", "RESETN") or "NRST" in name:
        return PinType.RESET
    if name.startswith("BOOT"):
        return PinType.BOOT

    if t in ("I/O", "IO", "B", "BIDIR", "BIDIRECTIONAL"):
        return PinType.IO
    if t in ("I", "IN", "INPUT"):
        return PinType.INPUT
    if t in ("O", "OUT", "OUTPUT"):
        return PinType.OUTPUT
    if t in ("P", "PWR", "POWER", "SUPPLY", "S"):
        return PinType.POWER
    if t in ("G", "GND", "GROUND"):
        return PinType.GROUND
    if t in ("A", "ANALOG", "ANA"):
        return PinType.ANALOG
    if t in ("R", "RST", "RESET"):
        return PinType.RESET
    if t in ("CLK", "CLOCK"):
        return PinType.CLOCK
    if t in ("NC", "N.C."):
        return PinType.NC
    return PinType.UNKNOWN


def _infer_peripheral_group(func_name: str) -> str | None:
    match = _PERIPHERAL_PREFIX_RE.match(func_name.strip())
    if not match:
        return None
    token = match.group(1).upper()
    if token in ("USART", "UART", "LPUART"):
        return "UART"
    if token in ("SPI", "QSPI", "OSPI"):
        return "SPI"
    if token in ("TIM", "LPTIM"):
        return "TIM"
    if token in ("CAN", "FDCAN"):
        return "CAN"
    return token


def _parse_inline_af_string(raw_af: str) -> list[AlternateFunction]:
    """Parse TI-style inline AF lists like 'UART0_TX [2] / SPI0_POCI [3] / I2C0_SDA [4]'."""
    afs: list[AlternateFunction] = []
    for func_name, idx in _INLINE_AF_ITEM_RE.findall(raw_af):
        afs.append(
            AlternateFunction(
                af_index=f"AF{idx}",
                function_name=func_name,
                peripheral_group=_infer_peripheral_group(func_name),
            )
        )
    return afs


def extract_pinout_deterministic(
    table_results: list[TableParseResult],
    *,
    target_package: str,
) -> list[ComponentPin]:
    """M3-02/M3-03/M3-04/M3-05/M3-07: Zero-LLM deterministic table-to-pinout extractor."""
    extracted: list[ComponentPin] = []

    for tbl in table_results:
        candidate_grids = tbl.tables if tbl.tables else ([tbl.raw_rows] if tbl.raw_rows else [])
        for grid in candidate_grids:
            if len(grid) < 2:
                continue

            headers, data_rows = flatten_table_headers(grid)
            if not headers or not data_rows:
                continue

            # Locate column indices cleanly across ST / TI / Espressif / ADI / NXP layouts
            pin_num_col: int | None = None
            pin_name_col: int | None = None
            pin_type_col: int | None = None
            io_struct_col: int | None = None
            inline_af_col: int | None = None
            add_func_col: int | None = None
            notes_col: int | None = None

            # Priority 1: Exact target package column (for multi-package tables like STM32 / TI)
            for idx, hdr in enumerate(headers):
                if _header_matches_package(hdr, target_package):
                    pin_num_col = idx
                    break

            for idx, hdr in enumerate(headers):
                low = hdr.lower().strip()
                if pin_num_col is None and (
                    low == "pin"
                    or any(k in low for k in ("pin no", "pin number", "pin #", "ball", "terminal no"))
                ):
                    pin_num_col = idx
                elif pin_name_col is None and (
                    low in ("name", "symbol")
                    or any(k in low for k in ("pin name", "terminal name", "mnemonic", "signal name"))
                ):
                    pin_name_col = idx
                elif pin_type_col is None and (low in ("type", "pin type", "i/o") or "pin type" in low):
                    pin_type_col = idx
                elif io_struct_col is None and ("i/o structure" in low or "io structure" in low):
                    io_struct_col = idx
                elif inline_af_col is None and ("digital" in low and "function" in low):
                    inline_af_col = idx
                elif add_func_col is None and ("additional" in low or low == "analog"):
                    add_func_col = idx
                elif notes_col is None and ("note" in low or "description" in low):
                    notes_col = idx

            if pin_num_col is None or pin_name_col is None:
                continue

            for row in data_rows:
                if pin_num_col >= len(row) or pin_name_col >= len(row):
                    continue

                raw_pin_num = row[pin_num_col].strip()
                raw_pin_name = row[pin_name_col].strip()
                used_colspan_add = False
                if raw_pin_num in _DASH_VALUES:
                    continue

                # Handle horizontally merged cells (colspan=2, e.g., TI VDD/VSS/VCORE/NRST
                # spanning PIN NAME + ANALOG where pdfplumber puts centered text in col+1)
                if not raw_pin_name:
                    adj_idx = pin_name_col + 1
                    if adj_idx < len(row) and adj_idx != pin_num_col:
                        cand = row[adj_idx].strip()
                        if cand and cand not in _DASH_VALUES and len(cand) <= 28 and "/" not in cand:
                            raw_pin_name = cand
                            if adj_idx == add_func_col:
                                used_colspan_add = True

                if raw_pin_name in _DASH_VALUES:
                    continue

                pin_name, name_notes = clean_pin_field(raw_pin_name)
                if not pin_name:
                    continue

                raw_type = row[pin_type_col] if (pin_type_col is not None and pin_type_col < len(row)) else ""
                raw_io = row[io_struct_col] if (io_struct_col is not None and io_struct_col < len(row)) else ""
                raw_af = row[inline_af_col] if (inline_af_col is not None and inline_af_col < len(row)) else ""
                raw_add = (
                    ""
                    if used_colspan_add
                    else (row[add_func_col] if (add_func_col is not None and add_func_col < len(row)) else "")
                )
                raw_note = row[notes_col] if (notes_col is not None and notes_col < len(row)) else ""

                io_clean, io_notes = clean_pin_field(raw_io)
                note_clean, extra_notes = clean_pin_field(raw_note)
                all_notes = [n for n in [note_clean, *name_notes, *io_notes, *extra_notes] if n]

                afs = _parse_inline_af_string(raw_af) if raw_af else []
                add_funcs = (
                    [tok.strip() for tok in re.split(r"[,/]+", raw_add) if tok.strip() and tok.strip() not in _DASH_VALUES]
                    if raw_add
                    else []
                )
                pin_type = infer_pin_type(raw_type, pin_name)

                # M3-04: Expand multi-pin / range cells ('12, 24, 36', 'A1-A4') into independent pins
                for pin_num in expand_pin_numbers(raw_pin_num):
                    extracted.append(
                        ComponentPin(
                            pin_number=pin_num,
                            pin_name=pin_name,
                            pin_type=pin_type,
                            io_structure=None if io_clean in _DASH_VALUES else io_clean,
                            alternate_functions=list(afs),
                            additional_functions=list(add_funcs),
                            notes="; ".join(all_notes) if all_notes else None,
                            source_pages=[tbl.page_number],
                        )
                    )

    return deduplicate_chunk_items(
        extracted,
        key_fn=lambda p: normalize_pin_key(p.pin_number),
    )


def extract_af_matrix_deterministic(
    af_table_results: list[TableParseResult],
) -> dict[str, tuple[list[AlternateFunction], set[int]]]:
    """M3-03: Parse standalone AF Matrix tables (e.g. ST Table 13..17 Port A..F AF0..AF15)."""
    af_by_pin: dict[str, tuple[list[AlternateFunction], set[int]]] = {}

    for tbl in af_table_results:
        candidate_grids = tbl.tables if tbl.tables else ([tbl.raw_rows] if tbl.raw_rows else [])
        for grid in candidate_grids:
            if len(grid) < 2:
                continue
            headers, data_rows = flatten_table_headers(grid)
            if not headers:
                continue

            af_cols: list[tuple[int, str]] = []
            pin_name_col: int | None = None
            for idx, hdr in enumerate(headers):
                m = _AF_HEADER_RE.match(hdr.strip())
                if m:
                    af_cols.append((idx, f"AF{m.group(1)}"))
                elif pin_name_col is None and any(k in hdr.lower() for k in ("pin", "port", "name")):
                    pin_name_col = idx

            if not af_cols:
                continue
            if pin_name_col is None:
                pin_name_col = 0

            for row in data_rows:
                if pin_name_col >= len(row):
                    continue
                pin_key = clean_pin_field(row[pin_name_col])[0].upper()
                if not pin_key or pin_key in _DASH_VALUES:
                    continue

                entry_afs, entry_pages = af_by_pin.setdefault(pin_key, ([], set()))
                entry_pages.add(tbl.page_number)
                for col_idx, af_idx in af_cols:
                    if col_idx >= len(row):
                        continue
                    cell = row[col_idx].strip()
                    if cell in _DASH_VALUES:
                        continue
                    for fn in re.split(r"[\n,/]+", cell):
                        fn_clean = fn.strip()
                        if fn_clean and fn_clean not in _DASH_VALUES:
                            entry_afs.append(
                                AlternateFunction(
                                    af_index=af_idx,
                                    function_name=fn_clean,
                                    peripheral_group=_infer_peripheral_group(fn_clean),
                                )
                            )
    return af_by_pin


def join_af_matrix(
    pins: list[ComponentPin],
    af_map: dict[str, tuple[list[AlternateFunction], set[int]]],
) -> list[ComponentPin]:
    """M3-03: Deterministic Left Join of AF Matrix onto ComponentPin by normalized base pin_name."""
    if not af_map:
        return pins

    joined: list[ComponentPin] = []
    for pin in pins:
        copy = pin.model_copy(deep=True)
        # Match full name ('PA0') or base prefix before '-'/'/' ('PA0-WKUP' -> 'PA0')
        upper_name = copy.pin_name.upper().strip()
        base_name = re.split(r"[-/\s(]+", upper_name)[0]
        match = af_map.get(upper_name) or af_map.get(base_name)
        if match is not None:
            new_afs, af_pages = match
            existing_keys = {(af.af_index, af.function_name) for af in copy.alternate_functions}
            for af in new_afs:
                if (af.af_index, af.function_name) not in existing_keys:
                    copy.alternate_functions.append(af)
                    existing_keys.add((af.af_index, af.function_name))
            copy.source_pages = sorted(set(copy.source_pages) | af_pages)
        joined.append(copy)
    return joined


def match_diagram_pages_for_package(
    pdf_path: Path,
    diagram_pages: list[int],
    *,
    target_package: str,
    password: str | None = None,
) -> list[tuple[int, PackageFamily]]:
    """M3-01: Match requested target_package against each diagram page's caption/text."""
    if not diagram_pages:
        return []

    target_family, target_count = parse_package_spec(target_package)
    norm_target = _normalize_pkg_token(target_package)

    reader = PdfReader(str(pdf_path))
    if reader.is_encrypted:
        reader.decrypt(password if password is not None else "")

    scored: list[tuple[int, int, PackageFamily]] = []
    for pg in diagram_pages:
        if pg < 1 or pg > len(reader.pages):
            continue
        text = reader.pages[pg - 1].extract_text() or ""
        norm_text = _normalize_pkg_token(text)

        score = 0
        if norm_target and norm_target in norm_text:
            score += 10
        elif (
            target_count is not None
            and target_family != PackageFamily.OTHER
            and re.search(rf"\b{target_count}\b", text)
            and target_family.value.lower() in text.lower()
        ):
            score += 6

        # Prefer pages with explicit Figure/Top view/Pinout/Ballout captions
        if re.search(r"\b(?:top\s+view|bottom\s+view|pinout|ballout|pin\s+layout|ball\s+map)\b", text, re.I):
            score += 2

        scored.append((score, pg, target_family))

    # Return only strong matches if any matched the target package explicitly; otherwise all ranked
    strong = [(pg, fam) for sc, pg, fam in scored if sc >= 6]
    if strong:
        return strong
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [(pg, fam) for _sc, pg, fam in scored]


def extract_visual_track(
    pdf_path: Path,
    matched_diagrams: list[tuple[int, PackageFamily]],
    pages_by_num: dict[int, PagePreflightInfo],
    *,
    target_package: str,
    vector_parser: VectorGeometryParser | None = None,
    renderer: VisualRenderer | None = None,
    provider: BaseLLMProvider | None = None,
    use_quadrant_tiler: bool = True,
    password: str | None = None,
) -> tuple[list[VisualPinEntry], list[LLMGenerationMeta]]:
    """M3-06 + v0.3: Track B1 (0-LLM VectorGeometry) -> Track B3 (QuadrantTiler + Local VLM)."""
    v_parser = vector_parser or VectorGeometryParser()
    vis_renderer = renderer or VisualRenderer()
    metas: list[LLMGenerationMeta] = []

    best_entries: list[VisualPinEntry] = []
    best_conf = -1.0

    for pg, family in matched_diagrams:
        page_info = pages_by_num.get(pg)
        if page_info is None:
            continue

        # Tier B1: Zero-LLM programmatic vector geometry parser
        dres = v_parser.parse_diagram_page(
            pdf_path,
            page_info,
            package_family=family,
            password=password,
        )
        if dres.entries and dres.geometry_confidence >= 0.60:
            entries = [
                VisualPinEntry(
                    pin_number=e.pin_number,
                    pin_name=e.pin_name,
                    source_page=e.source_page,
                )
                for e in dres.entries
            ]
            if dres.geometry_confidence > best_conf:
                best_conf = dres.geometry_confidence
                best_entries = entries
            continue

        # Tier B3: Escalate to local Ollama VLM ONLY when B1 fails/low-confidence AND provider given.
        # Uses OOM-safe QuadrantTiler (200 DPI tiles) so small local VLMs stay inside 4096 context.
        if provider is not None:
            tile_images: list[tuple[str, bytes]] = []
            page_w_pts = page_info.geometry.crop_box[2] - page_info.geometry.crop_box[0]
            if use_quadrant_tiler and page_w_pts >= 400.0:
                tiler = QuadrantTiler(rows=2, cols=2, overlap_ratio=0.10)
                for tile in tiler.render_tiles(pdf_path, page_info, dpi=200.0, password=password):
                    tile_images.append((f"quadrant ({tile.row},{tile.col})", tile.png_bytes))
            else:
                png_bytes, _ = vis_renderer.render_page(
                    pdf_path, page_info, dpi=120.0, password=password
                )
                tile_images.append(("full page", png_bytes))

            merged_by_pin: dict[str, VisualPinEntry] = {}
            for region_label, img_bytes in tile_images:
                instruction = (
                    f"Extract ONLY the pin numbers and pin names visibly printed for package "
                    f"'{target_package}' in this {region_label} of PDF page {pg}. "
                    "For QFP/QFN/SOIC/DIP read counter-clockwise from Pin 1; for BGA read A..Z, 1..N. "
                    f"Set source_page={pg} for every entry. Never invent pins not visible in this crop."
                )
                resp, meta = provider.generate_structured(
                    system_prompt="You are a precision semiconductor IC package diagram reader.",
                    user_data=f"Target package: {target_package}, PDF page: {pg}, Region: {region_label}",
                    task_instruction=instruction,
                    response_model=VisualPinListResponse,
                    images=[img_bytes],
                )
                metas.append(meta)
                for entry in resp.entries:
                    p_key = entry.pin_number.strip().upper()
                    if p_key and p_key not in merged_by_pin:
                        merged_by_pin[p_key] = entry
            if merged_by_pin:
                best_entries = list(merged_by_pin.values())
                break

    return (best_entries, metas)


def extract_pinout_llm_fallback(
    *,
    provider: BaseLLMProvider,
    windows: list[ChunkWindow],
    page_markdowns: dict[int, str],
    target_package: str,
    page_images: dict[int, bytes] | None = None,
) -> tuple[list[ComponentPin], list[LLMGenerationMeta]]:
    """Fallback Stage 3.2 chunked LLM extraction when deterministic table extraction yields 0 pins."""
    all_pins: list[ComponentPin] = []
    metas: list[LLMGenerationMeta] = []

    for window in windows:
        instruction = (
            f"Extract all pins for package '{target_package}' ONLY from TARGET EMIT PAGES "
            f"{window.emit_pages}. Skip rows where '{target_package}' has '-' or is empty. "
            "Expand grouped pin lists (e.g. '12, 24') into separate ComponentPin objects. "
            "Every pin MUST include accurate source_pages."
        )
        parsed, meta = run_llm_chunk_extraction(
            provider=provider,
            window=window,
            page_markdowns=page_markdowns,
            system_prompt="You are a zero-hallucination semiconductor datasheet pinout extractor.",
            task_instruction=instruction,
            response_model=PinChunkResponse,
            profile_id="datasheet.pinout",
            profile_version="0.1.0",
            mapping_hash=f"pkg:{target_package}",
            page_images=page_images,
        )
        all_pins.extend(parsed.pins)
        if meta is not None:
            metas.append(meta)

    deduped = deduplicate_chunk_items(
        all_pins,
        key_fn=lambda p: normalize_pin_key(p.pin_number),
    )
    return (deduped, metas)
