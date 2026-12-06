"""Track B visual renderer & OOM-safe PDFium Viewport QuadrantTiler for 256+ BGA / A0 sheets."""

from __future__ import annotations

import io
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image
from pydantic import BaseModel, Field

from specsmith.core.cache import SpecSmithCache, stage2_page_key
from specsmith.core.geometry import norm_to_pixel_bbox
from specsmith.core.schemas import NormBBox, PagePreflightInfo


class TileArtifact(BaseModel):
    """Single overlapping viewport tile rendered directly by PDFium (zero full-bitmap OOM)."""

    page_number: int = Field(..., ge=1)
    row: int = Field(..., ge=0)
    col: int = Field(..., ge=0)
    norm_bbox: NormBBox
    dpi: float = Field(..., gt=0.0)
    width_px: int = Field(..., ge=1)
    height_px: int = Field(..., ge=1)
    png_bytes: bytes


class VisualRenderer:
    """Renders target PDF pages to PNG via pypdfium2 and caches them in Merkle CAS."""

    parser_id = "pypdfium2"
    parser_version = str(getattr(pdfium, "__version__", "unknown"))

    def __init__(self, *, cache: SpecSmithCache | None = None, pdf_sha256: str | None = None) -> None:
        self._cache = cache
        self._pdf_sha256 = pdf_sha256

    def render_page(
        self,
        pdf_path: Path,
        page_info: PagePreflightInfo,
        *,
        dpi: float | None = None,
        password: str | None = None,
    ) -> tuple[bytes, str | None]:
        """Render a single page to PNG bytes, respecting OOM-clamped DPI and PDF /Rotate."""
        effective_dpi = float(dpi if dpi is not None else page_info.geometry.render_dpi)
        cache_key: str | None = None
        if self._cache is not None and self._pdf_sha256 is not None and password is None:
            cache_key = stage2_page_key(
                pdf_sha256=self._pdf_sha256,
                page_number=page_info.page_number,
                track="visual",
                parser_id=self.parser_id,
                parser_version=self.parser_version,
                dpi=round(effective_dpi),
            )
            cached = self._cache.get_bytes(cache_key, ext=".png")
            if cached is not None:
                return (cached, cache_key)

        doc = pdfium.PdfDocument(str(pdf_path), password=password)
        try:
            page = doc[page_info.page_number - 1]
            try:
                scale = effective_dpi / 72.0
                bitmap = page.render(scale=scale)
                try:
                    pil_img = bitmap.to_pil()
                    buf = io.BytesIO()
                    pil_img.save(buf, format="PNG")
                    png_bytes = buf.getvalue()
                finally:
                    bitmap.close()
            finally:
                page.close()
        finally:
            doc.close()

        if self._cache is not None and cache_key is not None:
            self._cache.put_bytes(cache_key, png_bytes, ext=".png")
        return (png_bytes, cache_key)

    @staticmethod
    def crop_roi(png_bytes: bytes, bbox: NormBBox, *, pad_px: int = 8) -> bytes:
        """Crop a normalized visual ROI from a rendered PNG (used by Stage 4 / Agent SKILLs)."""
        with Image.open(io.BytesIO(png_bytes)) as img:
            w, h = img.size
            x0, y0, x1, y1 = norm_to_pixel_bbox(bbox, w, h)
            cx0 = max(0, x0 - pad_px)
            cy0 = max(0, y0 - pad_px)
            cx1 = min(w, x1 + pad_px)
            cy1 = min(h, y1 + pad_px)
            cropped = img.crop((cx0, cy0, cx1, cy1))
            out = io.BytesIO()
            cropped.save(out, format="PNG")
            return out.getvalue()


class QuadrantTiler:
    """OOM-safe PDFium Viewport Tiler for high-density 256+ BGA maps and A0/A1 CAD sheets.

    Uses pypdfium2's native `crop=(left, bottom, right, top)` clipping to render only the
    target tile's pixels directly into RAM without ever allocating a multi-GB full-page bitmap.
    """

    def __init__(self, *, rows: int = 2, cols: int = 2, overlap_ratio: float = 0.08) -> None:
        if rows < 1 or cols < 1:
            raise ValueError("rows and cols must be >= 1")
        if not (0.0 <= overlap_ratio < 0.45):
            raise ValueError("overlap_ratio must be in [0.0, 0.45)")
        self.rows = rows
        self.cols = cols
        self.overlap_ratio = overlap_ratio

    def compute_tile_bboxes(self) -> list[tuple[int, int, NormBBox]]:
        """Compute overlapping normalized visual bounding boxes (top-left origin [0..1])."""
        step_x = 1.0 / self.cols
        step_y = 1.0 / self.rows
        pad_x = step_x * self.overlap_ratio
        pad_y = step_y * self.overlap_ratio

        tiles: list[tuple[int, int, NormBBox]] = []
        for r in range(self.rows):
            for c in range(self.cols):
                x0 = max(0.0, c * step_x - (pad_x if c > 0 else 0.0))
                x1 = min(1.0, (c + 1) * step_x + (pad_x if c < self.cols - 1 else 0.0))
                y0 = max(0.0, r * step_y - (pad_y if r > 0 else 0.0))
                y1 = min(1.0, (r + 1) * step_y + (pad_y if r < self.rows - 1 else 0.0))
                tiles.append((r, c, NormBBox(x0=x0, y0=y0, x1=x1, y1=y1)))
        return tiles

    def render_tiles(
        self,
        pdf_path: Path,
        page_info: PagePreflightInfo,
        *,
        dpi: float = 450.0,
        password: str | None = None,
    ) -> list[TileArtifact]:
        """Render each tile natively via PDFium viewport cropping (zero full-page OOM)."""
        tile_specs = self.compute_tile_bboxes()
        scale = dpi / 72.0
        artifacts: list[TileArtifact] = []

        doc = pdfium.PdfDocument(str(pdf_path), password=password)
        try:
            page = doc[page_info.page_number - 1]
            try:
                page_w_pts, page_h_pts = page.get_size()
                for r, c, bbox in tile_specs:
                    # pypdfium2 `crop` expects (left, bottom, right, top) trim margins in PDF points
                    crop_left = bbox.x0 * page_w_pts
                    crop_right = (1.0 - bbox.x1) * page_w_pts
                    crop_top = bbox.y0 * page_h_pts
                    crop_bottom = (1.0 - bbox.y1) * page_h_pts

                    bitmap = page.render(
                        scale=scale,
                        crop=(crop_left, crop_bottom, crop_right, crop_top),
                    )
                    try:
                        pil_img = bitmap.to_pil()
                        buf = io.BytesIO()
                        pil_img.save(buf, format="PNG")
                        artifacts.append(
                            TileArtifact(
                                page_number=page_info.page_number,
                                row=r,
                                col=c,
                                norm_bbox=bbox,
                                dpi=dpi,
                                width_px=pil_img.width,
                                height_px=pil_img.height,
                                png_bytes=buf.getvalue(),
                            )
                        )
                    finally:
                        bitmap.close()
            finally:
                page.close()
        finally:
            doc.close()

        return artifacts

    @staticmethod
    def project_tile_bbox_to_page(tile_bbox: NormBBox, local_bbox: NormBBox) -> NormBBox:
        """Map a normalized detection inside one tile back to full-page NormBBox space."""
        return NormBBox(
            x0=min(1.0, max(0.0, tile_bbox.x0 + local_bbox.x0 * tile_bbox.width)),
            y0=min(1.0, max(0.0, tile_bbox.y0 + local_bbox.y0 * tile_bbox.height)),
            x1=min(1.0, max(0.0, tile_bbox.x0 + local_bbox.x1 * tile_bbox.width)),
            y1=min(1.0, max(0.0, tile_bbox.y0 + local_bbox.y1 * tile_bbox.height)),
        )
