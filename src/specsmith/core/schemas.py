"""Domain-agnostic Pydantic v2 data contracts for the 6-stage SpecSmith pipeline."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class NormBBox(BaseModel):
    """Canonical normalized visual bounding box in [0.0, 1.0].

    Coordinate space: post-/Rotate, CropBox-relative, top-left origin (x right, y down).
    """

    x0: float = Field(..., ge=0.0, le=1.0)
    y0: float = Field(..., ge=0.0, le=1.0)
    x1: float = Field(..., ge=0.0, le=1.0)
    y1: float = Field(..., ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_ordering(self) -> NormBBox:
        if self.x0 > self.x1:
            raise ValueError(f"NormBBox x0 ({self.x0}) must be <= x1 ({self.x1})")
        if self.y0 > self.y1:
            raise ValueError(f"NormBBox y0 ({self.y0}) must be <= y1 ({self.y1})")
        return self

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def area(self) -> float:
        return self.width * self.height


class PageGeometry(BaseModel):
    """Physical geometry metadata of a PDF page for lossless coordinate conversion."""

    page_number: int = Field(..., ge=1)
    media_box: tuple[float, float, float, float]
    crop_box: tuple[float, float, float, float]
    rotation: Literal[0, 90, 180, 270] = 0
    user_unit: float = Field(default=1.0, gt=0.0)
    render_dpi: float = Field(default=300.0, gt=0.0)

    @model_validator(mode="after")
    def _check_boxes(self) -> PageGeometry:
        for name, box in (("media_box", self.media_box), ("crop_box", self.crop_box)):
            if box[2] <= box[0] or box[3] <= box[1]:
                raise ValueError(f"Invalid {name} dimensions: {box}")
        return self


class PageTypology(StrEnum):
    """Physical typology classification assigned per page in Stage 0."""

    NATIVE_VECTOR = "native_vector"
    SCANNED_RASTER = "scanned_raster"
    HYBRID_OVERLAY = "hybrid_overlay"
    GARBLED_CMAP = "garbled_cmap"
    VECTOR_OUTLINED = "vector_outlined"
    BLANK = "blank"


class EncryptionStatus(StrEnum):
    """Granular PDF encryption state."""

    NONE = "none"
    ENCRYPTED_PERMISSIONS_ONLY = "encrypted_permissions_only"
    ENCRYPTED_LOCKED = "encrypted_locked"


class PagePreflightInfo(BaseModel):
    """Forensic inspection summary for a single PDF page."""

    page_number: int = Field(..., ge=1)
    typology: PageTypology
    geometry: PageGeometry
    char_count: int = Field(default=0, ge=0)
    image_count: int = Field(default=0, ge=0)
    vector_path_count: int = Field(default=0, ge=0)
    garbled_char_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    has_hidden_ocg: bool = False
    has_suspicious_hidden_text: bool = False
    has_acroform: bool = False
    has_annotations: bool = False
    forbid_text_only_trust: bool = False


class PreflightReport(BaseModel):
    """Stage 0 output contract."""

    source_file: str
    source_sha256: str
    file_size_bytes: int = Field(..., ge=0)
    page_count: int = Field(..., ge=0)
    pdf_version: str | None = None
    encryption: EncryptionStatus = EncryptionStatus.NONE
    has_xfa: bool = False
    has_embedded_files: bool = False
    pages: list[PagePreflightInfo] = Field(default_factory=list)


class RoutingMode(StrEnum):
    """Strategy used by Stage 1 router."""

    FULL_DOCUMENT = "full_document"
    SELECTIVE_BUCKETS = "selective_buckets"


class RoutingReport(BaseModel):
    """Stage 1 output contract (multi-label page buckets)."""

    profile_id: str
    routing_mode: RoutingMode
    routing_method: str
    toc_page_offset: int | None = None
    buckets: dict[str, list[int]] = Field(default_factory=dict)
    profile_metadata: dict[str, Any] = Field(default_factory=dict)


class PageTelemetry(BaseModel):
    """Quality telemetry emitted per page in Stage 2."""

    page_number: int = Field(..., ge=1)
    table_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    geometry_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    rotated_text_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    empty_cell_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    column_variance: float = Field(default=0.0, ge=0.0)
    hidden_text_detected: bool = False
    require_visual_assist: bool = False


class DocumentPageIR(BaseModel):
    """Stage 2 Document Intermediate Representation (DIR) for a single page."""

    page_number: int = Field(..., ge=1)
    parser_id: str
    geometry: PageGeometry
    markdown: str = ""
    footnotes: list[str] = Field(default_factory=list)
    rendered_image_key: str | None = None
    telemetry: PageTelemetry


class GateStatus(StrEnum):
    """Decision status emitted by a Stage Gate."""

    PASS = "PASS"
    WARN = "WARN"
    RETRY = "RETRY"
    BACKTRACK = "BACKTRACK"
    FAIL = "FAIL"


class RemediationAction(BaseModel):
    """Typed remediation instruction for bounded retries or cross-stage backtracking."""

    action: Literal["RETRY", "BACKTRACK", "ESCALATE", "ABORT"]
    target_stage: int = Field(..., ge=0, le=5)
    affected_pages: list[int] = Field(default_factory=list)
    patch_overrides: dict[str, Any] = Field(default_factory=dict)
    reason: str


class GateCheckResult(BaseModel):
    """Single deterministic check result inside a StageGateReport."""

    check_id: str
    passed: bool
    severity: Literal["ERROR", "WARNING", "INFO"]
    message: str
    pages: list[int] = Field(default_factory=list)


class AgentAuditPacket(BaseModel):
    """Bounded context package emitted by Python gates for thin Agent SKILLs."""

    stage: int = Field(..., ge=0, le=5)
    risk_score: float = Field(default=0.0, ge=0.0, le=1.0)
    flagged_checks: list[GateCheckResult] = Field(default_factory=list)
    inspect_image_paths: list[str] = Field(default_factory=list, max_length=3)
    allowed_remediations: list[str] = Field(default_factory=list)


class StageGateReport(BaseModel):
    """Output contract for Gate 0..5 deterministic verification."""

    stage: int = Field(..., ge=0, le=5)
    status: GateStatus
    risk_score: float = Field(default=0.0, ge=0.0, le=1.0)
    checks: list[GateCheckResult] = Field(default_factory=list)
    metrics: dict[str, float | int | str | bool] = Field(default_factory=dict)
    remediation: RemediationAction | None = None
    audit_packet: AgentAuditPacket | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class GateDecision(BaseModel):
    """Immutable ledger entry authorizing progression from Stage N to Stage N+1."""

    run_id: str
    stage: int = Field(..., ge=0, le=5)
    verdict: Literal["PASS", "WARN_APPROVED", "FAIL"]
    decided_by: Literal["deterministic_gate", "agent_skill", "human"]
    gate_report_sha256: str
    evidence_summary: str
    committed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ValidationSeverity(StrEnum):
    """Severity of a Stage 4 deterministic validation issue."""

    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


class ValidationIssue(BaseModel):
    """Structured diagnostic issue emitted by Stage 4 validators."""

    severity: ValidationSeverity
    code: str
    subject_id: str | None = None
    message: str
    pages: list[int] = Field(default_factory=list)


class ValidationReport(BaseModel):
    """Domain-agnostic Stage 4 deterministic validation summary."""

    passed: bool
    expected_item_count: int | None = None
    actual_item_count: int = Field(..., ge=0)
    verified_exact_count: int = Field(default=0, ge=0)
    verified_alias_count: int = Field(default=0, ge=0)
    conflict_count: int = Field(default=0, ge=0)
    error_count: int = Field(default=0, ge=0)
    warning_count: int = Field(default=0, ge=0)
    info_count: int = Field(default=0, ge=0)
    issues: list[ValidationIssue] = Field(default_factory=list)


class AuditManifest(BaseModel):
    """Reproducible Stage 5 audit record tying outputs back to inputs and gates."""

    specsmith_version: str
    run_id: str
    profile_id: str
    profile_version: str
    source_file: str
    source_sha256: str
    cas_keys: dict[str, str] = Field(default_factory=dict)
    provider: str = "none"
    resolved_model_version: str | None = None
    prompt_sha256: str | None = None
    schema_sha256: str | None = None
    gate_statuses: dict[int, GateStatus] = Field(default_factory=dict)
    total_transitions: int = Field(default=0, ge=0)
    total_cost_usd: float = Field(default=0.0, ge=0.0)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
