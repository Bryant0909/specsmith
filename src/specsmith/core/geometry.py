"""Canonical PDF-to-visual coordinate transforms and DPI OOM clamping."""

from __future__ import annotations

import math

from specsmith.core.schemas import NormBBox, PageGeometry

PDF_POINTS_PER_INCH: float = 72.0


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _transform_unit_point(u: float, v: float, rotation: int) -> tuple[float, float]:
    """Map CropBox-relative unrotated PDF unit point (u right, v up) to top-left visual [0, 1]."""
    if rotation == 0:
        return (u, 1.0 - v)
    if rotation == 90:
        return (v, u)
    if rotation == 180:
        return (1.0 - u, v)
    if rotation == 270:
        return (1.0 - v, 1.0 - u)
    raise ValueError(f"Unsupported PDF page rotation: {rotation}")


def pdf_to_norm_bbox(
    pdf_bbox: tuple[float, float, float, float],
    geometry: PageGeometry,
) -> NormBBox:
    """Convert raw PDF user-space bbox (bottom-left origin) into canonical visual NormBBox.

    Properly accounts for non-zero CropBox origins and clockwise /Rotate (0, 90, 180, 270).
    """
    px0, py0, px1, py1 = pdf_bbox
    if px0 > px1:
        px0, px1 = px1, px0
    if py0 > py1:
        py0, py1 = py1, py0

    cx0, cy0, cx1, cy1 = geometry.crop_box
    cw = cx1 - cx0
    ch = cy1 - cy0

    corners_uv = [
        ((px0 - cx0) / cw, (py0 - cy0) / ch),
        ((px1 - cx0) / cw, (py1 - cy0) / ch),
    ]
    transformed = [_transform_unit_point(u, v, geometry.rotation) for u, v in corners_uv]
    xs = [pt[0] for pt in transformed]
    ys = [pt[1] for pt in transformed]

    return NormBBox(
        x0=_clamp01(min(xs)),
        y0=_clamp01(min(ys)),
        x1=_clamp01(max(xs)),
        y1=_clamp01(max(ys)),
    )


def pdfplumber_to_norm_bbox(
    plumber_bbox: tuple[float, float, float, float],
    geometry: PageGeometry,
) -> NormBBox:
    """Convert pdfplumber bbox (x0, top, x1, bottom in unrotated CropBox top-left pts) to NormBBox."""
    x0, top, x1, bottom = plumber_bbox
    cx0, _cy0, _cx1, cy1 = geometry.crop_box
    pdf_y1 = cy1 - top
    pdf_y0 = cy1 - bottom
    return pdf_to_norm_bbox((cx0 + x0, pdf_y0, cx0 + x1, pdf_y1), geometry)


def norm_to_pixel_bbox(
    bbox: NormBBox,
    image_width: int,
    image_height: int,
) -> tuple[int, int, int, int]:
    """Project canonical NormBBox onto a rendered PNG's pixel space (x0, y0, x1, y1)."""
    if image_width <= 0 or image_height <= 0:
        raise ValueError(f"Image dimensions must be positive, got ({image_width}, {image_height})")

    x0 = max(0, min(image_width, math.floor(bbox.x0 * image_width)))
    y0 = max(0, min(image_height, math.floor(bbox.y0 * image_height)))
    x1 = max(x0, min(image_width, math.ceil(bbox.x1 * image_width)))
    y1 = max(y0, min(image_height, math.ceil(bbox.y1 * image_height)))
    return (x0, y0, x1, y1)


def compute_clamped_dpi(
    geometry: PageGeometry,
    target_dpi: float = 300.0,
    max_megapixels: float = 36.0,
    min_dpi: float = 72.0,
) -> float:
    """Clamp rendering DPI so large CAD sheets (e.g. A0) never exceed max_megapixels RAM cap."""
    if target_dpi <= 0 or max_megapixels <= 0:
        raise ValueError("target_dpi and max_megapixels must be positive")

    cx0, cy0, cx1, cy1 = geometry.crop_box
    width_inches = ((cx1 - cx0) * geometry.user_unit) / PDF_POINTS_PER_INCH
    height_inches = ((cy1 - cy0) * geometry.user_unit) / PDF_POINTS_PER_INCH
    area_sq_in = width_inches * height_inches

    max_pixels = max_megapixels * 1_000_000.0
    max_safe_dpi = math.sqrt(max_pixels / area_sq_in)
    if target_dpi <= max_safe_dpi:
        return target_dpi
    return max(min_dpi, math.floor(max_safe_dpi))
