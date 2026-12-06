"""Stage 4 deterministic hardware register & bit-field verification rules (0 LLM)."""

from __future__ import annotations

import re

from specsmith.core.schemas import ValidationIssue, ValidationReport, ValidationSeverity
from specsmith.profiles.ic_registers.schemas import RegisterMapResult

_PAREN_ANNOTATION_RE = re.compile(r"\s*\([^)]*\)\s*$")


def _parse_offset(raw: str) -> int | None:
    """Parse hex (`0x00`, `00h`, `0x73(Page 0/1)`) or decimal register offset cleanly."""
    cleaned = _PAREN_ANNOTATION_RE.sub("", raw.strip()).replace("_", "").strip()
    if not cleaned:
        return None
    try:
        if cleaned.lower().startswith("0x"):
            return int(cleaned, 16)
        if cleaned.lower().endswith("h") and len(cleaned) >= 2:
            return int(cleaned[:-1], 16)
        return int(cleaned, 10)
    except ValueError:
        return None


def validate_register_map(result: RegisterMapResult) -> ValidationReport:
    """Validate register offsets, bit-field non-overlap, bounds, reset overflow, and provenance."""
    issues: list[ValidationIssue] = []

    if not result.registers:
        issues.append(
            ValidationIssue(
                severity=ValidationSeverity.ERROR,
                code="EMPTY_REGISTER_MAP",
                message="Zero hardware registers were extracted.",
            )
        )

    offset_owners: dict[int, list[str]] = {}
    clean_registers = 0

    for reg in result.registers:
        reg_has_error = False

        if not reg.source_pages:
            reg_has_error = True
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_PROVENANCE",
                    message=f"Register '{reg.name}' has no source_pages provenance.",
                    subject_id=reg.name,
                )
            )

        parsed_off = _parse_offset(reg.offset)
        if parsed_off is None or parsed_off < 0:
            reg_has_error = True
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="INVALID_OFFSET_FORMAT",
                    message=f"Register '{reg.name}' has invalid offset '{reg.offset}'.",
                    pages=list(reg.source_pages),
                    subject_id=reg.name,
                )
            )
        else:
            offset_owners.setdefault(parsed_off, []).append(reg.name)
            if reg.width_bits == 32 and parsed_off % 4 != 0:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.WARNING,
                        code="UNALIGNED_OFFSET",
                        message=(
                            f"32-bit register '{reg.name}' at offset {reg.offset} "
                            "is not 4-byte aligned."
                        ),
                        pages=list(reg.source_pages),
                        subject_id=reg.name,
                    )
                )

        if reg.reset_value is not None:
            parsed_reset = _parse_offset(reg.reset_value)
            max_val = (1 << reg.width_bits) - 1
            if parsed_reset is None or parsed_reset < 0 or parsed_reset > max_val:
                reg_has_error = True
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="RESET_VALUE_OVERFLOW",
                        message=(
                            f"Register '{reg.name}' reset value '{reg.reset_value}' exceeds "
                            f"{reg.width_bits}-bit width (max 0x{max_val:X})."
                        ),
                        pages=list(reg.source_pages),
                        subject_id=reg.name,
                    )
                )

        bit_owner: dict[int, str] = {}
        for bf in reg.bit_fields:
            if bf.msb < bf.lsb or bf.lsb < 0 or bf.msb >= reg.width_bits:
                reg_has_error = True
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="BIT_OUT_OF_RANGE",
                        message=(
                            f"Bit field '{reg.name}.{bf.name}' [{bf.msb}:{bf.lsb}] is out of bounds "
                            f"for {reg.width_bits}-bit register."
                        ),
                        pages=list(reg.source_pages),
                        subject_id=f"{reg.name}.{bf.name}",
                    )
                )
                continue

            field_width = bf.msb - bf.lsb + 1
            if bf.reset_value is not None and bf.reset_value >= (1 << field_width):
                reg_has_error = True
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="RESET_VALUE_OVERFLOW",
                        message=(
                            f"Bit field '{reg.name}.{bf.name}' reset value {bf.reset_value} "
                            f"overflows {field_width}-bit width."
                        ),
                        pages=list(reg.source_pages),
                        subject_id=f"{reg.name}.{bf.name}",
                    )
                )

            overlapped: list[tuple[int, str]] = []
            for bit_idx in range(bf.lsb, bf.msb + 1):
                if bit_idx in bit_owner:
                    overlapped.append((bit_idx, bit_owner[bit_idx]))
                else:
                    bit_owner[bit_idx] = bf.name
            if overlapped:
                reg_has_error = True
                bits_str = ", ".join(str(b) for b, _ in overlapped[:8])
                other_names = sorted({owner for _, owner in overlapped})
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="BIT_OVERLAP",
                        message=(
                            f"Bit field '{reg.name}.{bf.name}' [{bf.msb}:{bf.lsb}] overlaps "
                            f"with {', '.join(other_names)} on bit(s): {bits_str}."
                        ),
                        pages=list(reg.source_pages),
                        subject_id=f"{reg.name}.{bf.name}",
                    )
                )

        if not reg_has_error:
            clean_registers += 1

    for off_int, owners in sorted(offset_owners.items()):
        if len(owners) > 1:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="DUPLICATE_OFFSET",
                    message=f"Duplicate register offset 0x{off_int:X} shared by: {', '.join(owners)}.",
                    subject_id=f"0x{off_int:X}",
                )
            )

    errors = sum(1 for i in issues if i.severity == ValidationSeverity.ERROR)
    warnings = sum(1 for i in issues if i.severity == ValidationSeverity.WARNING)
    infos = sum(1 for i in issues if i.severity == ValidationSeverity.INFO)

    return ValidationReport(
        passed=(errors == 0),
        expected_item_count=len(result.registers),
        actual_item_count=len(result.registers),
        verified_exact_count=clean_registers,
        error_count=errors,
        warning_count=warnings,
        info_count=infos,
        issues=issues,
    )
