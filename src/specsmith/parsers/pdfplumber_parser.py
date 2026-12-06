"""Default Track A lightweight parser using pdfplumber with telemetry, header propagation, and superscript cleaning."""

from __future__ import annotations

import re
import statistics
from pathlib import Path
from typing import Any

import pdfplumber

from specsmith.core.cache import SpecSmithCache, stage2_page_key
from specsmith.core.schemas import PagePreflightInfo, PageTelemetry
from specsmith.parsers.base import BaseTableParser, TableParseResult

_FOOTNOTE_LINE_RE = re.compile(r"^\s*(?:\(\d+\)|\d+\.|\*|†|Note\s*\d*:)\s+.+", re.IGNORECASE)
_HEADER_HINT_RE = re.compile(
    r"\b(?:pin|no\.?|name|symbol|mnemonic|terminal|signal|type|structure|function|description|"
    r"lqfp|qfn|lfcsp|bga|wlcsp|soic|msop|tssop|af0|af1|notes?|i/o|power|reset)\b",
    re.IGNORECASE,
)
_MIN_VISIBLE_FONT_SIZE = 1.5
_MAX_HEADER_GAP_PAGES = 2


def _strip_superscript_markers(chars: list[dict[str, Any]]) -> str:
    """Reconstruct cell text with proper word spacing, 90-deg rotated header reading, and superscript stripping.

    - Handles 90-deg CCW rotated vertical table headers (bottom-to-top reading order, e.g. STM32 `LQFP64`).
    - Restores spaces between adjacent words based on glyph gap (`curr.x0 - prev.x1`).
    - Strips leading and trailing elevated smaller-font superscript footnote markers (`VDD¹` -> `VDD`).
    """
    if not chars:
        return ""

    non_ws = [c for c in chars if str(c.get("text", "")).strip()]
    if not non_ws:
        return ""
    sizes = [float(c.get("size", 10.0)) for c in non_ws]
    median_size = statistics.median(sizes)

    rotated_count = sum(1 for c in non_ws if not bool(c.get("upright", True)))
    is_vertical_rotated = rotated_count > (len(non_ws) * 0.5)

    if is_vertical_rotated:
        # 90-deg CCW vertical text reads bottom-to-top (-top) within each X column
        sorted_chars = sorted(
            non_ws,
            key=lambda c: (round(float(c.get("x0", 0.0)) / max(3.0, median_size * 0.5)), -float(c.get("top", 0.0))),
        )
        out: list[str] = []
        prev_ch: dict[str, Any] | None = None
        for ch in sorted_chars:
            text = str(ch.get("text", ""))
            if prev_ch is not None:
                same_col = abs(float(ch.get("x0", 0.0)) - float(prev_ch.get("x0", 0.0))) <= median_size * 0.6
                # Going bottom-to-top: gap is prev.top - curr.bottom
                v_gap = float(prev_ch.get("top", 0.0)) - float(ch.get("bottom", 0.0))
                if not same_col or v_gap > max(1.2, median_size * 0.25):
                    out.append(" ")
            out.append(text)
            prev_ch = ch
        return re.sub(r"\s+", " ", "".join(out)).strip()

    # Horizontal text: sort by visual line (top) then left-to-right (x0)
    line_bucket = max(2.5, median_size * 0.45)
    sorted_chars = sorted(
        non_ws,
        key=lambda c: (round(float(c.get("top", 0.0)) / line_bucket), float(c.get("x0", 0.0))),
    )
    kept: list[str] = []
    prev_kept: dict[str, Any] | None = None
    for idx, ch in enumerate(sorted_chars):
        text = str(ch.get("text", ""))
        size = float(ch.get("size", median_size))
        is_footnote_glyph = text in ("*", "†", "‡", "-", ",") or text.isdigit()
        if is_footnote_glyph and size <= median_size * 0.78:
            curr_bottom = float(ch.get("bottom", 0.0))
            # Check either preceding or following neighbor for elevated superscript baseline
            neighbors: list[dict[str, Any]] = []
            if idx > 0:
                neighbors.append(sorted_chars[idx - 1])
            if idx + 1 < len(sorted_chars):
                neighbors.append(sorted_chars[idx + 1])
            if any(
                float(nb.get("size", median_size)) > median_size * 0.85
                and curr_bottom < float(nb.get("bottom", 0.0)) - (median_size * 0.14)
                for nb in neighbors
            ):
                continue

        if prev_kept is not None:
            same_line = abs(float(ch.get("top", 0.0)) - float(prev_kept.get("top", 0.0))) <= line_bucket
            h_gap = float(ch.get("x0", 0.0)) - float(prev_kept.get("x1", 0.0))
            if not same_line or h_gap > max(1.2, median_size * 0.22):
                kept.append(" ")
        kept.append(text)
        prev_kept = ch

    return re.sub(r"\s+", " ", "".join(kept)).strip()


def _clean_cell_text(raw: str | None) -> str:
    if not raw:
        return ""
    return re.sub(r"\s+", " ", raw).strip()


def _looks_like_header_row(row: list[str]) -> bool:
    non_empty = [c for c in row if c.strip()]
    if not non_empty:
        return False
    # If first cell is purely numeric or a BGA coord like A1, it is data, not a header
    first = non_empty[0].strip()
    if first.isdigit() or re.fullmatch(r"[A-Z]{1,2}\d+", first):
        return False
    hits = sum(1 for cell in non_empty if _HEADER_HINT_RE.search(cell))
    return hits >= 1


def _rows_to_markdown(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    col_count = max(len(r) for r in rows)
    normalized = [r + [""] * (col_count - len(r)) for r in rows]
    escaped = [[c.replace("|", "\\|") for c in r] for r in normalized]

    lines = [
        "| " + " | ".join(escaped[0]) + " |",
        "| " + " | ".join(["---"] * col_count) + " |",
    ]
    for data_row in escaped[1:]:
        lines.append("| " + " | ".join(data_row) + " |")
    return "\n".join(lines)


class PdfPlumberParser(BaseTableParser):
    """MIT-licensed pdfplumber parser with OOM-safe flush_cache, telemetry, and header propagation."""

    parser_id = "pdfplumber"
    parser_version = pdfplumber.__version__

    def __init__(self, *, cache: SpecSmithCache | None = None, pdf_sha256: str | None = None) -> None:
        self._cache = cache
        self._pdf_sha256 = pdf_sha256

    def parse_page(
        self,
        pdf_path: Path,
        page_info: PagePreflightInfo,
        *,
        prev_headers: list[str] | None = None,
        page_gap: int = 1,
        password: str | None = None,
    ) -> TableParseResult:
        cache_key: str | None = None
        if self._cache is not None and self._pdf_sha256 is not None and password is None:
            cache_key = stage2_page_key(
                pdf_sha256=self._pdf_sha256,
                page_number=page_info.page_number,
                track="table",
                parser_id=self.parser_id,
                parser_version=self.parser_version,
                dpi=int(page_info.geometry.render_dpi),
                parser_opts={
                    "prev_headers": prev_headers or [],
                    "page_gap": page_gap,
                },
            )
            cached = self._cache.get_model(cache_key, TableParseResult)
            if cached is not None:
                return cached

        plumber_pw = password if password is not None else ""
        with pdfplumber.open(str(pdf_path), password=plumber_pw) as doc:
            page = doc.pages[page_info.page_number - 1]
            try:
                all_chars = page.chars
                pb_x0, pb_top, pb_x1, pb_bottom = page.bbox

                # Filter out micro-font (<1.5pt) and out-of-page-bbox hidden prompt-injection chars
                visible_chars: list[dict[str, Any]] = []
                hidden_detected = page_info.has_suspicious_hidden_text
                for ch in all_chars:
                    size = float(ch.get("size", 10.0))
                    in_bbox = (
                        float(ch.get("x1", pb_x0)) >= pb_x0
                        and float(ch.get("x0", pb_x1)) <= pb_x1
                        and float(ch.get("bottom", pb_top)) >= pb_top
                        and float(ch.get("top", pb_bottom)) <= pb_bottom
                    )
                    if size < _MIN_VISIBLE_FONT_SIZE or not in_bbox:
                        hidden_detected = True
                        continue
                    visible_chars.append(ch)

                rotated_count = sum(1 for c in visible_chars if not bool(c.get("upright", True)))
                rotated_ratio = (rotated_count / len(visible_chars)) if visible_chars else 0.0

                # 3-Tier Table Strategy Cascade:
                # 1) Strict vector grid (lines/lines)
                # 2) Horizontal rules + text-aligned columns (TI/ADI/Diodes style)
                # 3) Fully borderless text-aligned grid (Sensirion/shaded tables, penalized confidence)
                filtered_page = page.filter(
                    lambda obj: obj.get("object_type") != "char"
                    or float(obj.get("size", 10.0)) >= _MIN_VISIBLE_FONT_SIZE
                )
                table_strategy_penalty = 0.0
                tables = filtered_page.find_tables()
                if not tables or sum(len(t.rows) for t in tables) < 2:
                    tables_h = filtered_page.find_tables(
                        {"vertical_strategy": "text", "horizontal_strategy": "lines"}
                    )
                    if tables_h and sum(len(t.rows) for t in tables_h) >= 2:
                        tables = tables_h
                        table_strategy_penalty = 0.05
                    else:
                        tables_t = filtered_page.find_tables(
                            {"vertical_strategy": "text", "horizontal_strategy": "text"}
                        )
                        if tables_t and sum(len(t.rows) for t in tables_t) >= 2:
                            # Guard against `text`-strategy hallucinating columns through pure prose
                            # (which slices words mid-word so col[i] ends with a letter and col[i+1] starts lowercase)
                            sliced_rows = 0
                            checked_rows = 0
                            for tbl_cand in tables_t:
                                for raw_r in tbl_cand.extract() or []:
                                    if len(raw_r) >= 2:
                                        checked_rows += 1
                                        for c_i in range(len(raw_r) - 1):
                                            left = (raw_r[c_i] or "").strip()
                                            right = (raw_r[c_i + 1] or "").strip()
                                            if (
                                                left
                                                and right
                                                and left[-1].isalpha()
                                                and right[0].islower()
                                            ):
                                                sliced_rows += 1
                                                break
                            if checked_rows > 0 and (sliced_rows / checked_rows) < 0.25:
                                tables = tables_t
                                table_strategy_penalty = 0.15
                all_rows: list[list[str]] = []
                per_table_rows: list[list[list[str]]] = []
                col_counts: list[int] = []
                lowest_table_bottom = 0.0

                for table in tables:
                    lowest_table_bottom = max(lowest_table_bottom, float(table.bbox[3]))
                    this_table: list[list[str]] = []
                    for row_cells in table.rows:
                        row_values: list[str] = []
                        for cell_bbox in row_cells.cells:
                            if cell_bbox is None:
                                row_values.append("")
                                continue
                            bx0, btop, bx1, bbottom = cell_bbox
                            cell_chars = [
                                c
                                for c in visible_chars
                                if float(c.get("x0", 0.0)) >= bx0 - 1.0
                                and float(c.get("x1", 0.0)) <= bx1 + 1.0
                                and float(c.get("top", 0.0)) >= btop - 1.0
                                and float(c.get("bottom", 0.0)) <= bbottom + 1.0
                            ]
                            cleaned = _strip_superscript_markers(cell_chars)
                            row_values.append(cleaned)
                        if any(val for val in row_values):
                            all_rows.append(row_values)
                            this_table.append(row_values)
                            col_counts.append(len(row_values))
                    if this_table:
                        per_table_rows.append(this_table)

                # Extract non-table prose (preserving line breaks) & bottom-region footnotes
                page_text = filtered_page.extract_text() or ""
                table_bboxes = [t.bbox for t in tables]
                if table_bboxes:
                    def _outside_tables(obj: dict[str, Any]) -> bool:
                        if obj.get("object_type") != "char":
                            return True
                        cx = (float(obj.get("x0", 0.0)) + float(obj.get("x1", 0.0))) / 2.0
                        cy = (float(obj.get("top", 0.0)) + float(obj.get("bottom", 0.0))) / 2.0
                        return not any(
                            bx0 - 1.0 <= cx <= bx1 + 1.0 and btop - 1.0 <= cy <= bbot + 1.0
                            for bx0, btop, bx1, bbot in table_bboxes
                        )

                    prose_text = filtered_page.filter(_outside_tables).extract_text() or ""
                else:
                    prose_text = page_text
                page_height = float(page.height or 1.0)
                footnotes: list[str] = []
                footnote_top = max(lowest_table_bottom, page_height * 0.72)
                if page_height > 0 and footnote_top < page_height:
                    bottom_crop = filtered_page.crop((pb_x0, footnote_top, pb_x1, pb_bottom))
                    bottom_text = bottom_crop.extract_text() or ""
                    for line in bottom_text.splitlines():
                        if _FOOTNOTE_LINE_RE.match(line):
                            footnotes.append(line.strip())
            finally:
                page.flush_cache()

        # Cross-page header propagation (allows interrupting diagram pages up to gap=2)
        detected_headers: list[str] = []
        inherited_headers = False
        if all_rows:
            if _looks_like_header_row(all_rows[0]):
                detected_headers = list(all_rows[0])
            elif (
                prev_headers
                and page_gap <= _MAX_HEADER_GAP_PAGES
                and len(prev_headers) == len(all_rows[0])
            ):
                all_rows.insert(0, list(prev_headers))
                if per_table_rows:
                    per_table_rows[0].insert(0, list(prev_headers))
                detected_headers = list(prev_headers)
                inherited_headers = True

        # Compute per-page quality telemetry
        total_cells = sum(len(r) for r in all_rows)
        empty_cells = sum(1 for r in all_rows for c in r if not c.strip())
        empty_ratio = (empty_cells / total_cells) if total_cells > 0 else 1.0
        col_variance = (
            statistics.pvariance(col_counts) if len(col_counts) >= 2 else 0.0
        )

        if all_rows:
            table_conf = max(
                0.0,
                min(
                    1.0,
                    1.0
                    - table_strategy_penalty
                    - (0.4 * empty_ratio)
                    - (0.3 * rotated_ratio)
                    - (0.1 * min(col_variance, 3.0)),
                ),
            )
        else:
            table_conf = 0.0

        require_visual_assist = (
            page_info.forbid_text_only_trust
            or table_conf < 0.70
            or rotated_ratio > 0.15
        )

        md_parts: list[str] = []
        prose_lines = [
            _clean_cell_text(ln) for ln in prose_text.splitlines() if _clean_cell_text(ln)
        ]
        if prose_lines:
            md_parts.append("\n".join(prose_lines))
        if all_rows:
            md_parts.append(_rows_to_markdown(all_rows))
        elif not prose_lines and page_text.strip():
            fallback_lines = [
                _clean_cell_text(ln) for ln in page_text.splitlines() if _clean_cell_text(ln)
            ]
            if fallback_lines:
                md_parts.append("\n".join(fallback_lines))

        if footnotes:
            md_parts.append("\n### Footnotes\n" + "\n".join(f"- {fn}" for fn in footnotes))

        telemetry = PageTelemetry(
            page_number=page_info.page_number,
            table_confidence=round(table_conf, 4),
            geometry_confidence=1.0,
            rotated_text_ratio=round(rotated_ratio, 4),
            empty_cell_ratio=round(empty_ratio, 4),
            column_variance=round(col_variance, 4),
            hidden_text_detected=hidden_detected,
            require_visual_assist=require_visual_assist,
        )

        result = TableParseResult(
            page_number=page_info.page_number,
            parser_id=self.parser_id,
            markdown="\n\n".join(md_parts),
            detected_headers=detected_headers,
            inherited_headers=inherited_headers,
            raw_rows=all_rows,
            tables=per_table_rows,
            footnotes=footnotes,
            telemetry=telemetry,
        )
        if self._cache is not None and cache_key is not None:
            self._cache.put_model(cache_key, result)
        return result
