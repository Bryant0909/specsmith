"""Stage 4 deterministic legal clause hierarchy & cross-reference verification rules (0 LLM)."""

from __future__ import annotations

from collections import Counter

from specsmith.core.schemas import ValidationIssue, ValidationReport, ValidationSeverity
from specsmith.profiles.legal_contract.schemas import LegalContractResult


def validate_legal_contract(
    result: LegalContractResult,
    *,
    require_defined_terms: bool = False,
) -> ValidationReport:
    """Verify clause ID uniqueness, hierarchy integrity, cross-reference resolution, and provenance."""
    issues: list[ValidationIssue] = []

    if not result.clauses:
        issues.append(
            ValidationIssue(
                severity=ValidationSeverity.ERROR,
                code="EMPTY_CONTRACT",
                message="Zero numbered contract clauses were extracted.",
            )
        )

    id_counts = Counter(c.clause_id for c in result.clauses)
    valid_ids = set(id_counts.keys())

    for cid, count in sorted(id_counts.items()):
        if count > 1:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="DUPLICATE_CLAUSE_ID",
                    message=f"Clause ID '{cid}' appears {count} times in the contract.",
                    subject_id=cid,
                )
            )

    clean_clauses = 0
    for clause in result.clauses:
        has_err = id_counts[clause.clause_id] > 1
        if not clause.source_pages:
            has_err = True
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="MISSING_PROVENANCE",
                    message=f"Clause '{clause.clause_id}' lacks source_pages provenance.",
                    subject_id=clause.clause_id,
                )
            )
        if clause.parent_id is not None and clause.parent_id not in valid_ids:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.WARNING,
                    code="ORPHAN_SUBCLAUSE",
                    message=(
                        f"Sub-clause '{clause.clause_id}' references missing parent clause "
                        f"'{clause.parent_id}'."
                    ),
                    pages=list(clause.source_pages),
                    subject_id=clause.clause_id,
                )
            )
        if not has_err:
            clean_clauses += 1

    # Cross-reference integrity: every cited Section/Clause/Article must exist
    for ref in result.cross_references:
        if ref.target_clause_id not in valid_ids:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.ERROR,
                    code="BROKEN_CLAUSE_REFERENCE",
                    message=(
                        f"Clause '{ref.source_clause_id}' cites '{ref.raw_citation}' "
                        f"(target '{ref.target_clause_id}'), which does not exist in the contract."
                    ),
                    pages=list(ref.source_pages),
                    subject_id=ref.target_clause_id,
                )
            )

    term_counts = Counter(t.term.lower() for t in result.defined_terms)
    for norm_term, count in sorted(term_counts.items()):
        if count > 1:
            issues.append(
                ValidationIssue(
                    severity=ValidationSeverity.WARNING,
                    code="DUPLICATE_DEFINED_TERM",
                    message=f"Defined term '{norm_term}' is defined {count} times.",
                    subject_id=norm_term,
                )
            )

    if require_defined_terms and not result.defined_terms:
        issues.append(
            ValidationIssue(
                severity=ValidationSeverity.WARNING,
                code="NO_DEFINED_TERMS",
                message="No explicit defined terms were detected in this contract.",
            )
        )

    errors = sum(1 for i in issues if i.severity == ValidationSeverity.ERROR)
    warnings = sum(1 for i in issues if i.severity == ValidationSeverity.WARNING)
    infos = sum(1 for i in issues if i.severity == ValidationSeverity.INFO)

    return ValidationReport(
        passed=(errors == 0),
        expected_item_count=len(result.clauses),
        actual_item_count=len(result.clauses),
        verified_exact_count=clean_clauses,
        error_count=errors,
        warning_count=warnings,
        info_count=infos,
        issues=issues,
    )
