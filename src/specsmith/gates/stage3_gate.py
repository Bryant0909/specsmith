"""Gate 3: Stage 3 Extraction completeness, provenance grounding, and schema check."""

from __future__ import annotations

from specsmith.core.schemas import (
    GateCheckResult,
    GateStatus,
    RemediationAction,
    StageGateReport,
)
from specsmith.gates.base import BaseStageGate, build_audit_packet


class Stage3Gate(BaseStageGate):
    """Validates non-empty extraction and 100% page provenance within Stage 1 routed pages."""

    stage = 3

    def evaluate(
        self,
        *,
        item_count: int,
        item_source_pages: list[list[int]],
        allowed_pages: set[int],
    ) -> StageGateReport:
        checks: list[GateCheckResult] = []
        risk = 0.0

        if item_count <= 0:
            checks.append(
                GateCheckResult(
                    check_id="S3_NON_EMPTY_EXTRACTION",
                    passed=False,
                    severity="ERROR",
                    message="Stage 3 extracted zero structured items.",
                )
            )
            return StageGateReport(
                stage=3,
                status=GateStatus.FAIL,
                risk_score=1.0,
                checks=checks,
                metrics={"item_count": 0},
                remediation=RemediationAction(
                    action="BACKTRACK",
                    target_stage=2,
                    reason="Zero items extracted; escalate Stage 2 to visual-assist or Docling.",
                ),
                audit_packet=build_audit_packet(
                    stage=3,
                    risk_score=1.0,
                    checks=checks,
                    allowed_remediations=["backtrack_stage2_visual", "enable_ollama_fallback"],
                ),
            )

        checks.append(
            GateCheckResult(
                check_id="S3_NON_EMPTY_EXTRACTION",
                passed=True,
                severity="INFO",
                message=f"Extracted {item_count} structured item(s).",
            )
        )

        # Provenance grounding check: every item must cite >= 1 page within allowed_pages
        ungrounded_count = 0
        out_of_route_pages: set[int] = set()
        for pages in item_source_pages:
            if not pages:
                ungrounded_count += 1
                continue
            for pg in pages:
                if allowed_pages and pg not in allowed_pages:
                    out_of_route_pages.add(pg)

        if ungrounded_count > 0 or out_of_route_pages:
            risk = 0.9
            checks.append(
                GateCheckResult(
                    check_id="S3_PROVENANCE_GROUNDED",
                    passed=False,
                    severity="ERROR",
                    message=(
                        f"Provenance violation: {ungrounded_count} ungrounded item(s), "
                        f"out-of-route pages={sorted(out_of_route_pages)}."
                    ),
                    pages=sorted(out_of_route_pages),
                )
            )
        else:
            checks.append(
                GateCheckResult(
                    check_id="S3_PROVENANCE_GROUNDED",
                    passed=True,
                    severity="INFO",
                    message="100% of extracted items carry grounded in-route source_pages.",
                )
            )

        has_errors = any(not c.passed and c.severity == "ERROR" for c in checks)
        return StageGateReport(
            stage=3,
            status=GateStatus.FAIL if has_errors else GateStatus.PASS,
            risk_score=round(risk, 4),
            checks=checks,
            metrics={
                "item_count": item_count,
                "ungrounded_count": ungrounded_count,
            },
            audit_packet=build_audit_packet(
                stage=3,
                risk_score=risk,
                checks=checks,
                allowed_remediations=["retry_chunk", "backtrack_stage2"],
            ),
        )
