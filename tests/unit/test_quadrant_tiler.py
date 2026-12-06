"""Unit tests for v0.2 OOM-safe QuadrantTiler (PDFium viewport cropping + NormBBox projection)."""

from __future__ import annotations

from pathlib import Path

from specsmith.core.preflight import run_preflight
from specsmith.core.schemas import NormBBox
from specsmith.parsers.visual_renderer import QuadrantTiler
from tests.fixtures.pdf_factory import build_mcu_datasheet_pdf


def test_quadrant_tiler_computes_overlapping_grid_and_projects_bboxes() -> None:
    tiler = QuadrantTiler(rows=2, cols=2, overlap_ratio=0.10)
    tiles = tiler.compute_tile_bboxes()
    assert len(tiles) == 4

    # Top-left tile starts at (0, 0) and extends past 0.5 by overlap (0.5 * 0.10 = 0.05)
    r0, c0, tl = tiles[0]
    assert (r0, c0) == (0, 0)
    assert tl.x0 == 0.0 and tl.y0 == 0.0
    assert abs(tl.x1 - 0.55) < 1e-4
    assert abs(tl.y1 - 0.55) < 1e-4

    # Bottom-right tile reaches (1.0, 1.0)
    r3, c3, br = tiles[-1]
    assert (r3, c3) == (1, 1)
    assert abs(br.x0 - 0.45) < 1e-4
    assert abs(br.y0 - 0.45) < 1e-4
    assert br.x1 == 1.0 and br.y1 == 1.0

    # Project a full tile-local box [0..1, 0..1] back to page space -> equals br
    local_box = NormBBox(x0=0.0, y0=0.0, x1=1.0, y1=1.0)
    projected = tiler.project_tile_bbox_to_page(br, local_box)
    assert abs(projected.x0 - br.x0) < 1e-4
    assert abs(projected.y0 - br.y0) < 1e-4
    assert abs(projected.x1 - 1.0) < 1e-4
    assert abs(projected.y1 - 1.0) < 1e-4


def test_quadrant_tiler_renders_viewport_cropped_pngs(tmp_path: Path) -> None:
    pdf = build_mcu_datasheet_pdf(tmp_path / "mcu.pdf")
    pf = run_preflight(pdf)
    tiler = QuadrantTiler(rows=2, cols=2, overlap_ratio=0.08)
    artifacts = tiler.render_tiles(pdf, pf.pages[5], dpi=120.0)
    assert len(artifacts) == 4
    for tile in artifacts:
        assert tile.page_number == 6
        assert tile.png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
        assert tile.width_px > 0 and tile.height_px > 0
        assert tile.dpi == 120.0
