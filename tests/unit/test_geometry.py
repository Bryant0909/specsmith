"""Unit tests for canonical NormBBox coordinate transforms and DPI OOM clamping."""

from __future__ import annotations

import pytest

from specsmith.core.geometry import (
    compute_clamped_dpi,
    norm_to_pixel_bbox,
    pdf_to_norm_bbox,
    pdfplumber_to_norm_bbox,
)
from specsmith.core.schemas import NormBBox, PageGeometry


def test_pdf_to_norm_bbox_rotation_0_and_shifted_cropbox() -> None:
    # Shifted CropBox: origin (100, 50), size 400 x 800
    geom = PageGeometry(
        page_number=1,
        media_box=(0.0, 0.0, 600.0, 900.0),
        crop_box=(100.0, 50.0, 500.0, 850.0),
        rotation=0,
    )
    # Box at PDF top-left quarter of CropBox: x in [100, 200], y in [650, 850]
    norm = pdf_to_norm_bbox((100.0, 650.0, 200.0, 850.0), geom)
    assert norm.x0 == pytest.approx(0.0)
    assert norm.y0 == pytest.approx(0.0)
    assert norm.x1 == pytest.approx(0.25)
    assert norm.y1 == pytest.approx(0.25)


@pytest.mark.parametrize(
    ("rotation", "expected"),
    [
        # PDF top-left box: u in [0, 0.2], v in [0.7, 1.0]
        (0, (0.0, 0.0, 0.2, 0.3)),
        # 90 deg CW: top-left moves to top-right -> vx=v in [0.7, 1.0], vy=u in [0.0, 0.2]
        (90, (0.7, 0.0, 1.0, 0.2)),
        # 180 deg CW: top-left moves to bottom-right -> vx=1-u in [0.8, 1.0], vy=v in [0.7, 1.0]
        (180, (0.8, 0.7, 1.0, 1.0)),
        # 270 deg CW: top-left moves to bottom-left -> vx=1-v in [0.0, 0.3], vy=1-u in [0.8, 1.0]
        (270, (0.0, 0.8, 0.3, 1.0)),
    ],
)
def test_pdf_to_norm_bbox_all_four_rotations(
    rotation: int, expected: tuple[float, float, float, float]
) -> None:
    geom = PageGeometry(
        page_number=1,
        media_box=(0.0, 0.0, 100.0, 100.0),
        crop_box=(0.0, 0.0, 100.0, 100.0),
        rotation=rotation,  # type: ignore[arg-type]
    )
    norm = pdf_to_norm_bbox((0.0, 70.0, 20.0, 100.0), geom)
    assert (norm.x0, norm.y0, norm.x1, norm.y1) == pytest.approx(expected)


def test_pdfplumber_to_norm_bbox_matches_pdf_space() -> None:
    geom = PageGeometry(
        page_number=1,
        media_box=(0.0, 0.0, 600.0, 800.0),
        crop_box=(50.0, 100.0, 450.0, 700.0),  # 400 x 600
        rotation=0,
    )
    # pdfplumber top=60, bottom=180 => visual y0=0.1, y1=0.3; x0=40, x1=120 => x0=0.1, x1=0.3
    norm = pdfplumber_to_norm_bbox((40.0, 60.0, 120.0, 180.0), geom)
    assert norm.x0 == pytest.approx(0.1)
    assert norm.y0 == pytest.approx(0.1)
    assert norm.x1 == pytest.approx(0.3)
    assert norm.y1 == pytest.approx(0.3)


def test_norm_to_pixel_bbox_projection() -> None:
    bbox = NormBBox(x0=0.1, y0=0.25, x1=0.5, y1=0.75)
    assert norm_to_pixel_bbox(bbox, 1000, 2000) == (100, 500, 500, 1500)

    with pytest.raises(ValueError):
        norm_to_pixel_bbox(bbox, 0, 100)


def test_compute_clamped_dpi_prevents_a0_oom() -> None:
    # Standard A4 page (8.27" x 11.69") at 300 DPI is ~8.7 MP -> stays at 300 DPI
    a4 = PageGeometry(
        page_number=1,
        media_box=(0.0, 0.0, 595.0, 842.0),
        crop_box=(0.0, 0.0, 595.0, 842.0),
    )
    assert compute_clamped_dpi(a4, target_dpi=300.0, max_megapixels=36.0) == 300.0

    # A0 CAD sheet (33.1" x 46.8" via UserUnit=2) at 600 DPI would be ~558 MP -> clamped!
    a0 = PageGeometry(
        page_number=1,
        media_box=(0.0, 0.0, 1191.5, 1685.0),
        crop_box=(0.0, 0.0, 1191.5, 1685.0),
        user_unit=2.0,
    )
    clamped = compute_clamped_dpi(a0, target_dpi=600.0, max_megapixels=36.0)
    assert clamped < 600.0
    width_px = (1191.5 * 2.0 / 72.0) * clamped
    height_px = (1685.0 * 2.0 / 72.0) * clamped
    assert (width_px * height_px) <= 36_000_000.0


def test_norm_bbox_rejects_inverted_coordinates() -> None:
    with pytest.raises(ValueError):
        NormBBox(x0=0.8, y0=0.1, x1=0.2, y1=0.5)
    with pytest.raises(ValueError):
        NormBBox(x0=0.1, y0=0.9, x1=0.5, y1=0.2)
