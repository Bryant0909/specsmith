"""Deterministic 0-LLM register map and bit-field extractor for `ic.registers`."""

from __future__ import annotations

import re

from specsmith.parsers.base import TableParseResult
from specsmith.profiles.ic_registers.schemas import (
    AccessMode,
    BitField,
    HardwareRegister,
    RegisterMapResult,
)

_REG_HEADING_RE = re.compile(
    r"(?:Register\s*[:\-]\s*)?([A-Z][A-Z0-9_]{1,40})\s*[\(\-\u2013]\s*"
    r"(?:Address\s+)?Offset\s*[:=]?\s*(0x[0-9A-Fa-f]+)"
    r"(?:[^\n\r\)]*Reset\s*(?:Value)?\s*[:=]?\s*(0x[0-9A-Fa-f]+))?",
    re.IGNORECASE,
)
_BIT_RANGE_RE = re.compile(r"^\s*\[?\s*(\d{1,3})\s*(?:(?::|\.\.|-|\u2013)\s*(\d{1,3}))?\s*\]?\s*$")
_HEX_OR_BIN_RE = re.compile(r"^(?:0x([0-9a-fA-F_]+)|0b([01_]+)|([0-9]+))$")


def _parse_access_mode(raw: str) -> AccessMode:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", raw).upper()
    mapping = {
        "RW": AccessMode.RW,
        "R": AccessMode.RO,
        "RO": AccessMode.RO,
        "W": AccessMode.WO,
        "WO": AccessMode.WO,
        "W1C": AccessMode.W1C,
        "RW1C": AccessMode.W1C,
        "W1S": AccessMode.W1S,
        "RC": AccessMode.RC,
        "RCW0": AccessMode.RC,
        "RES": AccessMode.RESERVED,
        "RESERVED": AccessMode.RESERVED,
        "RSVD": AccessMode.RESERVED,
    }
    return mapping.get(cleaned, AccessMode.UNKNOWN)


def _parse_int_literal(raw: str) -> int | None:
    text = raw.strip().replace(" ", "")
    if not text or text in ("-", "\u2013", "\u2014", "x", "X", "N/A"):
        return None
    m = _HEX_OR_BIN_RE.match(text)
    if not m:
        return None
    if m.group(1) is not None:
        return int(m.group(1).replace("_", ""), 16)
    if m.group(2) is not None:
        return int(m.group(2).replace("_", ""), 2)
    return int(m.group(3), 10)


def _extract_bitfields_from_table(table: list[list[str]]) -> list[BitField] | None:
    if len(table) < 2:
        return None
    headers = [c.strip().lower() for c in table[0]]
    bit_col: int | None = None
    name_col: int | None = None
    access_col: int | None = None
    reset_col: int | None = None
    desc_col: int | None = None

    for idx, hdr in enumerate(headers):
        if bit_col is None and ("bit" in hdr or hdr in ("pos", "position", "field bits")):
            bit_col = idx
        elif name_col is None and (hdr in ("name", "field", "symbol") or "field name" in hdr):
            name_col = idx
        elif access_col is None and ("access" in hdr or hdr in ("r/w", "rw", "type")):
            access_col = idx
        elif reset_col is None and ("reset" in hdr or "default" in hdr):
            reset_col = idx
        elif desc_col is None and ("desc" in hdr or "function" in hdr):
            desc_col = idx

    if bit_col is None or name_col is None:
        return None

    fields: list[BitField] = []
    for row in table[1:]:
        if bit_col >= len(row) or name_col >= len(row):
            continue
        bit_raw = row[bit_col].strip()
        name_raw = row[name_col].strip()
        if not bit_raw or not name_raw:
            continue
        m = _BIT_RANGE_RE.match(bit_raw)
        if not m:
            continue
        msb = int(m.group(1))
        lsb = int(m.group(2)) if m.group(2) is not None else msb
        access = (
            _parse_access_mode(row[access_col])
            if (access_col is not None and access_col < len(row))
            else AccessMode.RW
        )
        reset_val = (
            _parse_int_literal(row[reset_col])
            if (reset_col is not None and reset_col < len(row))
            else None
        )
        desc = row[desc_col].strip() if (desc_col is not None and desc_col < len(row)) else ""
        fields.append(
            BitField(
                name=name_raw,
                msb=msb,
                lsb=lsb,
                access=access,
                reset_value=reset_val,
                description=desc,
            )
        )
    return fields


def _extract_register_summary_table(
    table: list[list[str]],
    *,
    page_number: int,
    default_width_bits: int,
) -> list[HardwareRegister] | None:
    if len(table) < 2:
        return None
    headers = [c.strip().lower() for c in table[0]]
    name_col: int | None = None
    offset_col: int | None = None
    reset_col: int | None = None
    width_col: int | None = None
    desc_col: int | None = None

    for idx, hdr in enumerate(headers):
        if name_col is None and ("register" in hdr or hdr in ("name", "acronym")):
            name_col = idx
        elif offset_col is None and ("offset" in hdr or "address" in hdr):
            offset_col = idx
        elif reset_col is None and ("reset" in hdr or "default" in hdr):
            reset_col = idx
        elif width_col is None and ("width" in hdr or "size" in hdr):
            width_col = idx
        elif desc_col is None and ("desc" in hdr or "function" in hdr):
            desc_col = idx

    if name_col is None or offset_col is None:
        return None

    regs: list[HardwareRegister] = []
    for row in table[1:]:
        if name_col >= len(row) or offset_col >= len(row):
            continue
        r_name = row[name_col].strip()
        r_off = row[offset_col].strip()
        if not r_name or not r_off:
            continue
        # Skip reserved address range placeholder rows (e.g. "Reserved | 1 to 28" in ADI/NXP maps)
        if r_name.lower().startswith("reserved") and (
            " to " in r_off.lower() or "-" in r_off or "\u2013" in r_off
        ):
            continue
        r_reset = (
            row[reset_col].strip()
            if (reset_col is not None and reset_col < len(row) and row[reset_col].strip())
            else None
        )
        r_width = default_width_bits
        if width_col is not None and width_col < len(row):
            parsed_w = _parse_int_literal(row[width_col])
            if parsed_w is not None and 8 <= parsed_w <= 128:
                r_width = parsed_w
        r_desc = row[desc_col].strip() if (desc_col is not None and desc_col < len(row)) else ""
        regs.append(
            HardwareRegister(
                name=r_name,
                offset=r_off,
                width_bits=r_width,
                reset_value=r_reset,
                description=r_desc,
                source_pages=[page_number],
            )
        )
    return regs


def extract_register_map_deterministic(
    parsed_tables: list[TableParseResult],
    *,
    source_file: str,
    source_sha256: str,
    default_width_bits: int = 32,
) -> RegisterMapResult:
    """Extract hardware registers and bit-fields deterministically across parsed pages."""
    regs_by_key: dict[str, HardwareRegister] = {}
    reg_order: list[str] = []
    current_reg_key: str | None = None

    def _upsert_reg(reg: HardwareRegister) -> str:
        key = reg.name.upper()
        if key not in regs_by_key:
            regs_by_key[key] = reg
            reg_order.append(key)
        else:
            existing = regs_by_key[key]
            merged_pages = sorted(set(existing.source_pages) | set(reg.source_pages))
            regs_by_key[key] = existing.model_copy(
                update={
                    "reset_value": existing.reset_value or reg.reset_value,
                    "description": existing.description or reg.description,
                    "source_pages": merged_pages,
                }
            )
        return key

    for tbl_res in parsed_tables:
        pg = tbl_res.page_number
        # 1) Detect register heading declarations in page text/Markdown
        page_heading_reg_key: str | None = None
        for match in _REG_HEADING_RE.finditer(tbl_res.markdown):
            r_name = match.group(1).strip()
            r_off = match.group(2).strip()
            r_rst = match.group(3).strip() if match.group(3) else None
            page_heading_reg_key = _upsert_reg(
                HardwareRegister(
                    name=r_name,
                    offset=r_off,
                    width_bits=default_width_bits,
                    reset_value=r_rst,
                    source_pages=[pg],
                )
            )
            current_reg_key = page_heading_reg_key

        # 2) Inspect each isolated table on the page
        tables_to_scan = tbl_res.tables if tbl_res.tables else ([tbl_res.raw_rows] if tbl_res.raw_rows else [])
        for table in tables_to_scan:
            bit_fields = _extract_bitfields_from_table(table)
            if bit_fields is not None:
                target_key = page_heading_reg_key or current_reg_key
                if target_key is not None and target_key in regs_by_key:
                    target = regs_by_key[target_key]
                    merged_pages = sorted(set(target.source_pages) | {pg})
                    regs_by_key[target_key] = target.model_copy(
                        update={
                            "bit_fields": [*target.bit_fields, *bit_fields],
                            "source_pages": merged_pages,
                        }
                    )
                continue

            summary_regs = _extract_register_summary_table(
                table,
                page_number=pg,
                default_width_bits=default_width_bits,
            )
            if summary_regs:
                for reg in summary_regs:
                    upserted_key = _upsert_reg(reg)
                    if page_heading_reg_key is None:
                        current_reg_key = upserted_key

    return RegisterMapResult(
        source_file=source_file,
        source_sha256=source_sha256,
        registers=[regs_by_key[k] for k in reg_order],
    )
