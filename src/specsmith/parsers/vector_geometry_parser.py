"""Track B1: Pure-Python Zero-LLM Programmatic Vector Diagram Parser (QFP/QFN/SOIC/DIP & BGA)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pdfplumber

from specsmith.core.geometry import pdfplumber_to_norm_bbox
from specsmith.core.schemas import PagePreflightInfo
from specsmith.parsers.base import (
    BaseVisualDiagramParser,
    DiagramParseResult,
    DiagramPinCandidate,
)
from specsmith.profiles.datasheet_pinout.rules import (
    LINEAR_FAMILIES,
    MATRIX_FAMILIES,
    validate_bga_row_letters,
)
from specsmith.profiles.datasheet_pinout.schemas import PackageFamily

_NUMERIC_PIN_RE = re.compile(r"^\d{1,4}$")
_ROW_AXIS_RE = re.compile(r"^[A-Z]{1,2}$")
_TITLE_NOISE_RE = re.compile(
    r"(?:^(?:top|bottom|view|figure|fig\.?|pinout|pin\s*layout|ball|map|layout|lqfp|qfn|bga|wlcsp|soic|package|table|refer)\b|"
    r"pin\s*layout|top\s*view|bottom\s*view|pin\s*configuration)",
    re.IGNORECASE,
)


_PROSE_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "must",
        "should", "be", "to", "is", "are", "of", "in", "on", "by", "or",
        "when", "connect", "connected", "pin", "pins", "table", "figure",
        "view", "note", "notes", "reference", "voltage", "supply", "register",
        "capacitor", "function", "descriptions", "configuration", "output",
        "input", "serial", "clock", "shift", "bit", "bus", "side",
    }
)


def _looks_like_prose_label(pin_name: str) -> bool:
    """Return True if a candidate diagram pin name looks like English sentence prose."""
    tokens = [t.strip(".,;:()") for t in pin_name.split() if t.strip(".,;:()")]
    if not tokens:
        return True
    if len(tokens) >= 4:
        return True
    for tok in tokens:
        low = tok.lower()
        if low in _PROSE_STOPWORDS:
            return True
        if len(tok) >= 3 and tok.islower() and tok.isalpha():
            return True
    return False


def _cluster_1d(values: list[float], tolerance: float) -> list[float]:
    """Cluster 1D coordinates into sorted group centers."""
    if not values:
        return []
    ordered = sorted(values)
    clusters: list[list[float]] = [[ordered[0]]]
    for val in ordered[1:]:
        if abs(val - clusters[-1][-1]) <= tolerance:
            clusters[-1].append(val)
        else:
            clusters.append([val])
    return [sum(grp) / len(grp) for grp in clusters]


def _nearest_index(value: float, centers: list[float], tolerance: float) -> int | None:
    best_idx: int | None = None
    best_dist = tolerance
    for idx, center in enumerate(centers):
        dist = abs(value - center)
        if dist <= best_dist:
            best_dist = dist
            best_idx = idx
    return best_idx


def _find_ic_body_rect(
    rects: list[dict[str, Any]],
    curves: list[dict[str, Any]],
    lines: list[dict[str, Any]],
    page_width: float,
    page_height: float,
) -> dict[str, Any] | None:
    """Locate the central IC package body from rects, closed chamfered curves (ST), or 4 lines (TI)."""
    candidates: list[tuple[float, dict[str, Any]]] = []

    def _consider(box: dict[str, Any]) -> None:
        w = float(box.get("width", float(box.get("x1", 0.0)) - float(box.get("x0", 0.0))))
        h = float(box.get("height", float(box.get("bottom", 0.0)) - float(box.get("top", 0.0))))
        if w <= 0 or h <= 0:
            return
        w_ratio = w / page_width
        h_ratio = h / page_height
        aspect = max(w / h, h / w)
        # IC package bodies: allow compact SOIC-8/MSOP-10/SOT-23 (>= 28pt & >= 4% of page) up to 78%
        if w >= 28.0 and h >= 28.0 and 0.04 <= w_ratio <= 0.78 and 0.04 <= h_ratio <= 0.78 and aspect <= 3.0:
            candidates.append(
                (
                    w * h,
                    {
                        "x0": float(box["x0"]),
                        "x1": float(box["x1"]),
                        "top": float(box["top"]),
                        "bottom": float(box["bottom"]),
                        "width": w,
                        "height": h,
                    },
                )
            )

    for rect in rects:
        _consider(rect)
    for curve in curves:
        _consider(curve)

    # Fallback: reconstruct box from orthogonal long horizontal + vertical lines (TI-style diagrams)
    if not candidates and len(lines) >= 4:
        h_lines = [
            ln
            for ln in lines
            if abs(float(ln["top"]) - float(ln["bottom"])) <= 2.0
            and abs(float(ln["x1"]) - float(ln["x0"])) >= max(28.0, page_width * 0.04)
        ]
        v_lines = [
            ln
            for ln in lines
            if abs(float(ln["x1"]) - float(ln["x0"])) <= 2.0
            and abs(float(ln["bottom"]) - float(ln["top"])) >= max(28.0, page_height * 0.04)
        ]
        for h1 in h_lines:
            for h2 in h_lines:
                if float(h2["top"]) <= float(h1["top"]) + max(28.0, page_height * 0.04):
                    continue
                if abs(float(h1["x0"]) - float(h2["x0"])) > 6.0 or abs(float(h1["x1"]) - float(h2["x1"])) > 6.0:
                    continue
                x0 = min(float(h1["x0"]), float(h2["x0"]))
                x1 = max(float(h1["x1"]), float(h2["x1"]))
                top = float(h1["top"])
                bottom = float(h2["bottom"])
                has_left = any(
                    abs(float(v["x0"]) - x0) <= 6.0
                    and float(v["top"]) <= top + 8.0
                    and float(v["bottom"]) >= bottom - 8.0
                    for v in v_lines
                )
                has_right = any(
                    abs(float(v["x0"]) - x1) <= 6.0
                    and float(v["top"]) <= top + 8.0
                    and float(v["bottom"]) >= bottom - 8.0
                    for v in v_lines
                )
                if has_left and has_right:
                    _consider({"x0": x0, "x1": x1, "top": top, "bottom": bottom})

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _parse_linear_perimeter(
    words: list[dict[str, Any]],
    body: dict[str, Any],
    page_info: PagePreflightInfo,
    package_family: PackageFamily,
) -> DiagramParseResult:
    """Parse QFP/QFN/SOIC/DIP pinout diagrams geometrically around the IC body rectangle."""
    bx0 = float(body["x0"])
    bx1 = float(body["x1"])
    btop = float(body["top"])
    bbot = float(body["bottom"])
    bw = bx1 - bx0
    bh = bbot - btop
    margin_x = max(bw * 0.9, 140.0)
    margin_y = max(bh * 0.9, 140.0)
    edge_pad = 22.0

    # Partition words into the 4 outer edges around the IC rectangle
    left_words: list[dict[str, Any]] = []
    right_words: list[dict[str, Any]] = []
    bottom_words: list[dict[str, Any]] = []
    top_words: list[dict[str, Any]] = []

    for w in words:
        text = str(w.get("text", "")).strip()
        if not text or len(text) > 32 or _TITLE_NOISE_RE.search(text):
            continue
        cx = (float(w["x0"]) + float(w["x1"])) / 2.0
        cy = (float(w["top"]) + float(w["bottom"])) / 2.0

        if (bx0 - margin_x) <= cx <= (bx0 + edge_pad) and (btop - edge_pad) <= cy <= (bbot + edge_pad):
            left_words.append(w)
        elif (bx1 - edge_pad) <= cx <= (bx1 + margin_x) and (btop - edge_pad) <= cy <= (bbot + edge_pad):
            right_words.append(w)
        elif (bx0 - edge_pad) <= cx <= (bx1 + edge_pad) and (bbot - edge_pad) <= cy <= (bbot + margin_y):
            bottom_words.append(w)
        elif (bx0 - edge_pad) <= cx <= (bx1 + edge_pad) and (btop - margin_y) <= cy <= (btop + edge_pad):
            top_words.append(w)

    def _extract_edge_slots(
        edge_words: list[dict[str, Any]],
        *,
        axis: str,
        reverse: bool,
    ) -> list[tuple[str | None, str, tuple[float, float, float, float]]]:
        if not edge_words:
            return []
        coords = [
            ((float(w["top"]) + float(w["bottom"])) / 2.0)
            if axis == "y"
            else ((float(w["x0"]) + float(w["x1"])) / 2.0)
            for w in edge_words
        ]
        # Adaptive slot tolerance: dense top/bottom edges (narrow rotated glyphs) need tighter clustering
        spans = [
            (float(w["bottom"]) - float(w["top"]))
            if axis == "y"
            else (float(w["x1"]) - float(w["x0"]))
            for w in edge_words
        ]
        median_span = sorted(spans)[len(spans) // 2] if spans else 8.0
        slot_tol = max(2.5, min(6.0, median_span * 0.48))
        centers = _cluster_1d(coords, tolerance=slot_tol)
        if reverse:
            centers.reverse()

        slots: list[tuple[str | None, str, tuple[float, float, float, float]]] = []
        for center in centers:
            group = [
                w
                for w, c in zip(edge_words, coords, strict=True)
                if abs(c - center) <= slot_tol
            ]
            if not group:
                continue
            pin_num: str | None = None
            name_tokens: list[str] = []
            for tok in sorted(group, key=lambda item: float(item["x0"])):
                t = str(tok["text"]).strip()
                if pin_num is None and (
                    (_NUMERIC_PIN_RE.fullmatch(t) and int(t) >= 1) or t.upper() == "EP"
                ):
                    pin_num = t.upper()
                else:
                    name_tokens.append(t)
            if not name_tokens:
                continue
            bbox = (
                min(float(g["x0"]) for g in group),
                min(float(g["top"]) for g in group),
                max(float(g["x1"]) for g in group),
                max(float(g["bottom"]) for g in group),
            )
            slots.append((pin_num, " ".join(name_tokens), bbox))
        return slots

    # Standard JEDEC counter-clockwise order: Left (top->bottom), Bottom (L->R), Right (B->T), Top (R->L)
    ordered_slots = (
        _extract_edge_slots(left_words, axis="y", reverse=False)
        + _extract_edge_slots(bottom_words, axis="x", reverse=False)
        + _extract_edge_slots(right_words, axis="y", reverse=True)
        + _extract_edge_slots(top_words, axis="x", reverse=True)
    )

    # If the diagram uses explicit printed pin numbers on >= 50% of slots, drop unnumbered stray captions!
    explicit_slots = [s for s in ordered_slots if s[0] is not None]
    use_explicit_only = len(explicit_slots) >= max(4, len(ordered_slots) // 2)

    entries: list[DiagramPinCandidate] = []
    explicit_count = 0
    for idx, (pin_num, pin_name, raw_bbox) in enumerate(ordered_slots, start=1):
        if use_explicit_only and pin_num is None:
            continue
        if pin_num is not None:
            explicit_count += 1
            resolved_num = pin_num
        else:
            resolved_num = str(idx)
        entries.append(
            DiagramPinCandidate(
                pin_number=resolved_num,
                pin_name=pin_name,
                source_page=page_info.page_number,
                bbox=pdfplumber_to_norm_bbox(raw_bbox, page_info.geometry),
            )
        )

    if not entries:
        return DiagramParseResult(
            page_number=page_info.page_number,
            parser_id="vector_geometry",
            package_family=package_family,
            entries=[],
            geometry_confidence=0.0,
            method="linear_perimeter",
            notes=["IC body rectangle found, but no perimeter pin labels matched."],
        )

    # Guard against mistaking a table/text box border for an IC package body:
    # real IC pin labels are concise uppercase symbols, not English sentence prose.
    prose_hits = sum(1 for e in entries if _looks_like_prose_label(e.pin_name))
    if (prose_hits / len(entries)) > 0.25:
        return DiagramParseResult(
            page_number=page_info.page_number,
            parser_id="vector_geometry",
            package_family=package_family,
            entries=[],
            geometry_confidence=0.0,
            method="linear_perimeter",
            notes=[
                f"Rejected non-diagram rectangle: {prose_hits}/{len(entries)} extracted labels "
                "matched English prose rather than IC pin symbols."
            ],
        )

    explicit_ratio = explicit_count / len(entries)
    confidence = round(0.75 + (0.25 * explicit_ratio), 4)
    return DiagramParseResult(
        page_number=page_info.page_number,
        parser_id="vector_geometry",
        package_family=package_family,
        entries=entries,
        geometry_confidence=confidence,
        method="linear_perimeter",
    )


def _parse_bga_matrix(
    words: list[dict[str, Any]],
    page_info: PagePreflightInfo,
    package_family: PackageFamily,
) -> DiagramParseResult:
    """Parse BGA / WLCSP 2D matrix diagrams by detecting JEDEC row headers and numeric column headers."""
    filtered = [
        w for w in words if str(w.get("text", "")).strip() and not _TITLE_NOISE_RE.match(str(w.get("text", "")).strip())
    ]
    if not filtered:
        return DiagramParseResult(
            page_number=page_info.page_number,
            parser_id="vector_geometry",
            package_family=package_family,
            entries=[],
            geometry_confidence=0.0,
            method="bga_matrix",
            notes=["No candidate words found on BGA diagram page."],
        )

    x_centers = _cluster_1d(
        [(float(w["x0"]) + float(w["x1"])) / 2.0 for w in filtered], tolerance=10.0
    )
    y_centers = _cluster_1d(
        [(float(w["top"]) + float(w["bottom"])) / 2.0 for w in filtered], tolerance=8.0
    )

    # Map words onto (row_idx, col_idx)
    grid: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for w in filtered:
        cx = (float(w["x0"]) + float(w["x1"])) / 2.0
        cy = (float(w["top"]) + float(w["bottom"])) / 2.0
        col_i = _nearest_index(cx, x_centers, tolerance=10.0)
        row_i = _nearest_index(cy, y_centers, tolerance=8.0)
        if col_i is not None and row_i is not None:
            grid.setdefault((row_i, col_i), []).append(w)

    # Detect numeric column header row (row with the most pure positive integer labels)
    best_col_header_row: int | None = None
    best_col_headers: dict[int, int] = {}
    for r_i in range(len(y_centers)):
        row_cols: dict[int, int] = {}
        for c_i in range(len(x_centers)):
            cell_words = grid.get((r_i, c_i))
            if not cell_words or len(cell_words) != 1:
                continue
            txt = str(cell_words[0]["text"]).strip()
            if txt.isdigit() and int(txt) >= 1:
                row_cols[c_i] = int(txt)
        if len(row_cols) >= 2 and len(row_cols) > len(best_col_headers):
            best_col_headers = row_cols
            best_col_header_row = r_i

    # Detect JEDEC row header column (column with the most valid JEDEC row letter labels)
    best_row_header_col: int | None = None
    best_row_headers: dict[int, str] = {}
    for c_i in range(len(x_centers)):
        col_rows: dict[int, str] = {}
        for r_i in range(len(y_centers)):
            if r_i == best_col_header_row:
                continue
            cell_words = grid.get((r_i, c_i))
            if not cell_words or len(cell_words) != 1:
                continue
            txt = str(cell_words[0]["text"]).strip().upper()
            if _ROW_AXIS_RE.fullmatch(txt):
                ok, _ = validate_bga_row_letters(txt)
                if ok:
                    col_rows[r_i] = txt
        if len(col_rows) >= 2 and len(col_rows) > len(best_row_headers):
            best_row_headers = col_rows
            best_row_header_col = c_i

    if best_col_header_row is None or best_row_header_col is None:
        return DiagramParseResult(
            page_number=page_info.page_number,
            parser_id="vector_geometry",
            package_family=package_family,
            entries=[],
            geometry_confidence=0.0,
            method="bga_matrix",
            notes=["Could not locate both JEDEC row axis and numeric column axis."],
        )

    entries: list[DiagramPinCandidate] = []
    for r_i, row_label in sorted(best_row_headers.items()):
        for c_i, col_num in sorted(best_col_headers.items()):
            if r_i == best_col_header_row or c_i == best_row_header_col:
                continue
            cell_words = grid.get((r_i, c_i))
            if not cell_words:
                continue
            cell_words_sorted = sorted(cell_words, key=lambda w: float(w["x0"]))
            pin_name = " ".join(str(w["text"]).strip() for w in cell_words_sorted)
            raw_bbox = (
                min(float(w["x0"]) for w in cell_words_sorted),
                min(float(w["top"]) for w in cell_words_sorted),
                max(float(w["x1"]) for w in cell_words_sorted),
                max(float(w["bottom"]) for w in cell_words_sorted),
            )
            entries.append(
                DiagramPinCandidate(
                    pin_number=f"{row_label}{col_num}",
                    pin_name=pin_name,
                    source_page=page_info.page_number,
                    bbox=pdfplumber_to_norm_bbox(raw_bbox, page_info.geometry),
                )
            )

    expected_max_cells = len(best_row_headers) * len(best_col_headers)
    fill_ratio = (len(entries) / expected_max_cells) if expected_max_cells > 0 else 0.0
    confidence = round(min(1.0, 0.70 + 0.30 * min(1.0, fill_ratio * 1.3)), 4) if entries else 0.0

    return DiagramParseResult(
        page_number=page_info.page_number,
        parser_id="vector_geometry",
        package_family=package_family,
        entries=entries,
        geometry_confidence=confidence,
        method="bga_matrix",
    )


class VectorGeometryParser(BaseVisualDiagramParser):
    """Pure-Python Track B1 parser reading vector graphics + (x, y) text with 0 LLM / 0 OCR."""

    parser_id = "vector_geometry"
    parser_version = "0.3.2"

    def parse_diagram_page(
        self,
        pdf_path: Path,
        page_info: PagePreflightInfo,
        *,
        package_family: PackageFamily,
        password: str | None = None,
    ) -> DiagramParseResult:
        if page_info.forbid_text_only_trust:
            return DiagramParseResult(
                page_number=page_info.page_number,
                parser_id=self.parser_id,
                package_family=package_family,
                entries=[],
                geometry_confidence=0.0,
                method="skipped_non_vector",
                notes=[
                    f"Page {page_info.page_number} flagged forbid_text_only_trust "
                    f"(typology={page_info.typology.value}); escalate to Track B2/B3."
                ],
            )

        plumber_pw = password if password is not None else ""
        with pdfplumber.open(str(pdf_path), password=plumber_pw) as doc:
            page = doc.pages[page_info.page_number - 1]
            try:
                words = page.extract_words(
                    keep_blank_chars=False,
                    use_text_flow=False,
                    extra_attrs=["upright"],
                )
                # Fix 90-deg CCW vertical rotated words (e.g. top/bottom edges of QFP/QFN diagrams):
                # pdfplumber groups vertical chars top-to-bottom, reversing bottom-to-top CCW labels!
                rotated_words = [w for w in words if not bool(w.get("upright", True))]
                if rotated_words:
                    rot_chars = [c for c in page.chars if not bool(c.get("upright", True))]
                    for w in rotated_words:
                        wx0, wtop, wx1, wbot = float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"])
                        matching = [
                            c
                            for c in rot_chars
                            if float(c.get("x0", 0.0)) >= wx0 - 1.0
                            and float(c.get("x1", 0.0)) <= wx1 + 1.0
                            and float(c.get("top", 0.0)) >= wtop - 1.0
                            and float(c.get("bottom", 0.0)) <= wbot + 1.0
                        ]
                        # In PDF text matrix [a, b, c, d, e, f], b > 0 means 90-deg CCW (reads bottom-to-top)
                        ccw_votes = sum(
                            1 for c in matching if len(c.get("matrix", ())) >= 2 and float(c["matrix"][1]) > 0
                        )
                        if ccw_votes > len(matching) / 2:
                            w["text"] = str(w["text"])[::-1]

                rects = list(page.rects)
                curves = list(page.curves)
                lines = list(page.lines)
                page_w = float(page.width or 1.0)
                page_h = float(page.height or 1.0)
            finally:
                page.flush_cache()

        if package_family in MATRIX_FAMILIES:
            return _parse_bga_matrix(words, page_info, package_family)

        if package_family in LINEAR_FAMILIES:
            body = _find_ic_body_rect(rects, curves, lines, page_w, page_h)
            if body is None:
                return DiagramParseResult(
                    page_number=page_info.page_number,
                    parser_id=self.parser_id,
                    package_family=package_family,
                    entries=[],
                    geometry_confidence=0.0,
                    method="linear_perimeter",
                    notes=["No central IC body rectangle detected; escalate to Track B2/B3."],
                )
            return _parse_linear_perimeter(words, body, page_info, package_family)

        return DiagramParseResult(
            page_number=page_info.page_number,
            parser_id=self.parser_id,
            package_family=package_family,
            entries=[],
            geometry_confidence=0.0,
            method="unsupported_family",
            notes=[f"Unsupported package family '{package_family.value}' for vector geometry parser."],
        )
