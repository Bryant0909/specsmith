"""Pure-Python deterministic Stage 4 hardware validation rules for `datasheet.pinout`."""

from __future__ import annotations

import re

from specsmith.core.schemas import (
    ValidationIssue,
    ValidationReport,
    ValidationSeverity,
)
from specsmith.profiles.datasheet_pinout.schemas import (
    ComponentPin,
    DatasheetPinoutResult,
    PackageFamily,
    PinType,
    VerificationStatus,
    VisualPinEntry,
)
from specsmith.validators.diff import (
    DiffStatus,
    ThreeTierDiffEngine,
    TrackEntry,
    normalize_pin_key,
    strip_separators,
)

# JEDEC JEP95 standard BGA row letters (strictly excludes I, O, Q, S, X, Z)
JEDEC_BGA_ALPHABET: str = "ABCDEFGHJKLMNPRTUVWY"
JEDEC_FORBIDDEN_LETTERS: frozenset[str] = frozenset({"I", "O", "Q", "S", "X", "Z"})

LINEAR_FAMILIES: frozenset[PackageFamily] = frozenset(
    {
        PackageFamily.LQFP,
        PackageFamily.QFN,
        PackageFamily.DFN,
        PackageFamily.SON,
        PackageFamily.LGA,
        PackageFamily.SOIC,
        PackageFamily.TSSOP,
        PackageFamily.SOT,
        PackageFamily.DIP,
        PackageFamily.TO,
    }
)
MATRIX_FAMILIES: frozenset[PackageFamily] = frozenset(
    {PackageFamily.BGA, PackageFamily.WLCSP}
)
EP_CAPABLE_FAMILIES: frozenset[PackageFamily] = frozenset(
    {PackageFamily.QFN, PackageFamily.DFN, PackageFamily.SON, PackageFamily.LGA}
)
EP_KEYWORDS: frozenset[str] = frozenset(
    {"EP", "EPAD", "EXPOSED", "EXPOSEDPAD", "THERMALPAD", "PAD", "DAP", "TPAD", "GNDTAB", "TAB"}
)

_PACKAGE_FAMILY_PATTERNS: tuple[tuple[re.Pattern[str], PackageFamily], ...] = (
    # Check QFN (including UFQFPN, LFCSP) before QFP; TSSOP before SSOP/SOIC; SOT before SO.
    (re.compile(r"UFQFPN|VQFN|WQFN|HVQFN|UQFN|X2QFN|LFCSP|QFN|MLF", re.IGNORECASE), PackageFamily.QFN),
    (re.compile(r"LQFP|TQFP|PQFP|MQFP|QFP", re.IGNORECASE), PackageFamily.LQFP),
    (re.compile(r"WDFN|UDFN|TDFN|DFN", re.IGNORECASE), PackageFamily.DFN),
    (re.compile(r"WSON|VSON|X2SON|USON|SON", re.IGNORECASE), PackageFamily.SON),
    (re.compile(r"\bLGA\b|LGA(?=[- ]?\d)", re.IGNORECASE), PackageFamily.LGA),
    (re.compile(r"UFBGA|TFBGA|LFBGA|VFBGA|NFBGA|DSBGA|FBGA|BGA", re.IGNORECASE), PackageFamily.BGA),
    (re.compile(r"WLCSP|WCSP|CSP", re.IGNORECASE), PackageFamily.WLCSP),
    (re.compile(r"HTSSOP|TSSOP", re.IGNORECASE), PackageFamily.TSSOP),
    (re.compile(r"TSOT|SOT|SC-?70", re.IGNORECASE), PackageFamily.SOT),
    (re.compile(r"SOIC|VSSOP|QSOP|SSOP|MSOP|HSOP|SOP|\bSO(?=-?\d)", re.IGNORECASE), PackageFamily.SOIC),
    (re.compile(r"CERDIP|PDIP|CDIP|DIP", re.IGNORECASE), PackageFamily.DIP),
    (re.compile(r"D2PAK|D²PAK|DPAK|\bTO-?\d+", re.IGNORECASE), PackageFamily.TO),
)
_LEAD_FIRST_COUNT_RE = re.compile(r"\b(\d{1,4})\s*[- ]?(?:lead|pin|ball|terminal|bump)s?\b", re.IGNORECASE)
_SOT_PIN_RE = re.compile(r"SOT-?(?:23|323|363|563|89|223)-(\d{1,2})\b", re.IGNORECASE)
_PIN_COUNT_RE = re.compile(r"(\d+)")
_BGA_COORD_RE = re.compile(r"^([A-Z]{1,2})(\d+)$")


def parse_package_spec(package_name: str) -> tuple[PackageFamily, int | None]:
    """Infer PackageFamily and nominal pin count from forward or lead-first package labels.

    Examples: 'LQFP64', 'VQFN-48', '8-lead SOIC', '48-lead, 7 mm x 7 mm LFCSP', 'SOT23-5'.
    """
    family = PackageFamily.OTHER
    for pattern, candidate in _PACKAGE_FAMILY_PATTERNS:
        if pattern.search(package_name):
            family = candidate
            break

    # 1. Explicit lead/pin/ball-first notation (e.g. '48-lead, 7 mm x 7 mm LFCSP' -> 48)
    lead_match = _LEAD_FIRST_COUNT_RE.search(package_name)
    if lead_match:
        return (family, int(lead_match.group(1)))

    # 2. SOT23-5 / SOT-23-6 trailing pin count
    sot_match = _SOT_PIN_RE.search(package_name)
    if sot_match:
        return (family, int(sot_match.group(1)))

    # 3. Standard TO-220 / SOT-23 / DPAK code numbers are package series, not pin counts
    if family in (PackageFamily.TO, PackageFamily.SOT):
        return (family, None)

    matches = _PIN_COUNT_RE.findall(package_name)
    expected_count: int | None = int(matches[-1]) if matches else None
    return (family, expected_count)


def is_exposed_pad_pin(pin: ComponentPin, expected_count: int | None) -> bool:
    """Detect whether a pin entry represents a QFN/DFN Exposed Thermal Pad (e.g. 'EP' or N+1)."""
    if pin.pin_type == PinType.EP:
        return True
    norm_num = strip_separators(pin.pin_number)
    norm_name = strip_separators(pin.pin_name)
    if norm_num in EP_KEYWORDS or norm_name in EP_KEYWORDS:
        return True
    return (
        expected_count is not None
        and pin.pin_number.strip().isdigit()
        and int(pin.pin_number.strip()) == expected_count + 1
        and (pin.pin_type in (PinType.GROUND, PinType.EP, PinType.UNKNOWN))
        and any(tok in norm_name for tok in ("EP", "PAD", "THERMAL", "GND", "VSS"))
    )


def validate_bga_row_letters(row: str) -> tuple[bool, list[str]]:
    """Verify JEDEC BGA row label (single or double letter, forbidding I/O/Q/S/X/Z)."""
    if not row or len(row) > 2 or not row.isalpha():
        return (False, [])
    forbidden = [ch for ch in row if ch in JEDEC_FORBIDDEN_LETTERS]
    if forbidden:
        return (False, forbidden)
    return (True, [])


def bga_row_to_index(row: str) -> int:
    """Convert valid JEDEC BGA row string ('A'..'Y', 'AA'..'YY') into 0-based index."""
    base = len(JEDEC_BGA_ALPHABET)
    if len(row) == 1:
        return JEDEC_BGA_ALPHABET.index(row)
    if len(row) == 2:
        first = JEDEC_BGA_ALPHABET.index(row[0])
        second = JEDEC_BGA_ALPHABET.index(row[1])
        return base + (first * base) + second
    raise ValueError(f"Invalid JEDEC BGA row: {row}")


def _is_symmetric_inner_rectangle(
    missing: set[tuple[int, int]],
    min_r: int,
    max_r: int,
    min_c: int,
    max_c: int,
) -> bool:
    """Check if missing BGA coordinates form a solid depopulated inner rectangle."""
    if not missing:
        return False
    mr_min = min(r for r, _ in missing)
    mr_max = max(r for r, _ in missing)
    mc_min = min(c for _, c in missing)
    mc_max = max(c for _, c in missing)

    # Must be strictly inside the outer perimeter ring AND geometrically symmetric around grid center
    if mr_min <= min_r or mr_max >= max_r or mc_min <= min_c or mc_max >= max_c:
        return False
    if (mr_min - min_r) != (max_r - mr_max) or (mc_min - min_c) != (max_c - mc_max):
        return False

    expected_rect = {
        (r, c) for r in range(mr_min, mr_max + 1) for c in range(mc_min, mc_max + 1)
    }
    return missing == expected_rect


def _is_symmetric_corner_depopulation(
    missing: set[tuple[int, int]],
    min_r: int,
    max_r: int,
    min_c: int,
    max_c: int,
) -> bool:
    """Check if missing balls are strictly symmetric across all 4 corners."""
    corners = {(min_r, min_c), (min_r, max_c), (max_r, min_c), (max_r, max_c)}
    return missing == corners


def _map_diff_status(status: DiffStatus) -> VerificationStatus:
    mapping = {
        DiffStatus.VERIFIED_EXACT: VerificationStatus.VERIFIED_EXACT,
        DiffStatus.VERIFIED_ALIAS: VerificationStatus.VERIFIED_ALIAS,
        DiffStatus.CONFLICT: VerificationStatus.CONFLICT,
        DiffStatus.TRACK_A_ONLY: VerificationStatus.TABLE_ONLY,
        DiffStatus.TRACK_B_ONLY: VerificationStatus.DIAGRAM_ONLY,
        DiffStatus.UNVERIFIED: VerificationStatus.UNVERIFIED,
    }
    return mapping[status]


def validate_pinout(
    result: DatasheetPinoutResult,
    visual_entries: list[VisualPinEntry] | None = None,
    *,
    diff_engine: ThreeTierDiffEngine | None = None,
) -> tuple[DatasheetPinoutResult, ValidationReport]:
    """Execute 100% deterministic Stage 4 validation + optional 3-Tier Track B cross-diff."""
    issues: list[ValidationIssue] = []
    inferred_family, expected_count = parse_package_spec(result.package_name)
    family = result.package_family if result.package_family != PackageFamily.OTHER else inferred_family

    # Work on deep copies of pins so validation stays pure and side-effect free
    pins: list[ComponentPin] = [p.model_copy(deep=True) for p in result.pins]

    # 1. Provenance check: every extracted pin must cite >= 1 valid PDF page
    for pin in pins:
        if not pin.source_pages or any(pg < 1 for pg in pin.source_pages):
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_PROVENANCE",
                    subject_id=pin.pin_number,
                    message=f"Pin {pin.pin_number} ({pin.pin_name}) has missing or invalid source_pages.",
                )
            )

    # 2. Duplicate pin number check
    seen_pins: dict[str, list[int]] = {}
    for pin in pins:
        norm_key = normalize_pin_key(pin.pin_number)
        if norm_key in seen_pins:
            pages = sorted(set(seen_pins[norm_key] + pin.source_pages))
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="DUPLICATE_PIN",
                    subject_id=norm_key,
                    message=f"Duplicate pin number '{norm_key}' detected.",
                    pages=pages,
                )
            )
            seen_pins[norm_key] = pages
        else:
            seen_pins[norm_key] = list(pin.source_pages)

    # 3. Exposed Pad detection & Pin Count check
    ep_pins = [p for p in pins if is_exposed_pad_pin(p, expected_count)]
    regular_pins = [p for p in pins if p not in ep_pins]

    if expected_count is not None:
        if family in EP_CAPABLE_FAMILIES and len(ep_pins) >= 1 and len(regular_pins) == expected_count:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.INFO,
                    code="EXPOSED_PAD_DETECTED",
                    subject_id=",".join(p.pin_number for p in ep_pins),
                    message=(
                        f"Detected {len(ep_pins)} Exposed/Thermal Pad pin(s) on {result.package_name} "
                        f"alongside {expected_count} regular pins."
                    ),
                    pages=sorted({pg for p in ep_pins for pg in p.source_pages}),
                )
            )
        elif len(pins) != expected_count:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="PIN_COUNT_MISMATCH",
                    message=(
                        f"Expected {expected_count} pins for {result.package_name}, "
                        f"but found {len(pins)}."
                    ),
                )
            )

    # 4. Geometry-specific sequence / JEDEC matrix checks
    if family in LINEAR_FAMILIES:
        numeric_set: set[int] = set()
        for pin in regular_pins:
            raw_num = pin.pin_number.strip()
            if not raw_num.isdigit():
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="INVALID_LINEAR_PIN",
                        subject_id=pin.pin_number,
                        message=(
                            f"Non-numeric pin '{pin.pin_number}' found on linear package "
                            f"{result.package_name}."
                        ),
                        pages=list(pin.source_pages),
                    )
                )
                continue
            pin_idx = int(raw_num)
            numeric_set.add(pin_idx)
            if expected_count is not None and (pin_idx < 1 or pin_idx > expected_count):
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="OUT_OF_RANGE_PIN",
                        subject_id=str(pin_idx),
                        message=f"Pin {pin_idx} is outside valid range 1..{expected_count}.",
                        pages=list(pin.source_pages),
                    )
                )

        if expected_count is not None:
            missing_linear = sorted(set(range(1, expected_count + 1)) - numeric_set)
            if missing_linear:
                preview = ", ".join(str(n) for n in missing_linear[:10])
                suffix = "..." if len(missing_linear) > 10 else ""
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="MISSING_PIN",
                        subject_id=str(missing_linear[0]),
                        message=(
                            f"Missing {len(missing_linear)} pin(s) in 1..{expected_count}: "
                            f"{preview}{suffix}."
                        ),
                    )
                )

    elif family in MATRIX_FAMILIES:
        valid_coords: set[tuple[int, int]] = set()
        for pin in pins:
            norm_key = normalize_pin_key(pin.pin_number)
            match = _BGA_COORD_RE.fullmatch(norm_key)
            if not match:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="INVALID_BGA_COORD",
                        subject_id=pin.pin_number,
                        message=f"Invalid BGA/WLCSP coordinate format '{pin.pin_number}'.",
                        pages=list(pin.source_pages),
                    )
                )
                continue
            row_str, col_str = match.group(1), match.group(2)
            col_num = int(col_str)
            row_ok, forbidden = validate_bga_row_letters(row_str)
            if not row_ok:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="BGA_FORBIDDEN_LETTER",
                        subject_id=norm_key,
                        message=(
                            f"BGA coordinate '{norm_key}' uses JEDEC-forbidden row letter(s) "
                            f"{forbidden}."
                        ),
                        pages=list(pin.source_pages),
                    )
                )
                continue
            if col_num < 1:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="INVALID_BGA_COORD",
                        subject_id=norm_key,
                        message=f"BGA coordinate '{norm_key}' has invalid column index {col_num}.",
                        pages=list(pin.source_pages),
                    )
                )
                continue
            valid_coords.add((bga_row_to_index(row_str), col_num))

        # Grid continuity & depopulated-center analysis
        if valid_coords:
            min_r = min(r for r, _ in valid_coords)
            max_r = max(r for r, _ in valid_coords)
            min_c = min(c for _, c in valid_coords)
            max_c = max(c for _, c in valid_coords)
            full_grid = {
                (r, c) for r in range(min_r, max_r + 1) for c in range(min_c, max_c + 1)
            }
            missing_balls = full_grid - valid_coords
            if missing_balls:
                if _is_symmetric_inner_rectangle(missing_balls, min_r, max_r, min_c, max_c):
                    issues.append(
                        ValidationIssue(
                            severity=ValidationSeverity.INFO,
                            code="BGA_DEPOPULATED_CENTER",
                            message=(
                                f"Detected symmetric depopulated inner BGA center "
                                f"({len(missing_balls)} absent inner balls)."
                            ),
                        )
                    )
                elif _is_symmetric_corner_depopulation(missing_balls, min_r, max_r, min_c, max_c):
                    issues.append(
                        ValidationIssue(
                            severity=ValidationSeverity.INFO,
                            code="BGA_DEPOPULATED_CORNERS",
                            message="Detected 4-corner symmetric depopulated BGA footprint.",
                        )
                    )
                else:
                    issues.append(
                        ValidationIssue(
                            severity=ValidationSeverity.WARNING,
                            code="BGA_ASYMMETRIC_GAP",
                            message=(
                                f"Detected {len(missing_balls)} asymmetric missing ball position(s) "
                                "within the BGA bounding grid."
                            ),
                        )
                    )

    # 5. 3-Tier Cross-Track Diff (Track A table vs Track B visual diagram)
    if visual_entries is not None:
        engine = diff_engine or ThreeTierDiffEngine()
        track_a = [
            TrackEntry(key=p.pin_number, value=p.pin_name, pages=list(p.source_pages)) for p in pins
        ]
        track_b = [
            TrackEntry(key=v.pin_number, value=v.pin_name, pages=[v.source_page])
            for v in visual_entries
        ]
        diff_entries = engine.diff(track_a, track_b)
        pin_by_key: dict[str, ComponentPin] = {normalize_pin_key(p.pin_number): p for p in pins}

        for entry in diff_entries:
            ver_status = _map_diff_status(entry.status)
            pin_obj = pin_by_key.get(entry.key)
            if pin_obj is not None:
                pin_obj.verification_status = ver_status
                pin_obj.diagram_pin_name = entry.track_b_value
                pin_obj.diagram_source_page = (
                    entry.track_b_pages[0] if entry.track_b_pages else None
                )

            if entry.status == DiffStatus.CONFLICT:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="DIAGRAM_CONFLICT",
                        subject_id=entry.key,
                        message=(
                            f"Pin {entry.key} name conflict: table='{entry.track_a_value}' "
                            f"vs diagram='{entry.track_b_value}'."
                        ),
                        pages=sorted(set(entry.track_a_pages + entry.track_b_pages)),
                    )
                )
            elif entry.status == DiffStatus.TRACK_A_ONLY:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.WARNING,
                        code="MISSING_IN_DIAGRAM",
                        subject_id=entry.key,
                        message=(
                            f"Pin {entry.key} ('{entry.track_a_value}') found in table "
                            "but missing in diagram."
                        ),
                        pages=list(entry.track_a_pages),
                    )
                )
            elif entry.status == DiffStatus.TRACK_B_ONLY:
                issues.append(
                    ValidationIssue(
                        severity=ValidationSeverity.ERROR,
                        code="MISSING_IN_TABLE",
                        subject_id=entry.key,
                        message=(
                            f"Pin {entry.key} ('{entry.track_b_value}') found in diagram "
                            "but missing in table."
                        ),
                        pages=list(entry.track_b_pages),
                    )
                )

    # 6. Basic Electrical Sanity Check
    if len(pins) >= 4:
        pin_types = {p.pin_type for p in pins}
        if PinType.POWER not in pin_types:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_POWER_PIN",
                    message="No POWER pin detected across the package.",
                )
            )
        if PinType.GROUND not in pin_types and PinType.EP not in pin_types:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_GROUND_PIN",
                    message="No GROUND (or ExposedPad) pin detected across the package.",
                )
            )

    verified_exact = sum(
        1 for p in pins if p.verification_status == VerificationStatus.VERIFIED_EXACT
    )
    verified_alias = sum(
        1 for p in pins if p.verification_status == VerificationStatus.VERIFIED_ALIAS
    )
    conflict_count = sum(1 for p in pins if p.verification_status == VerificationStatus.CONFLICT)
    error_count = sum(1 for i in issues if i.severity == ValidationSeverity.ERROR)
    warning_count = sum(1 for i in issues if i.severity == ValidationSeverity.WARNING)
    info_count = sum(1 for i in issues if i.severity == ValidationSeverity.INFO)

    report = ValidationReport(
        passed=(error_count == 0),
        expected_item_count=expected_count,
        actual_item_count=len(pins),
        verified_exact_count=verified_exact,
        verified_alias_count=verified_alias,
        conflict_count=conflict_count,
        error_count=error_count,
        warning_count=warning_count,
        info_count=info_count,
        issues=issues,
    )
    updated_result = result.model_copy(
        update={
            "package_family": family,
            "pins": pins,
            "validation": report,
        }
    )
    return (updated_result, report)
