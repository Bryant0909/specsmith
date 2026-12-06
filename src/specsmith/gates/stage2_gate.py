"""Gate 2: Stage 2 Multi-Track Parsing & Telemetry quality gate (covers M4-01)."""

from __future__ import annotations

from specsmith.core.schemas import (
    GateCheckResult,
    GateStatus,
    RemediationAction,
    StageGateReport,
)
from specsmith.gates.base import MAX_AUDIT_IMAGES, BaseStageGate, build_audit_packet
from specsmith.parsers.base import TableParseResult


class Stage2Gate(BaseStageGate):
    """Audits Stage 2 table fidelity, rotated headers, borderless fallbacks, and packages worst K=3 PNGs."""

    stage = 2

    def evaluate(
        self,
        table_results: list[TableParseResult],
        *,
        expected_pages: list[int] | None = None,
        rendered_image_paths: dict[int, str] | None = None,
    ) -> StageGateReport:
        checks: list[GateCheckResult] = []
        risk = 0.0
        img_map = rendered_image_paths or {}

        parsed_pages = {t.page_number for t in table_results}
        missing_pages = sorted(set(expected_pages or []) - parsed_pages)
        if missing_pages:
            risk = 1.0
            checks.append(
                GateCheckResult(
                    check_id="S2_ALL_PAGES_PARSED",
                    passed=False,
                    severity="ERROR",
                    message=f"Missing Stage 2 parsed DIR for page(s): {missing_pages}",
                    pages=missing_pages,
                )
            )
        else:
            checks.append(
                GateCheckResult(
                    check_id="S2_ALL_PAGES_PARSED",
                    passed=True,
                    severity="INFO",
                    message=f"Parsed {len(table_results)} routed page(s).",
                )
            )

        # M4-01: Rank low-confidence / visual-assist-flagged pages (e.g. borderless text/text fallback)
        low_conf_pages = sorted(
            [t for t in table_results if t.telemetry.require_visual_assist or t.telemetry.table_confidence < 0.75],
            key=lambda t: t.telemetry.table_confidence,
        )
        if low_conf_pages:
            worst_nums = [t.page_number for t in low_conf_pages]
            avg_worst = sum(t.telemetry.table_confidence for t in low_conf_pages) / len(low_conf_pages)
            risk = max(risk, round(min(0.85, 1.0 - avg_worst), 4))
            checks.append(
                GateCheckResult(
                    check_id="S2_LOW_CONFIDENCE_TABLES",
                    passed=True,
                    severity="WARNING",
                    message=(
                        f"{len(low_conf_pages)} page(s) flagged low table confidence or visual-assist; "
                        "review worst pages visually or attach PNG in Stage 3."
                    ),
                    pages=worst_nums[:10],
                )
            )

        hidden_pages = [t.page_number for t in table_results if t.telemetry.hidden_text_detected]
        if hidden_pages:
            risk = max(risk, 0.35)
            checks.append(
                GateCheckResult(
                    check_id="S2_HIDDEN_TEXT_FILTERED",
                    passed=True,
                    severity="WARNING",
                    message=f"Filtered micro/hidden text on {len(hidden_pages)} page(s).",
                    pages=hidden_pages[:10],
                )
            )

        # Pick at most K=3 worst pages' PNG paths for thin SKILL-2 visual audit
        inspect_imgs = [
            img_map[t.page_number]
            for t in low_conf_pages
            if t.page_number in img_map
        ][:MAX_AUDIT_IMAGES]

        avg_conf = (
            sum(t.telemetry.table_confidence for t in table_results) / len(table_results)
            if table_results
            else 0.0
        )

        has_errors = any(not c.passed and c.severity == "ERROR" for c in checks)
        has_warnings = any(c.severity == "WARNING" for c in checks)
        status = GateStatus.FAIL if has_errors else (GateStatus.WARN if has_warnings else GateStatus.PASS)

        return StageGateReport(
            stage=2,
            status=status,
            risk_score=round(risk, 4),
            checks=checks,
            metrics={
                "parsed_pages": len(table_results),
                "avg_table_confidence": round(avg_conf, 4),
                "visual_assist_pages": len(low_conf_pages),
            },
            remediation=(
                RemediationAction(
                    action="RETRY",
                    target_stage=2,
                    affected_pages=missing_pages,
                    reason="Re-parse missing Stage 2 pages.",
                )
                if has_errors
                else None
            ),
            audit_packet=build_audit_packet(
                stage=2,
                risk_score=risk,
                checks=checks,
                inspect_image_paths=inspect_imgs,
                allowed_remediations=["escalate_docling", "enable_visual_assist"],
            ),
        )
