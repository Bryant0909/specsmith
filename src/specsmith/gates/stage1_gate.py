"""Gate 1: Stage 1 Multi-Label Routing verification (covers M4-02)."""

from __future__ import annotations

from specsmith.core.schemas import (
    GateCheckResult,
    GateStatus,
    PreflightReport,
    RemediationAction,
    RoutingMode,
    RoutingReport,
    StageGateReport,
)
from specsmith.gates.base import BaseStageGate, build_audit_packet


class Stage1Gate(BaseStageGate):
    """Validates page bounds, non-empty required buckets, and multi-package disambiguation."""

    stage = 1

    def evaluate(
        self,
        routing: RoutingReport,
        preflight: PreflightReport,
        *,
        required_buckets: list[str] | None = None,
        target_package: str | None = None,
    ) -> StageGateReport:
        checks: list[GateCheckResult] = []
        risk = 0.0

        # 1. Verify all routed page numbers are strictly within 1..page_count
        out_of_bounds: list[int] = []
        for pages in routing.buckets.values():
            for pg in pages:
                if pg < 1 or pg > preflight.page_count:
                    out_of_bounds.append(pg)
        if out_of_bounds:
            checks.append(
                GateCheckResult(
                    check_id="S1_PAGE_BOUNDS",
                    passed=False,
                    severity="ERROR",
                    message=f"Routed page numbers out of bounds (1..{preflight.page_count}).",
                    pages=sorted(set(out_of_bounds)),
                )
            )
        else:
            checks.append(
                GateCheckResult(
                    check_id="S1_PAGE_BOUNDS",
                    passed=True,
                    severity="INFO",
                    message="All routed page numbers are within valid document bounds.",
                )
            )

        # 2. Required buckets non-empty check
        req = required_buckets or (
            ["all_pages"] if routing.routing_mode == RoutingMode.FULL_DOCUMENT else ["pin_def_pages"]
        )
        missing_buckets = [b for b in req if not routing.buckets.get(b)]
        if missing_buckets:
            risk = max(risk, 0.85)
            checks.append(
                GateCheckResult(
                    check_id="S1_REQUIRED_BUCKETS",
                    passed=False,
                    severity="ERROR",
                    message=f"Required routing bucket(s) empty: {missing_buckets}",
                )
            )
        else:
            checks.append(
                GateCheckResult(
                    check_id="S1_REQUIRED_BUCKETS",
                    passed=True,
                    severity="INFO",
                    message=f"All required buckets populated ({req}).",
                )
            )

        # 3. M4-02: Multi-package Fail-Fast check when target_package omitted
        detected_pkgs = list(routing.profile_metadata.get("detected_packages", []))
        if routing.profile_id == "datasheet.pinout":
            if target_package is None and len(detected_pkgs) > 1:
                risk = 1.0
                checks.append(
                    GateCheckResult(
                        check_id="S1_PACKAGE_AMBIGUOUS",
                        passed=False,
                        severity="ERROR",
                        message=(
                            f"Multiple packages detected ({detected_pkgs}); "
                            f"re-run with --param package={detected_pkgs[0]}"
                        ),
                    )
                )
            elif target_package and detected_pkgs:
                norm_target = target_package.upper().replace("-", "").replace(" ", "")
                if norm_target not in {p.upper() for p in detected_pkgs}:
                    risk = max(risk, 0.35)
                    checks.append(
                        GateCheckResult(
                            check_id="S1_PACKAGE_NOT_IN_DETECTED",
                            passed=True,
                            severity="WARNING",
                            message=(
                                f"Requested package '{target_package}' not directly in "
                                f"detected_packages={detected_pkgs[:8]}; proceeding with table matching."
                            ),
                        )
                    )

        # 4. Backfill routing transparency warning
        if "backfill" in routing.routing_method:
            risk = max(risk, 0.25)
            checks.append(
                GateCheckResult(
                    check_id="S1_KEYWORD_BACKFILL_USED",
                    passed=True,
                    severity="WARNING",
                    message=f"Routing used hybrid backfill ({routing.routing_method}); spot-check boundaries.",
                )
            )

        has_errors = any(not c.passed and c.severity == "ERROR" for c in checks)
        has_warnings = any(c.severity == "WARNING" for c in checks)

        remediation: RemediationAction | None = None
        if has_errors:
            status = GateStatus.FAIL
            remediation = RemediationAction(
                action="RETRY" if missing_buckets else "ABORT",
                target_stage=1,
                reason="Stage 1 failed required buckets or package disambiguation.",
            )
        elif has_warnings:
            status = GateStatus.WARN
        else:
            status = GateStatus.PASS

        return StageGateReport(
            stage=1,
            status=status,
            risk_score=round(risk, 4),
            checks=checks,
            metrics={
                "routing_method": routing.routing_method,
                "total_routed_pages": len({p for pgs in routing.buckets.values() for p in pgs}),
                "detected_packages_count": len(detected_pkgs),
            },
            remediation=remediation,
            audit_packet=build_audit_packet(
                stage=1,
                risk_score=risk,
                checks=checks,
                allowed_remediations=["add_pages_override", "specify_package_param"],
            ),
        )
