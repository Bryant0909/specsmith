"""Track B visual renderer using pypdfium2 with OOM-safe DPI clamping and canonical ROI cropping."""

from __future__ import annotations

import io
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image

from specsmith.core.cache import SpecSmithCache, stage2_page_key
from specsmith.core.geometry import norm_to_pixel_bbox
from specsmith.core.schemas import NormBBox, PagePreflightInfo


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
        """Render a single page to PNG bytes, respecting OOM-clamped DPI and PDF /Rotate.

        Returns `(png_bytes, cache_key_or_none)`.
        """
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
