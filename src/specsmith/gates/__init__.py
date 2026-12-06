"""Single-Source-of-Truth Stage 0..5 deterministic verification gates."""

from __future__ import annotations

from specsmith.gates.base import BaseStageGate, build_auto_decision, compute_report_sha256
from specsmith.gates.stage0_gate import Stage0Gate
from specsmith.gates.stage1_gate import Stage1Gate
from specsmith.gates.stage2_gate import Stage2Gate
from specsmith.gates.stage3_gate import Stage3Gate
from specsmith.gates.stage4_gate import Stage4Gate
from specsmith.gates.stage5_gate import Stage5Gate

__all__ = [
    "BaseStageGate",
    "Stage0Gate",
    "Stage1Gate",
    "Stage2Gate",
    "Stage3Gate",
    "Stage4Gate",
    "Stage5Gate",
    "build_auto_decision",
    "compute_report_sha256",
]
