"""Reusable 3-Tier Cross-Track Diff Engine (Exact / Alias-or-Prefix / Conflict)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from enum import StrEnum

from pydantic import BaseModel, Field

_SEPARATORS_RE = re.compile(r"[\s_\-/()\[\],]+")
_BOUNDARY_CHARS: frozenset[str] = frozenset({"-", "/", "_", " ", "(", "[", ","})
_TRAILING_RAIL_INDEX_RE = re.compile(r"^([A-Z]+?)_?(\d+)$")

DEFAULT_HARDWARE_ALIAS_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"VSS", "GND", "DGND", "VSSIO", "GNDIO", "VSSCORE"}),
    frozenset({"VSSA", "AGND", "GNDA", "AVSS"}),
    frozenset({"VDD", "VCC", "DVDD", "VDDIO", "VDDCORE"}),
    frozenset({"VDDA", "AVDD", "VCCA", "AVCC"}),
    frozenset({"VBAT", "VBACKUP"}),
    frozenset({"NRST", "RESET", "RST", "NRESET", "RESETN", "XRES"}),
    frozenset({"NC", "DNC", "NOCONNECT", "N.C.", "N.C"}),
    frozenset({"EP", "EPAD", "EXPOSEDPAD", "THERMALPAD", "PAD", "DAP", "TPAD"}),
)

DEFAULT_INDEXED_RAIL_BASES: frozenset[str] = frozenset(
    {"VDD", "VSS", "VCC", "GND", "VDDA", "VSSA", "AVDD", "AVSS", "VDDIO", "VSSIO", "NC"}
)


class DiffStatus(StrEnum):
    """Three-tier match classification between Track A and Track B."""

    VERIFIED_EXACT = "VERIFIED_EXACT"
    VERIFIED_ALIAS = "VERIFIED_ALIAS"
    CONFLICT = "CONFLICT"
    TRACK_A_ONLY = "TRACK_A_ONLY"
    TRACK_B_ONLY = "TRACK_B_ONLY"
    UNVERIFIED = "UNVERIFIED"


class TrackEntry(BaseModel):
    """Single normalized record from either Track A (e.g. table) or Track B (e.g. diagram)."""

    key: str
    value: str
    pages: list[int] = Field(default_factory=list)


class DiffEntry(BaseModel):
    """Comparison outcome for a single key across Track A and Track B."""

    key: str
    track_a_value: str | None = None
    track_b_value: str | None = None
    status: DiffStatus
    track_a_pages: list[int] = Field(default_factory=list)
    track_b_pages: list[int] = Field(default_factory=list)
    note: str | None = None


def normalize_identifier(value: str) -> str:
    """Case-fold, unify Unicode minus/dash variants, and collapse whitespace using NFKC."""
    normalized = unicodedata.normalize("NFKC", value).strip().upper()
    normalized = re.sub(r"[\u2212\u2013\u2014]", "-", normalized)
    return re.sub(r"\s+", " ", normalized)


def strip_separators(value: str) -> str:
    """Remove common punctuation separators for alias comparison."""
    return _SEPARATORS_RE.sub("", normalize_identifier(value)).replace(".", "")


def normalize_pin_key(key: str) -> str:
    """Canonicalize pin/ball identifiers (e.g. '01' -> '1', 'a01' -> 'A1', 'ep' -> 'EP')."""
    cleaned = unicodedata.normalize("NFKC", key).strip().upper()
    if cleaned.isdigit():
        return str(int(cleaned))
    bga_match = re.fullmatch(r"([A-Z]{1,2})0*(\d+)", cleaned)
    if bga_match:
        return f"{bga_match.group(1)}{int(bga_match.group(2))}"
    return cleaned


class ThreeTierDiffEngine:
    """Full-outer-join comparator reducing false conflicts while strictly catching real mismatches."""

    def __init__(
        self,
        *,
        alias_groups: tuple[frozenset[str], ...] = DEFAULT_HARDWARE_ALIAS_GROUPS,
        indexed_rail_bases: frozenset[str] = DEFAULT_INDEXED_RAIL_BASES,
        allow_prefix_match: bool = True,
        key_normalizer: Callable[[str], str] = normalize_pin_key,
    ) -> None:
        self._alias_groups: list[frozenset[str]] = [
            frozenset(strip_separators(alias) for alias in group) for group in alias_groups
        ]
        self._indexed_rail_bases = frozenset(strip_separators(b) for b in indexed_rail_bases)
        self._allow_prefix_match = allow_prefix_match
        self._key_normalizer = key_normalizer

    def _same_alias_group(self, compact_a: str, compact_b: str) -> bool:
        return any(compact_a in group and compact_b in group for group in self._alias_groups)

    def _strip_rail_index(self, compact: str) -> str:
        match = _TRAILING_RAIL_INDEX_RE.fullmatch(compact)
        if match and match.group(1) in self._indexed_rail_bases:
            return match.group(1)
        return compact

    def _is_boundary_prefix_match(self, norm_a: str, norm_b: str) -> bool:
        """Allow `PA0` <-> `PA0-WKUP` or `PA0/ADC1_IN0`, but REJECT `PA1` <-> `PA10`."""
        short, long = (norm_a, norm_b) if len(norm_a) <= len(norm_b) else (norm_b, norm_a)
        if not short or not long.startswith(short):
            return False
        if len(short) == len(long):
            return True
        next_char = long[len(short)]
        return next_char in _BOUNDARY_CHARS

    def compare_values(self, value_a: str, value_b: str) -> tuple[DiffStatus, str | None]:
        """Classify a pair of non-empty values into VERIFIED_EXACT, VERIFIED_ALIAS, or CONFLICT."""
        norm_a = normalize_identifier(value_a)
        norm_b = normalize_identifier(value_b)
        if norm_a == norm_b:
            return (DiffStatus.VERIFIED_EXACT, None)

        compact_a = strip_separators(value_a)
        compact_b = strip_separators(value_b)
        if compact_a == compact_b:
            return (DiffStatus.VERIFIED_ALIAS, "Separator/punctuation normalization match")

        if self._same_alias_group(compact_a, compact_b):
            return (DiffStatus.VERIFIED_ALIAS, f"Alias match ({value_a} <-> {value_b})")

        rail_a = self._strip_rail_index(compact_a)
        rail_b = self._strip_rail_index(compact_b)
        if rail_a == rail_b or self._same_alias_group(rail_a, rail_b):
            return (DiffStatus.VERIFIED_ALIAS, f"Indexed power/ground rail match ({value_a} <-> {value_b})")

        if self._allow_prefix_match and self._is_boundary_prefix_match(norm_a, norm_b):
            return (DiffStatus.VERIFIED_ALIAS, f"Boundary prefix match ({value_a} <-> {value_b})")

        return (DiffStatus.CONFLICT, f"Value mismatch: '{value_a}' vs '{value_b}'")

    def diff(
        self,
        track_a: list[TrackEntry],
        track_b: list[TrackEntry],
    ) -> list[DiffEntry]:
        """Execute deterministic full outer join between Track A and Track B."""
        map_a: dict[str, TrackEntry] = {}
        for entry in track_a:
            key = self._key_normalizer(entry.key)
            if key not in map_a:
                map_a[key] = entry

        map_b: dict[str, TrackEntry] = {}
        for entry in track_b:
            key = self._key_normalizer(entry.key)
            if key not in map_b:
                map_b[key] = entry

        ordered_keys: list[str] = list(map_a.keys())
        for key in map_b:
            if key not in map_a:
                ordered_keys.append(key)

        results: list[DiffEntry] = []
        for key in ordered_keys:
            item_a = map_a.get(key)
            item_b = map_b.get(key)
            if item_a is not None and item_b is not None:
                status, note = self.compare_values(item_a.value, item_b.value)
                results.append(
                    DiffEntry(
                        key=key,
                        track_a_value=item_a.value,
                        track_b_value=item_b.value,
                        status=status,
                        track_a_pages=list(item_a.pages),
                        track_b_pages=list(item_b.pages),
                        note=note,
                    )
                )
            elif item_a is not None:
                results.append(
                    DiffEntry(
                        key=key,
                        track_a_value=item_a.value,
                        track_b_value=None,
                        status=DiffStatus.TRACK_A_ONLY,
                        track_a_pages=list(item_a.pages),
                        note="Present in Track A only",
                    )
                )
            elif item_b is not None:
                results.append(
                    DiffEntry(
                        key=key,
                        track_a_value=None,
                        track_b_value=item_b.value,
                        status=DiffStatus.TRACK_B_ONLY,
                        track_b_pages=list(item_b.pages),
                        note="Present in Track B only",
                    )
                )
        return results
