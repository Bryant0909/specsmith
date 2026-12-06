"""Comprehensive offline unit tests for 3-Tier Diff and `datasheet.pinout` Stage 4 validator."""

from __future__ import annotations

import pytest

from specsmith.core.schemas import ValidationSeverity
from specsmith.profiles.base import ProfileNotFoundError, ProfileRegistry
from specsmith.profiles.datasheet_pinout.profile import DatasheetPinoutProfile
from specsmith.profiles.datasheet_pinout.rules import (
    JEDEC_BGA_ALPHABET,
    bga_row_to_index,
    parse_package_spec,
    validate_bga_row_letters,
    validate_pinout,
)
from specsmith.profiles.datasheet_pinout.schemas import (
    AlternateFunction,
    ComponentPin,
    DatasheetPinoutResult,
    PackageFamily,
    PinType,
    VerificationStatus,
    VisualPinEntry,
)
from specsmith.validators.diff import DiffStatus, ThreeTierDiffEngine, TrackEntry


def _make_linear_pins(
    count: int,
    *,
    skip: set[int] | None = None,
    extra: list[ComponentPin] | None = None,
) -> list[ComponentPin]:
    skip_set = skip or set()
    pins: list[ComponentPin] = []
    for idx in range(1, count + 1):
        if idx in skip_set:
            continue
        if idx == 1:
            pin_type, name = PinType.POWER, "VDD_1"
        elif idx == 2:
            pin_type, name = PinType.GROUND, "VSS_1"
        else:
            pin_type, name = PinType.IO, f"PA{idx - 3}"
        pins.append(
            ComponentPin(
                pin_number=str(idx),
                pin_name=name,
                pin_type=pin_type,
                source_pages=[45],
            )
        )
    if extra:
        pins.extend(extra)
    return pins


def _make_bga_pins(
    rows: list[str],
    cols: list[int],
    *,
    omit: set[tuple[str, int]] | None = None,
) -> list[ComponentPin]:
    omit_set = omit or set()
    pins: list[ComponentPin] = []
    idx = 0
    for r in rows:
        for c in cols:
            if (r, c) in omit_set:
                continue
            if idx == 0:
                pin_type, name = PinType.POWER, "VDD"
            elif idx == 1:
                pin_type, name = PinType.GROUND, "VSS"
            else:
                pin_type, name = PinType.IO, f"IO_{r}{c}"
            pins.append(
                ComponentPin(
                    pin_number=f"{r}{c}",
                    pin_name=name,
                    pin_type=pin_type,
                    source_pages=[60],
                )
            )
            idx += 1
    return pins


def _result(package_name: str, pins: list[ComponentPin]) -> DatasheetPinoutResult:
    return DatasheetPinoutResult(
        part_number="STM32TEST",
        manufacturer="ACME",
        package_name=package_name,
        source_file="demo.pdf",
        source_sha256="0" * 64,
        pins=pins,
    )


# --- Package parsing & JEDEC helper tests ---


@pytest.mark.parametrize(
    ("pkg", "expected_family", "expected_count"),
    [
        ("LQFP64", PackageFamily.LQFP, 64),
        ("VQFN-48", PackageFamily.QFN, 48),
        ("UFQFPN32", PackageFamily.QFN, 32),
        ("WDFN8", PackageFamily.DFN, 8),
        ("TFBGA216", PackageFamily.BGA, 216),
        ("WLCSP64", PackageFamily.WLCSP, 64),
        ("SOIC-8", PackageFamily.SOIC, 8),
        ("TSSOP20", PackageFamily.TSSOP, 20),
        ("PDIP16", PackageFamily.DIP, 16),
        ("8-lead SOIC", PackageFamily.SOIC, 8),
        ("48-lead, 7 mm x 7 mm LFCSP", PackageFamily.QFN, 48),
        ("SOT23-5", PackageFamily.SOT, 5),
        ("LGA-14", PackageFamily.LGA, 14),
        ("WSON-8", PackageFamily.SON, 8),
        ("TO-220", PackageFamily.TO, None),
        ("CUSTOM", PackageFamily.OTHER, None),
    ],
)
def test_parse_package_spec(
    pkg: str, expected_family: PackageFamily, expected_count: int | None
) -> None:
    assert parse_package_spec(pkg) == (expected_family, expected_count)


def test_bga_row_indexing_single_and_double_letter() -> None:
    assert bga_row_to_index("A") == 0
    assert bga_row_to_index("Y") == 19
    assert bga_row_to_index("AA") == 20
    assert bga_row_to_index("AB") == 21
    assert validate_bga_row_letters("AA") == (True, [])
    assert validate_bga_row_letters("I") == (False, ["I"])
    assert validate_bga_row_letters("AO") == (False, ["O"])
    assert validate_bga_row_letters("SX") == (False, ["S", "X"])


# --- LQFP linear sequence & duplicate tests ---


def test_lqfp64_valid_passes_cleanly() -> None:
    res = _result("LQFP64", _make_linear_pins(64))
    updated, report = validate_pinout(res)
    assert report.passed is True
    assert report.expected_item_count == 64
    assert report.actual_item_count == 64
    assert report.error_count == 0
    assert updated.package_family == PackageFamily.LQFP


def test_lqfp64_missing_pin_32_and_duplicate_pin_15() -> None:
    dup_pin15 = ComponentPin(
        pin_number="15", pin_name="PA12", pin_type=PinType.IO, source_pages=[46]
    )
    pins = _make_linear_pins(64, skip={32}, extra=[dup_pin15])
    _, report = validate_pinout(_result("LQFP64", pins))

    assert report.passed is False
    codes = {issue.code for issue in report.issues}
    assert "MISSING_PIN" in codes
    assert "DUPLICATE_PIN" in codes
    dup_issue = next(i for i in report.issues if i.code == "DUPLICATE_PIN")
    assert dup_issue.subject_id == "15"
    assert dup_issue.pages == [45, 46]


def test_linear_package_invalid_and_out_of_range_pins() -> None:
    pins = _make_linear_pins(
        8,
        skip={7, 8},
        extra=[
            ComponentPin(pin_number="99", pin_name="PA99", pin_type=PinType.IO, source_pages=[10]),
            ComponentPin(pin_number="A1", pin_name="BAD", pin_type=PinType.IO, source_pages=[10]),
        ],
    )
    _, report = validate_pinout(_result("SOIC8", pins))
    codes = {i.code for i in report.issues}
    assert "OUT_OF_RANGE_PIN" in codes
    assert "INVALID_LINEAR_PIN" in codes
    assert "MISSING_PIN" in codes


# --- QFN + Exposed Pad (EP) tests ---


def test_qfn48_with_49th_exposed_pad_passes_with_info() -> None:
    ep_pin = ComponentPin(
        pin_number="49",
        pin_name="EP",
        pin_type=PinType.EP,
        source_pages=[30],
    )
    pins = _make_linear_pins(48, extra=[ep_pin])
    _, report = validate_pinout(_result("QFN48", pins))

    assert report.passed is True
    assert report.actual_item_count == 49
    assert report.error_count == 0
    assert any(
        i.code == "EXPOSED_PAD_DETECTED" and i.severity == ValidationSeverity.INFO
        for i in report.issues
    )


def test_qfn48_with_named_ep_label_passes() -> None:
    ep_pin = ComponentPin(
        pin_number="EP",
        pin_name="Thermal Pad (GND)",
        pin_type=PinType.GROUND,
        source_pages=[31],
    )
    pins = _make_linear_pins(48, extra=[ep_pin])
    _, report = validate_pinout(_result("VQFN48", pins))
    assert report.passed is True
    assert report.error_count == 0


def test_lqfp48_extra_49th_pin_fails_count_mismatch() -> None:
    extra_pin = ComponentPin(
        pin_number="49", pin_name="EXTRA", pin_type=PinType.IO, source_pages=[12]
    )
    pins = _make_linear_pins(48, extra=[extra_pin])
    _, report = validate_pinout(_result("LQFP48", pins))
    assert report.passed is False
    codes = {i.code for i in report.issues}
    assert "PIN_COUNT_MISMATCH" in codes
    assert "OUT_OF_RANGE_PIN" in codes


# --- JEDEC BGA tests (forbidden letters, double-letter rows, depopulated center/corners, gaps) ---


def test_bga_rejects_jedec_forbidden_letters_and_bad_format() -> None:
    pins = [
        ComponentPin(pin_number="A1", pin_name="VDD", pin_type=PinType.POWER, source_pages=[50]),
        ComponentPin(pin_number="A2", pin_name="VSS", pin_type=PinType.GROUND, source_pages=[50]),
        ComponentPin(pin_number="I1", pin_name="PA0", pin_type=PinType.IO, source_pages=[50]),
        ComponentPin(pin_number="O5", pin_name="PA1", pin_type=PinType.IO, source_pages=[50]),
        ComponentPin(pin_number="Q2", pin_name="PA2", pin_type=PinType.IO, source_pages=[50]),
        ComponentPin(pin_number="SA1", pin_name="PA3", pin_type=PinType.IO, source_pages=[50]),
        ComponentPin(pin_number="A0", pin_name="PA4", pin_type=PinType.IO, source_pages=[50]),
        ComponentPin(pin_number="BAD!", pin_name="PA5", pin_type=PinType.IO, source_pages=[50]),
    ]
    _, report = validate_pinout(_result("UFBGA8", pins))
    assert report.passed is False
    forbidden_issues = [i for i in report.issues if i.code == "BGA_FORBIDDEN_LETTER"]
    assert len(forbidden_issues) == 4
    assert sum(1 for i in report.issues if i.code == "INVALID_BGA_COORD") == 2


def test_bga_depopulated_center_is_info_not_error() -> None:
    # 4x4 grid (A..D x 1..4) with inner 2x2 center (B2, B3, C2, C3) depopulated -> 12 balls
    rows = ["A", "B", "C", "D"]
    cols = [1, 2, 3, 4]
    center = {("B", 2), ("B", 3), ("C", 2), ("C", 3)}
    pins = _make_bga_pins(rows, cols, omit=center)
    _, report = validate_pinout(_result("LFBGA12", pins))

    assert report.passed is True
    assert report.error_count == 0
    assert report.warning_count == 0
    assert any(
        i.code == "BGA_DEPOPULATED_CENTER" and i.severity == ValidationSeverity.INFO
        for i in report.issues
    )


def test_bga_depopulated_corners_is_info() -> None:
    rows = ["A", "B", "C", "D"]
    cols = [1, 2, 3, 4]
    corners = {("A", 1), ("A", 4), ("D", 1), ("D", 4)}
    pins = _make_bga_pins(rows, cols, omit=corners)
    _, report = validate_pinout(_result("TFBGA12", pins))
    assert report.passed is True
    assert any(i.code == "BGA_DEPOPULATED_CORNERS" for i in report.issues)


def test_bga_asymmetric_gap_emits_warning() -> None:
    rows = ["A", "B", "C", "D"]
    cols = [1, 2, 3, 4]
    pins = _make_bga_pins(rows, cols, omit={("B", 2)})
    _, report = validate_pinout(_result("UFBGA15", pins))
    assert report.passed is True
    assert report.warning_count == 1
    assert any(i.code == "BGA_ASYMMETRIC_GAP" for i in report.issues)


def test_bga_large_double_letter_rows_pass() -> None:
    # 21 rows (A..Y, AA) x 2 cols = 42 balls
    rows = [*list(JEDEC_BGA_ALPHABET), "AA"]
    pins = _make_bga_pins(rows, [1, 2])
    _, report = validate_pinout(_result("FBGA42", pins))
    assert report.passed is True
    assert report.error_count == 0


# --- 3-Tier Cross-Track Diff tests ---


def test_three_tier_diff_engine_exact_alias_prefix_and_pa1_vs_pa10_conflict() -> None:
    engine = ThreeTierDiffEngine()

    assert engine.compare_values("PA0", "pa0")[0] == DiffStatus.VERIFIED_EXACT
    assert engine.compare_values("VDDA", "V_DDA")[0] == DiffStatus.VERIFIED_ALIAS
    assert engine.compare_values("VSS", "GND")[0] == DiffStatus.VERIFIED_ALIAS
    assert engine.compare_values("VDD_1", "VDD")[0] == DiffStatus.VERIFIED_ALIAS
    assert engine.compare_values("NC", "N.C.")[0] == DiffStatus.VERIFIED_ALIAS
    assert engine.compare_values("PA0", "PA0-WKUP")[0] == DiffStatus.VERIFIED_ALIAS
    assert engine.compare_values("PA0/ADC1_IN0", "PA0")[0] == DiffStatus.VERIFIED_ALIAS

    # CRITICAL: PA1 vs PA10 must NEVER be treated as a prefix alias!
    assert engine.compare_values("PA1", "PA10")[0] == DiffStatus.CONFLICT
    assert engine.compare_values("PB2", "PC2")[0] == DiffStatus.CONFLICT


def test_pinout_cross_validation_diff_marks_exact_alias_conflict_and_missing() -> None:
    pins = [
        ComponentPin(pin_number="1", pin_name="VDD_1", pin_type=PinType.POWER, source_pages=[45]),
        ComponentPin(pin_number="2", pin_name="VSS", pin_type=PinType.GROUND, source_pages=[45]),
        ComponentPin(pin_number="3", pin_name="PA0-WKUP", pin_type=PinType.IO, source_pages=[45]),
        ComponentPin(pin_number="4", pin_name="PA1", pin_type=PinType.IO, source_pages=[45]),
        ComponentPin(pin_number="5", pin_name="PB0", pin_type=PinType.IO, source_pages=[45]),
        ComponentPin(pin_number="6", pin_name="PB1", pin_type=PinType.IO, source_pages=[45]),
    ]
    visual = [
        VisualPinEntry(pin_number="01", pin_name="VDD", source_page=18),      # ALIAS
        VisualPinEntry(pin_number="2", pin_name="gnd", source_page=18),       # ALIAS
        VisualPinEntry(pin_number="3", pin_name="PA0", source_page=18),       # ALIAS (prefix)
        VisualPinEntry(pin_number="4", pin_name="PA10", source_page=18),      # CONFLICT!
        VisualPinEntry(pin_number="5", pin_name="PB0", source_page=18),       # EXACT
        # Pin 6 omitted from diagram -> TABLE_ONLY (WARNING)
        VisualPinEntry(pin_number="7", pin_name="PC13", source_page=18),      # DIAGRAM_ONLY (ERROR)
    ]

    updated, report = validate_pinout(_result("LQFP6", pins), visual_entries=visual)

    assert report.passed is False
    assert report.verified_exact_count == 1
    assert report.verified_alias_count == 3
    assert report.conflict_count == 1

    statuses = {p.pin_number: p.verification_status for p in updated.pins}
    assert statuses["1"] == VerificationStatus.VERIFIED_ALIAS
    assert statuses["2"] == VerificationStatus.VERIFIED_ALIAS
    assert statuses["3"] == VerificationStatus.VERIFIED_ALIAS
    assert statuses["4"] == VerificationStatus.CONFLICT
    assert statuses["5"] == VerificationStatus.VERIFIED_EXACT
    assert statuses["6"] == VerificationStatus.TABLE_ONLY

    conflict_issue = next(i for i in report.issues if i.code == "DIAGRAM_CONFLICT")
    assert conflict_issue.subject_id == "4"
    assert conflict_issue.pages == [18, 45]
    assert any(i.code == "MISSING_IN_DIAGRAM" and i.subject_id == "6" for i in report.issues)
    assert any(i.code == "MISSING_IN_TABLE" and i.subject_id == "7" for i in report.issues)


# --- Provenance, Electrical Sanity, ProfileRegistry & Tabular Views ---


def test_missing_provenance_and_electrical_sanity_errors() -> None:
    pins = [
        ComponentPin(pin_number=str(i), pin_name=f"PA{i}", pin_type=PinType.IO, source_pages=[])
        for i in range(1, 5)
    ]
    _, report = validate_pinout(_result("SOIC4", pins))
    codes = {i.code for i in report.issues}
    assert "MISSING_PROVENANCE" in codes
    assert "MISSING_POWER_PIN" in codes
    assert "MISSING_GROUND_PIN" in codes


def test_profile_registry_and_tabular_views() -> None:
    registry = ProfileRegistry()
    registry.register(DatasheetPinoutProfile)
    assert registry.list_profiles() == ["datasheet.pinout"]

    profile = registry.get("datasheet.pinout")
    params = profile.parse_params({"package": "LQFP4", "use_visual_check": False})
    assert params.model_dump() == {"package": "LQFP4", "use_visual_check": False}

    pins = _make_linear_pins(4)
    pins[2].alternate_functions.append(
        AlternateFunction(af_index="AF7", function_name="USART1_TX", peripheral_group="UART")
    )
    res = _result("LQFP4", pins)
    validation = profile.validate_extraction(res, params)
    assert validation.passed is True

    sheets = profile.to_tabular_views(res, validation)
    assert [s.name for s in sheets] == ["Pinout_Table", "Alternate_Functions"]
    assert len(sheets[0].rows) == 4
    assert len(sheets[1].rows) == 1
    assert sheets[1].rows[0][3] == "USART1_TX"

    with pytest.raises(ProfileNotFoundError):
        registry.get("nonexistent.profile")


def test_diff_engine_track_b_only_standalone() -> None:
    engine = ThreeTierDiffEngine()
    diffs = engine.diff(
        [TrackEntry(key="1", value="PA0", pages=[1])],
        [
            TrackEntry(key="1", value="PA0", pages=[2]),
            TrackEntry(key="2", value="PA1", pages=[2]),
        ],
    )
    assert [d.status for d in diffs] == [DiffStatus.VERIFIED_EXACT, DiffStatus.TRACK_B_ONLY]
