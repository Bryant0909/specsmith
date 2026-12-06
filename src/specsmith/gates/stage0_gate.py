"""Gate 0: Stage 0 Preflight & Security Guardrails verification (covers M4-03)."""

from __future__ import annotations

from specsmith.core.schemas import (
    EncryptionStatus,
    GateCheckResult,
    GateStatus,
    PageTypology,
    PreflightReport,
    RemediationAction,
    StageGateReport,
)
from specsmith.gates.base import BaseStageGate, build_audit_packet


class Stage0Gate(BaseStageGate):
    """Verifies PDF integrity, encryption, non-vector pages, and prompt-injection signals."""

    stage = 0

    def evaluate(self, preflight: PreflightReport) -> StageGateReport:
        checks: list[GateCheckResult] = []
        risk = 0.0

        # 1. Hard encryption lock check
        if preflight.encryption == EncryptionStatus.ENCRYPTED_LOCKED:
            checks.append(
                GateCheckResult(
                    check_id="S0_ENCRYPTION_LOCKED",
                    passed=False,
                    severity="ERROR",
                    message="PDF is password-locked and could not be decrypted.",
                )
            )
            return StageGateReport(
                stage=0,
                status=GateStatus.FAIL,
                risk_score=1.0,
                checks=checks,
                metrics={"page_count": preflight.page_count},
                remediation=RemediationAction(
                    action="ABORT",
                    target_stage=0,
                    reason="Provide valid user password to decrypt PDF.",
                ),
            )

        if preflight.encryption == EncryptionStatus.ENCRYPTED_PERMISSIONS_ONLY:
            checks.append(
                GateCheckResult(
                    check_id="S0_PERMISSION_LOCKED_OK",
                    passed=True,
                    severity="INFO",
                    message="PDF uses empty-password permissions lock; decrypted safely.",
                )
            )

        # 2. Non-empty page count check
        if preflight.page_count <= 0 or not preflight.pages:
            checks.append(
                GateCheckResult(
                    check_id="S0_NON_EMPTY_PAGES",
                    passed=False,
                    severity="ERROR",
                    message="PDF contains zero readable pages.",
                )
            )
            return StageGateReport(
                stage=0,
                status=GateStatus.FAIL,
                risk_score=1.0,
                checks=checks,
                metrics={"page_count": 0},
                remediation=RemediationAction(
                    action="ABORT",
                    target_stage=0,
                    reason="Empty or corrupted PDF.",
                ),
            )

        checks.append(
            GateCheckResult(
                check_id="S0_INTEGRITY_OK",
                passed=True,
                severity="INFO",
                message=f"Verified {preflight.page_count} readable page(s).",
            )
        )

        # 3. Non-vector / OCR-required page check
        ocr_pages = [
            p.page_number
            for p in preflight.pages
            if p.typology
            in (
                PageTypology.SCANNED_RASTER,
                PageTypology.GARBLED_CMAP,
                PageTypology.VECTOR_OUTLINED,
            )
        ]
        if ocr_pages:
            risk = max(risk, min(0.7, len(ocr_pages) / max(1, preflight.page_count) + 0.25))
            checks.append(
                GateCheckResult(
                    check_id="S0_NON_VECTOR_PAGES",
                    passed=True,
                    severity="WARNING",
                    message=(
                        f"{len(ocr_pages)} page(s) require OCR or Visual Track "
                        "(scanned/garbled/vector-outlined); text-only trust forbidden."
                    ),
                    pages=ocr_pages[:20],
                )
            )

        # 4. M4-03: True hidden Tr=3 / zero-font prompt-injection warning
        hidden_pages = [p.page_number for p in preflight.pages if p.has_suspicious_hidden_text]
        if hidden_pages:
            risk = max(risk, 0.5)
            checks.append(
                GateCheckResult(
                    check_id="S0_SUSPICIOUS_HIDDEN_TEXT",
                    passed=True,
                    severity="WARNING",
                    message=(
                        f"Detected invisible Tr=3 or zero-size text on {len(hidden_pages)} page(s); "
                        "Stage 2 filtering and Nonce isolation active."
                    ),
                    pages=hidden_pages[:20],
                )
            )

        # 5. XFA check
        if preflight.has_xfa:
            risk = max(risk, 0.4)
            checks.append(
                GateCheckResult(
                    check_id="S0_XFA_DETECTED",
                    passed=True,
                    severity="WARNING",
                    message="XFA form detected; visual rendering recommended for form fields.",
                )
            )

        has_warnings = any(c.severity == "WARNING" for c in checks)
        status = GateStatus.WARN if has_warnings else GateStatus.PASS
        return StageGateReport(
            stage=0,
            status=status,
            risk_score=round(risk, 4),
            checks=checks,
            metrics={
                "page_count": preflight.page_count,
                "non_vector_pages": len(ocr_pages),
                "suspicious_hidden_pages": len(hidden_pages),
                "has_xfa": preflight.has_xfa,
            },
            audit_packet=build_audit_packet(
                stage=0,
                risk_score=risk,
                checks=checks,
                allowed_remediations=["enable_ocr_track", "allow_visual_fallback"],
            ),
        )
