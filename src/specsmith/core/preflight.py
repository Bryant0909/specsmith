"""Stage 0: Fast Pure-pypdf PDF Forensic Preflight, Page Typology Classification, and DoS Guardrails."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Literal, cast

import pypdf
from pypdf import PdfReader

from specsmith.config import SpecSmithSettings
from specsmith.core.cache import SpecSmithCache, sha256_file, stage0_key
from specsmith.core.geometry import compute_clamped_dpi
from specsmith.core.schemas import (
    EncryptionStatus,
    PageGeometry,
    PagePreflightInfo,
    PageTypology,
    PreflightReport,
)

logging.getLogger("pypdf").setLevel(logging.ERROR)

STAGE0_SCHEMA_VERSION = "0.2.1"
_PDF_MAGIC = b"%PDF-"
_INVISIBLE_TEXT_MODE_RE = re.compile(rb"(?:^|[\s\r\n])3\s+Tr(?:[\s\r\n]|$)")
# Only flag literal zero-size fonts in raw streams (many legitimate PDFs use `1 Tf` + `10 0 0 10 Tm`!).
# Exact post-Tm micro-font (<1.5pt) filtering is performed accurately in Stage 2 via pdfplumber.
_ZERO_FONT_TF_RE = re.compile(rb"/[A-Za-z0-9_+.-]+\s+0(?:\.0+)?\s+Tf\b")
_CID_GARBLE_RE = re.compile(r"\(cid:\d+\)")
_VECTOR_OP_RE = re.compile(rb"(?:^|[\s\r\n])(?:m|l|c|re|S|s|f|F|B)(?:[\s\r\n]|$)")


class PreflightError(RuntimeError):
    """Raised when a PDF fails Stage 0 hard security/integrity guardrails."""


def _normalize_rotation(raw_rotation: Any) -> Literal[0, 90, 180, 270]:
    try:
        deg = int(raw_rotation or 0) % 360
    except (TypeError, ValueError):
        deg = 0
    if deg in (0, 90, 180, 270):
        return cast(Literal[0, 90, 180, 270], deg)
    return 0


def _compute_garbled_ratio(text: str) -> float:
    """Detect broken ToUnicode CMap via replacement chars, PUA glyphs, control chars, and (cid:N)."""
    if not text:
        return 0.0
    cid_hits = len(_CID_GARBLE_RE.findall(text))
    cleaned = _CID_GARBLE_RE.sub("", text)
    non_ws = [ch for ch in cleaned if not ch.isspace()]
    total_units = len(non_ws) + cid_hits
    if total_units == 0:
        return 0.0

    bad = cid_hits
    for ch in non_ws:
        code = ord(ch)
        if (
            ch == "\ufffd"
            or (0xE000 <= code <= 0xF8FF)  # Private Use Area (broken custom font CMap)
            or (code < 0x20 and ch not in ("\t", "\n", "\r"))
        ):
            bad += 1
    return min(1.0, bad / total_units)


def _has_hidden_ocg(reader: PdfReader) -> bool:
    """Check whether /OCProperties declares OFF optional content groups (hidden CAD layers)."""
    root = reader.trailer.get("/Root")
    if root is None:
        return False
    root_obj = root.get_object()
    if not isinstance(root_obj, dict):
        return False
    oc_props = root_obj.get("/OCProperties")
    if oc_props is None:
        return False
    oc_obj = oc_props.get_object()
    if not isinstance(oc_obj, dict):
        return False
    default_cfg = oc_obj.get("/D")
    if default_cfg is None:
        return False
    d_obj = default_cfg.get_object()
    if isinstance(d_obj, dict):
        off_layers = d_obj.get("/OFF")
        if off_layers is not None:
            off_obj = off_layers.get_object()
            if isinstance(off_obj, list) and len(off_obj) > 0:
                return True
    return False


def _detect_xfa_and_embedded(reader: PdfReader) -> tuple[bool, bool]:
    has_xfa = False
    has_embedded = False
    root = reader.trailer.get("/Root")
    if root is None:
        return (False, False)
    root_obj = root.get_object()
    if not isinstance(root_obj, dict):
        return (False, False)

    acroform = root_obj.get("/AcroForm")
    if acroform is not None:
        acro_obj = acroform.get_object()
        if isinstance(acro_obj, dict) and "/XFA" in acro_obj:
            has_xfa = True

    names = root_obj.get("/Names")
    if names is not None:
        names_obj = names.get_object()
        if isinstance(names_obj, dict) and "/EmbeddedFiles" in names_obj:
            has_embedded = True

    return (has_xfa, has_embedded)


def _extract_raw_stream_bytes(page: pypdf.PageObject) -> bytes:
    contents = page.get_contents()
    if contents is None:
        return b""
    try:
        data = contents.get_data()
        return data if isinstance(data, bytes) else b""
    except Exception:
        return b""


def _count_page_images(page: pypdf.PageObject) -> int:
    """Fast O(1) count of /XObject /Image resources on a page without decoding bitmaps."""
    resources = page.get("/Resources")
    if resources is None:
        return 0
    res_obj = resources.get_object()
    if not isinstance(res_obj, dict):
        return 0
    xobjects = res_obj.get("/XObject")
    if xobjects is None:
        return 0
    xobj_dict = xobjects.get_object()
    if not isinstance(xobj_dict, dict):
        return 0

    count = 0
    for ref in xobj_dict.values():
        try:
            obj = ref.get_object()
            if isinstance(obj, dict) and obj.get("/Subtype") == "/Image":
                count += 1
        except Exception:
            continue
    return count


def _classify_typology(
    *,
    char_count: int,
    image_count: int,
    vector_path_count: int,
    garbled_ratio: float,
) -> PageTypology:
    if char_count == 0 and image_count == 0 and vector_path_count < 15:
        return PageTypology.BLANK
    if char_count < 10 and image_count == 0 and vector_path_count >= 15:
        return PageTypology.VECTOR_OUTLINED
    if char_count < 20 and image_count >= 1:
        return PageTypology.SCANNED_RASTER
    if char_count >= 10 and garbled_ratio >= 0.20:
        return PageTypology.GARBLED_CMAP
    if char_count >= 20 and image_count >= 1:
        return PageTypology.HYBRID_OVERLAY
    if char_count >= 1:
        return PageTypology.NATIVE_VECTOR
    return PageTypology.BLANK


def run_preflight(
    pdf_path: Path,
    *,
    settings: SpecSmithSettings | None = None,
    cache: SpecSmithCache | None = None,
    password: str | None = None,
) -> PreflightReport:
    """Execute fast pure-pypdf Stage 0 forensic preflight with DoS guardrails and Merkle caching."""
    cfg = settings or SpecSmithSettings()
    path = Path(pdf_path)
    if not path.is_file():
        raise PreflightError(f"PDF file not found: {path}")

    file_size = path.stat().st_size
    max_bytes = cfg.max_file_size_mb * 1024 * 1024
    if file_size > max_bytes:
        raise PreflightError(
            f"PDF size ({file_size} bytes) exceeds max_file_size_mb={cfg.max_file_size_mb}."
        )

    with path.open("rb") as handle:
        header = handle.read(16)
    if _PDF_MAGIC not in header:
        raise PreflightError(f"Invalid PDF magic header in {path}")

    pdf_sha = sha256_file(path)
    cache_key: str | None = None
    if cache is not None and password is None:
        cache_key = stage0_key(
            pdf_sha256=pdf_sha,
            s0_version=STAGE0_SCHEMA_VERSION,
            pypdf_version=pypdf.__version__,
            pdfplumber_version="none",
        )
        cached = cache.get_model(cache_key, PreflightReport)
        if cached is not None:
            return cached

    try:
        reader = PdfReader(str(path))
    except Exception as exc:
        raise PreflightError(f"Failed to parse PDF structure: {exc}") from exc

    encryption = EncryptionStatus.NONE
    if reader.is_encrypted:
        decrypt_candidate = password if password is not None else ""
        try:
            decrypt_status = reader.decrypt(decrypt_candidate)
        except Exception as exc:
            raise PreflightError(f"Failed to decrypt PDF: {exc}") from exc

        if decrypt_status == 0:
            return PreflightReport(
                source_file=str(path),
                source_sha256=pdf_sha,
                file_size_bytes=file_size,
                page_count=0,
                pdf_version=getattr(reader, "pdf_header", None),
                encryption=EncryptionStatus.ENCRYPTED_LOCKED,
                pages=[],
            )
        encryption = EncryptionStatus.ENCRYPTED_PERMISSIONS_ONLY
        if not cfg.allow_permission_locked and password is None:
            raise PreflightError(
                "PDF is permission-locked (empty user password) and allow_permission_locked=False."
            )

    page_count = len(reader.pages)
    if page_count > cfg.max_pages:
        raise PreflightError(
            f"PDF page_count ({page_count}) exceeds max_pages={cfg.max_pages}."
        )

    global_hidden_ocg = _has_hidden_ocg(reader)
    has_xfa, has_embedded = _detect_xfa_and_embedded(reader)

    pages_info: list[PagePreflightInfo] = []
    for idx, pypdf_page in enumerate(reader.pages):
        page_num = idx + 1
        media = pypdf_page.mediabox
        crop = pypdf_page.cropbox
        media_box = (
            float(media.left),
            float(media.bottom),
            float(media.right),
            float(media.top),
        )
        crop_box = (
            float(crop.left),
            float(crop.bottom),
            float(crop.right),
            float(crop.top),
        )
        rotation = _normalize_rotation(pypdf_page.get("/Rotate", 0))
        raw_user_unit = pypdf_page.get("/UserUnit", 1.0)
        user_unit = float(raw_user_unit) if raw_user_unit is not None else 1.0

        base_geom = PageGeometry(
            page_number=page_num,
            media_box=media_box,
            crop_box=crop_box,
            rotation=rotation,
            user_unit=user_unit,
            render_dpi=float(cfg.default_render_dpi),
        )
        safe_dpi = compute_clamped_dpi(
            base_geom,
            target_dpi=float(cfg.default_render_dpi),
            max_megapixels=cfg.max_render_megapixels,
        )
        geometry = base_geom.model_copy(update={"render_dpi": safe_dpi})

        annots = pypdf_page.get("/Annots")
        has_annotations = False
        has_acroform = False
        if annots is not None:
            annots_obj = annots.get_object()
            if isinstance(annots_obj, list) and len(annots_obj) > 0:
                has_annotations = True
                for annot_ref in annots_obj:
                    annot_dict = annot_ref.get_object()
                    if isinstance(annot_dict, dict) and annot_dict.get("/Subtype") == "/Widget":
                        has_acroform = True
                        break

        stream_bytes = _extract_raw_stream_bytes(pypdf_page)
        has_tr3_invisible = bool(_INVISIBLE_TEXT_MODE_RE.search(stream_bytes))
        has_zero_font = bool(_ZERO_FONT_TF_RE.search(stream_bytes))
        vector_path_count = len(_VECTOR_OP_RE.findall(stream_bytes)) // 2
        image_count = _count_page_images(pypdf_page)

        try:
            text_content = pypdf_page.extract_text() or ""
        except Exception:
            text_content = ""

        char_count = len(text_content.strip())
        garbled_ratio = _compute_garbled_ratio(text_content)
        typology = _classify_typology(
            char_count=char_count,
            image_count=image_count,
            vector_path_count=vector_path_count,
            garbled_ratio=garbled_ratio,
        )
        suspicious_hidden = has_tr3_invisible or has_zero_font
        forbid_text_only = (
            typology
            in (
                PageTypology.SCANNED_RASTER,
                PageTypology.GARBLED_CMAP,
                PageTypology.VECTOR_OUTLINED,
            )
            or global_hidden_ocg
        )

        pages_info.append(
            PagePreflightInfo(
                page_number=page_num,
                typology=typology,
                geometry=geometry,
                char_count=char_count,
                image_count=image_count,
                vector_path_count=vector_path_count,
                garbled_char_ratio=garbled_ratio,
                has_hidden_ocg=global_hidden_ocg,
                has_suspicious_hidden_text=suspicious_hidden,
                has_acroform=has_acroform,
                has_annotations=has_annotations,
                forbid_text_only_trust=forbid_text_only,
            )
        )

    report = PreflightReport(
        source_file=str(path),
        source_sha256=pdf_sha,
        file_size_bytes=file_size,
        page_count=page_count,
        pdf_version=getattr(reader, "pdf_header", None),
        encryption=encryption,
        has_xfa=has_xfa,
        has_embedded_files=has_embedded,
        pages=pages_info,
    )
    if cache is not None and cache_key is not None:
        cache.put_model(cache_key, report)
    return report
