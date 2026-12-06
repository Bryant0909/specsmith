"""Base contracts and helpers for Stage 0..5 deterministic verification gates (SSoT)."""

from __future__ import annotations

from abc import ABC
from typing import Literal

from specsmith.config import GatePolicyMode
from specsmith.core.cache import sha256_bytes
from specsmith.core.schemas import (
    AgentAuditPacket,
    GateCheckResult,
    GateDecision,
    GateStatus,
    StageGateReport,
)

MAX_AUDIT_IMAGES = 3


def compute_report_sha256(report: StageGateReport) -> str:
    """Compute canonical SHA-256 fingerprint of a StageGateReport for ledger binding."""
    return sha256_bytes(report.model_dump_json().encode())


def build_audit_packet(
    *,
    stage: int,
    risk_score: float,
    checks: list[GateCheckResult],
    inspect_image_paths: list[str] | None = None,
    allowed_remediations: list[str] | None = None,
) -> AgentAuditPacket | None:
    """Build a bounded AgentAuditPacket (max K=3 images) whenever risk > 0 or checks failed."""
    flagged = [c for c in checks if not c.passed or c.severity in ("ERROR", "WARNING")]
    if not flagged and risk_score <= 0.0:
        return None
    bounded_images = list(inspect_image_paths or [])[:MAX_AUDIT_IMAGES]
    return AgentAuditPacket(
        stage=stage,
        risk_score=round(min(1.0, max(0.0, risk_score)), 4),
        flagged_checks=flagged,
        inspect_image_paths=bounded_images,
        allowed_remediations=list(allowed_remediations or []),
    )


def build_auto_decision(
    *,
    run_id: str,
    report: StageGateReport,
    policy_mode: GatePolicyMode = "strict",
) -> GateDecision:
    """Produce a deterministic GateDecision bound to report SHA-256 under the active policy."""
    verdict: Literal["PASS", "WARN_APPROVED", "FAIL"]
    if report.status == GateStatus.PASS:
        verdict = "PASS"
    elif report.status == GateStatus.WARN or policy_mode == "audit_only":
        verdict = "WARN_APPROVED"
    else:
        verdict = "FAIL"

    failed_ids = [c.check_id for c in report.checks if not c.passed]
    summary = (
        f"Stage {report.stage} deterministic gate status={report.status.value} "
        f"(risk={report.risk_score:.2f}, failed_checks={failed_ids})"
    )
    return GateDecision(
        run_id=run_id,
        stage=report.stage,
        verdict=verdict,
        decided_by="deterministic_gate",
        gate_report_sha256=compute_report_sha256(report),
        evidence_summary=summary,
    )


class BaseStageGate(ABC):
    """Base marker for Stage 0..5 deterministic gate classes."""

    stage: int
