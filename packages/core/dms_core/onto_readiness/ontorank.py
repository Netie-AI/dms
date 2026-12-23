"""OntoRank: certified context outranks inferred context, and conflicts surface.

Rank is a total order on authority, then a stable term sort. Duplicate terms
with disagreeing formulas or definitions emit structured conflict diagnostics.
The higher-authority entry still wins.
"""

from __future__ import annotations

from dms_core.onto_readiness.models import (
    AUTHORITY_RANK,
    AuthorityEntry,
    ConflictDiagnostic,
    RankReport,
)


def _norm_term(term: str) -> str:
    return " ".join(term.strip().lower().split())


def _norm_text(text: str | None) -> str:
    return " ".join((text or "").strip().casefold().split())


def rank_entries(entries: list[AuthorityEntry]) -> RankReport:
    """Deterministic authority-weighted rank plus conflict detection."""
    ranked = sorted(
        entries,
        key=lambda item: (
            -AUTHORITY_RANK[item.authority],
            _norm_term(item.term),
            _norm_text(item.formula),
            _norm_text(item.definition),
        ),
    )
    groups: dict[str, list[AuthorityEntry]] = {}
    for item in ranked:
        groups.setdefault(_norm_term(item.term), []).append(item)

    winners: list[AuthorityEntry] = []
    conflicts: list[ConflictDiagnostic] = []
    for term, group in groups.items():
        winner = group[0]
        winners.append(winner)
        formulas = {_norm_text(item.formula) for item in group if _norm_text(item.formula)}
        definitions = {_norm_text(item.definition) for item in group if _norm_text(item.definition)}
        formula_clash = len(formulas) > 1
        definition_clash = len(definitions) > 1
        if formula_clash or definition_clash:
            reasons: list[str] = []
            if formula_clash:
                reasons.append("conflicting_formula")
            if definition_clash:
                reasons.append("conflicting_definition")
            conflicts.append(
                ConflictDiagnostic(
                    term=term,
                    reason=",".join(reasons),
                    authorities=[item.authority for item in group],
                    formulas=[item.formula or "" for item in group if item.formula],
                    definitions=[item.definition for item in group if item.definition],
                )
            )
    winners.sort(key=lambda item: (-AUTHORITY_RANK[item.authority], _norm_term(item.term)))
    return RankReport(winners=winners, ranked=ranked, conflicts=conflicts)
