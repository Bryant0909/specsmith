---
name: specsmith-verify-stage5
description: Stage 5 Verification SKILL for SpecSmith. Audits final exported JSON, Excel formula-injection safety, JSON-to-Excel row parity, and reproducible AuditManifest completeness.
---

# Stage 5 Verification SKILL — Export Integrity & Safety Audit

> **SECURITY INVARIANT:** Verify exported spreadsheets neutralize all formula/DDE injection payloads before handing artifacts to human engineers.

## Inputs & Commands

- Inspect gate report: `specsmith gate verify <run_id> --stage 5` (MCP: `verify_stage(run_id, 5)`)
- Inspect final artifact metadata: MCP `get_stage_artifact(run_id, 5)`

## Audit Checklist

1. **Schema & Deserialization Integrity:** Confirm `S5_JSON_VALID` and `S5_AUDIT_MANIFEST_VALID` passed cleanly.
2. **Excel Safety & Parity:** Confirm `S5_EXCEL_FORMULA_SAFE` passed (zero unescaped leading `=`, `+`, `-`, `@`, `\t`, `\r` formula cells) and `S5_EXCEL_ROW_PARITY` matches the extracted item count 100%.
3. **Audit Trail Completeness:** Confirm `audit_manifest.json` records `source_sha256`, `specsmith_version`, `profile_id`, `gate_statuses` across Stages 0..5, `total_transitions`, and `total_cost_usd`.

## Go / No-Go Criteria

- **GO (`PASS`):** All Stage 5 integrity, parity, and formula-safety checks passed. Commit via `specsmith gate commit` / MCP `commit_gate_verdict` and deliver final artifacts.
- **NO-GO (`FAIL`):** Any deserialization failure, row count mismatch, or formula-safety failure. Block artifact delivery and re-export after fixing root cause.
