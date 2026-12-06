"""DomainProfile abstract interface and entry_points-based plugin registry."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from specsmith.core.schemas import RoutingMode, ValidationReport

if TYPE_CHECKING:
    from specsmith.core.cache import SpecSmithCache
    from specsmith.core.router import BucketRule
    from specsmith.core.schemas import PreflightReport, RoutingReport
    from specsmith.parsers.base import TableParseResult
    from specsmith.providers.base import BaseLLMProvider, LLMGenerationMeta


class SheetSpec(BaseModel):
    """Profile-defined tabular worksheet specification for Stage 5 Excel export."""

    name: str = Field(..., min_length=1, max_length=31)
    headers: list[str]
    rows: list[list[Any]] = Field(default_factory=list)
    status_column_index: int | None = Field(default=None, ge=0)
    freeze_panes: str = "A2"
    auto_filter: bool = True


class EmptyParams(BaseModel):
    """Default empty parameter model for profiles without extra CLI parameters."""


class BaseDomainProfile(ABC):
    """Contract implemented by all pluggable SpecSmith domain profiles."""

    profile_id: str
    version: str = "0.1.0"
    description: str = ""
    routing_mode: RoutingMode = RoutingMode.SELECTIVE_BUCKETS
    params_model: type[BaseModel] = EmptyParams
    result_model: type[BaseModel] = EmptyParams
    primary_sheet_name: str = "Extracted_Data"

    def parse_params(self, raw_params: Mapping[str, Any] | None = None) -> BaseModel:
        """Validate generic CLI `--param key=value` pairs against this profile's schema."""
        return self.params_model.model_validate(dict(raw_params or {}))

    def bucket_rules(self) -> list[BucketRule] | None:
        """Optional Stage 1 bucket routing rules for SELECTIVE_BUCKETS profiles."""
        return None

    def extract_from_tables(
        self,
        *,
        pdf_path: Path,
        preflight: PreflightReport,
        routing: RoutingReport,
        parsed_tables: list[TableParseResult],
        params: BaseModel | None = None,
        provider: BaseLLMProvider | None = None,
        cache: SpecSmithCache | None = None,
    ) -> tuple[BaseModel, list[LLMGenerationMeta]]:
        """Execute Stage 3 structured extraction for this domain profile."""
        raise NotImplementedError(
            f"Profile '{self.profile_id}' uses a specialized pipeline or does not implement extract_from_tables()."
        )

    def item_provenance_pages(self, result: BaseModel) -> list[list[int]]:
        """Return per-item source page lists for Stage 3 Gate provenance verification."""
        return []

    def expected_item_count(self, result: BaseModel) -> int:
        """Return primary extracted item count for Stage 5 export verification."""
        return len(self.item_provenance_pages(result))

    @abstractmethod
    def validate_extraction(
        self,
        result: BaseModel,
        params: BaseModel | None = None,
    ) -> ValidationReport:
        """Execute Stage 4 deterministic domain validation rules (0 LLM)."""

    def to_tabular_views(
        self,
        result: BaseModel,
        validation: ValidationReport,
    ) -> list[SheetSpec]:
        """Optional tabular worksheet definitions consumed by Stage 5 ExcelTableBuilder."""
        return []


class ProfileNotFoundError(KeyError):
    """Raised when requesting an unregistered profile ID."""


class ProfileRegistry:
    """Registry supporting built-in profiles and third-party Python entry points."""

    ENTRY_POINT_GROUP = "specsmith.profiles"

    def __init__(self) -> None:
        self._profiles: dict[str, type[BaseDomainProfile]] = {}

    def register(self, profile_cls: type[BaseDomainProfile]) -> None:
        if not profile_cls.profile_id:
            raise ValueError(f"Profile {profile_cls.__name__} must declare a non-empty profile_id")
        self._profiles[profile_cls.profile_id] = profile_cls

    def discover_entry_points(self) -> None:
        """Load installed third-party profiles registered under [specsmith.profiles]."""
        for ep in entry_points(group=self.ENTRY_POINT_GROUP):
            loaded = ep.load()
            if isinstance(loaded, type) and issubclass(loaded, BaseDomainProfile):
                self._profiles[ep.name] = loaded

    def get(self, profile_id: str) -> BaseDomainProfile:
        if profile_id not in self._profiles:
            available = ", ".join(sorted(self._profiles)) or "(none)"
            raise ProfileNotFoundError(
                f"Unknown profile '{profile_id}'. Available profiles: {available}"
            )
        return self._profiles[profile_id]()

    def list_profiles(self) -> list[str]:
        return sorted(self._profiles)
