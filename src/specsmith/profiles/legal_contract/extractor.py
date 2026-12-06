"""Deterministic 0-LLM clause hierarchy, defined terms, and cross-reference extractor."""

from __future__ import annotations

import re

from specsmith.parsers.base import TableParseResult
from specsmith.profiles.legal_contract.schemas import (
    ClauseCrossReference,
    ContractClause,
    DefinedTerm,
    LegalContractResult,
)

# Matches: "1. Definitions", "1.1 Confidential Information.", "Section 2.3 Termination", "Article 4 - Governing Law"
_CLAUSE_START_RE = re.compile(
    r"^(?:(?:Section|Article|Clause)\s+)?(?P<cid>\d+(?:\.\d+){0,4})\.?\s+"
    r"(?P<rest>[A-Z].*)$"
)
# Matches: '"Confidential Information" means ...' or '“Disclosing Party” shall mean ...'
_DEFINED_TERM_MEANS_RE = re.compile(
    r'["\u201c]([A-Z][A-Za-z0-9 \-]{1,50})["\u201d]\s+(?:means|shall mean|refers to|has the meaning)\b'
)
# Matches parenthetical definition: '("Receiving Party")' or '(the "Agreement")'
_DEFINED_TERM_PAREN_RE = re.compile(
    r'\(\s*(?:the\s+)?["\u201c]([A-Z][A-Za-z0-9 \-]{1,50})["\u201d]\s*\)'
)
# Matches cross-references: "Section 2.1", "Clause 3.2", "Article 4"
_CROSS_REF_RE = re.compile(
    r"\b(?P<kind>Section|Sections|Clause|Clauses|Article|Articles)\s+"
    r"(?P<target>\d+(?:\.\d+){0,4})\b",
    re.IGNORECASE,
)


def _derive_parent_id(clause_id: str) -> str | None:
    if "." not in clause_id:
        return None
    return clause_id.rsplit(".", 1)[0]


def _split_title_and_body(rest: str) -> tuple[str, str]:
    """Split 'Confidential Information. The party shall...' into title and body text."""
    for sep in (". ", " - ", ": "):
        idx = rest.find(sep)
        if 2 <= idx <= 70:
            candidate_title = rest[:idx].strip()
            # Avoid splitting mid-sentence if title has too many lowercase words
            if len(candidate_title.split()) <= 8:
                return candidate_title, rest[idx + len(sep) :].strip()
    if len(rest) <= 70 and not rest.endswith("."):
        return rest.strip(), ""
    return "", rest.strip()


def extract_legal_contract_deterministic(
    parsed_tables: list[TableParseResult],
    *,
    source_file: str,
    source_sha256: str,
) -> LegalContractResult:
    """Parse contract clauses, defined terms, and internal cross-references deterministically."""
    title: str | None = None
    clauses: list[ContractClause] = []
    defined_terms: list[DefinedTerm] = []
    cross_references: list[ClauseCrossReference] = []

    current_clause: ContractClause | None = None

    def _flush_clause() -> None:
        nonlocal current_clause
        if current_clause is not None:
            clauses.append(current_clause)
            current_clause = None

    for tbl_res in parsed_tables:
        pg = tbl_res.page_number
        for raw_line in tbl_res.markdown.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("|"):
                continue

            # Capture document title from early non-clause heading
            if title is None and current_clause is None and not _CLAUSE_START_RE.match(line):
                cleaned_title = line.lstrip("#").strip()
                if 4 <= len(cleaned_title) <= 120:
                    title = cleaned_title

            m = _CLAUSE_START_RE.match(line)
            if m:
                _flush_clause()
                cid = m.group("cid").rstrip(".")
                rest = m.group("rest").strip()
                c_title, c_body = _split_title_and_body(rest)
                current_clause = ContractClause(
                    clause_id=cid,
                    title=c_title,
                    parent_id=_derive_parent_id(cid),
                    level=cid.count(".") + 1,
                    text=c_body,
                    source_pages=[pg],
                )
            elif current_clause is not None:
                merged_text = f"{current_clause.text} {line}".strip()
                merged_pages = sorted(set(current_clause.source_pages) | {pg})
                current_clause = current_clause.model_copy(
                    update={"text": merged_text, "source_pages": merged_pages}
                )

    _flush_clause()

    # Second pass: extract defined terms & cross-references from every clause
    for clause in clauses:
        full_text = f"{clause.title}. {clause.text}".strip()
        seen_in_clause: set[str] = set()

        for pat in (_DEFINED_TERM_MEANS_RE, _DEFINED_TERM_PAREN_RE):
            for dm in pat.finditer(full_text):
                term = dm.group(1).strip()
                if term.lower() in seen_in_clause:
                    continue
                seen_in_clause.add(term.lower())
                start = max(0, dm.start() - 20)
                end = min(len(full_text), dm.end() + 100)
                defined_terms.append(
                    DefinedTerm(
                        term=term,
                        definition_clause_id=clause.clause_id,
                        definition_excerpt=full_text[start:end].strip(),
                        source_pages=list(clause.source_pages),
                    )
                )

        seen_refs: set[str] = set()
        for rm in _CROSS_REF_RE.finditer(full_text):
            target = rm.group("target").rstrip(".")
            if target == clause.clause_id or target in seen_refs:
                continue
            seen_refs.add(target)
            cross_references.append(
                ClauseCrossReference(
                    source_clause_id=clause.clause_id,
                    target_clause_id=target,
                    raw_citation=rm.group(0),
                    source_pages=list(clause.source_pages),
                )
            )

    return LegalContractResult(
        source_file=source_file,
        source_sha256=source_sha256,
        title=title,
        clauses=clauses,
        defined_terms=defined_terms,
        cross_references=cross_references,
    )
