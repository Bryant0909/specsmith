"""Gate 4: Stage 4 Deterministic Validation & Cross-Track Diff gate."""

from __future__ import annotations

from specsmith.config import GatePolicyMode
from specsmith.core.schemas import (
    GateCheckResult,
    GateStatus,
    RemediationAction,
    StageGateReport,
    ValidationReport,
    ValidationSeverity,
)
from specsmith.gates.base import MAX_AUDIT_IMAGES, BaseStageGate, build_audit_packet


class Stage4Gate(BaseStageGate):
    """Evaluates Stage 4 ValidationReport under policy_mode and emits backtrack/conflict packets."""

    stage = 4

    def evaluate(
        self,
        validation: ValidationReport,
        *,
        policy_mode: GatePolicyMode = "strict",
        conflict_roi_paths: list[str] | None = None,
    ) -> StageGateReport:
        checks: list[GateCheckResult] = [
            GateCheckResult(
                check_id=f"S4_{issue.code}",
                passed=(issue.severity != ValidationSeverity.ERROR),
                severity=issue.severity.value,
                message=issue.message,
                pages=list(issue.pages),
            )
            for issue in validation.issues
        ]

        if not checks:
            checks.append(
                GateCheckResult(
                    check_id="S4_ALL_RULES_PASSED",
                    passed=True,
                    severity="INFO",
                    message=f"All deterministic rules passed for {validation.actual_item_count} item(s).",
                )
            )

        total_items = max(1, validation.actual_item_count)
        risk = min(
            1.0,
            (validation.error_count * 0.25)
            + (validation.conflict_count / total_items)
            + (validation.warning_count * 0.05),
        )

        issue_codes = {i.code for i in validation.issues}
        remediation: RemediationAction | None = None
        if validation.error_count > 0:
            if "MISSING_PIN" in issue_codes:
                status = GateStatus.BACKTRACK if policy_mode != "audit_only" else GateStatus.WARN
                remediation = RemediationAction(
                    action="BACKTRACK",
                    target_stage=1,
                    reason="Missing pins detected; expand Stage 1 pin_def_pages incrementally.",
                )
            else:
                status = GateStatus.WARN if policy_mode == "audit_only" else GateStatus.FAIL
                remediation = RemediationAction(
                    action="ESCALATE",
                    target_stage=4,
                    reason="Validation errors/conflicts require ROI visual audit or human review.",
                )
        elif validation.warning_count > 0:
            status = GateStatus.WARN
        else:
            status = GateStatus.PASS

        return StageGateReport(
            stage=4,
            status=status,
            risk_score=round(risk, 4),
            checks=checks,
            metrics={
                "passed": validation.passed,
                "actual_items": validation.actual_item_count,
                "verified_exact": validation.verified_exact_count,
                "verified_alias": validation.verified_alias_count,
                "conflicts": validation.conflict_count,
                "errors": validation.error_count,
                "warnings": validation.warning_count,
            },
            remediation=remediation,
            audit_packet=build_audit_packet(
                stage=4,
                risk_score=risk,
                checks=checks,
                inspect_image_paths=(conflict_roi_paths or [])[:MAX_AUDIT_IMAGES],
                allowed_remediations=["backtrack_stage1_add_pages", "inspect_conflict_roi"],
            ),
        )
