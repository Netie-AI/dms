"""Read-only 7-pillar ontology readiness scorecard.

Operates on any Space snapshot. Missing optional signals degrade that pillar
to 0 with ``available=False``; they never raise. Scoring is structural only.
"""

from __future__ import annotations

from datetime import UTC, datetime

from dms_core.onto_readiness.models import (
    PILLAR_IDS,
    AuthorityLevel,
    PillarId,
    PillarScore,
    ReadinessReport,
    SpaceSnapshot,
    maturity_band_for,
)


def _norm(name: str) -> str:
    return name.strip().lower()


def _score_schema(snapshot: SpaceSnapshot) -> PillarScore:
    tables = snapshot.tables
    if not tables:
        return PillarScore(
            pillar=PillarId.schema_coverage,
            score=0.0,
            available=False,
            signals=[],
            gaps=["signal_absent:tables"],
        )
    columns = [col for table in tables for col in table.columns]
    typed = sum(1 for col in columns if col.data_type)
    named_tables = sum(1 for table in tables if table.columns)
    table_ratio = named_tables / len(tables)
    type_ratio = (typed / len(columns)) if columns else 0.0
    score = 50.0 * table_ratio + 50.0 * type_ratio
    gaps: list[str] = []
    if type_ratio < 1:
        gaps.append("columns_untyped")
    if table_ratio < 1:
        gaps.append("tables_without_columns")
    signals = [
        f"tables:{len(tables)}",
        f"columns:{len(columns)}",
        f"typed_columns:{typed}",
    ]
    return PillarScore(
        pillar=PillarId.schema_coverage,
        score=round(score, 2),
        available=True,
        signals=signals,
        gaps=gaps,
    )


def _score_semantic(snapshot: SpaceSnapshot) -> PillarScore:
    tables = snapshot.tables
    columns = [col for table in tables for col in table.columns]
    if not tables and not columns:
        return PillarScore(
            pillar=PillarId.semantic_descriptions,
            score=0.0,
            available=False,
            signals=[],
            gaps=["signal_absent:descriptions"],
        )
    tdesc = sum(1 for table in tables if (table.description or "").strip())
    cdesc = sum(
        1 for col in columns if (col.description or "").strip() or (col.business_name or "").strip()
    )
    t_ratio = (tdesc / len(tables)) if tables else 0.0
    c_ratio = (cdesc / len(columns)) if columns else 0.0
    score = 40.0 * t_ratio + 60.0 * c_ratio
    gaps: list[str] = []
    if t_ratio < 1:
        gaps.append("tables_undescribed")
    if c_ratio < 1:
        gaps.append("columns_undescribed")
    return PillarScore(
        pillar=PillarId.semantic_descriptions,
        score=round(score, 2),
        available=True,
        signals=[
            f"tables_described:{tdesc}/{len(tables)}",
            f"columns_described:{cdesc}/{len(columns)}",
        ],
        gaps=gaps,
    )


def _score_identity(snapshot: SpaceSnapshot) -> PillarScore:
    tables = snapshot.tables
    if not tables:
        return PillarScore(
            pillar=PillarId.identity_grain,
            score=0.0,
            available=False,
            signals=[],
            gaps=["signal_absent:grain"],
        )
    keyed = 0
    for table in tables:
        if table.primary_key or table.grain:
            keyed += 1
    ratio = keyed / len(tables)
    gaps = [] if ratio >= 1 else ["grain_undeclared"]
    return PillarScore(
        pillar=PillarId.identity_grain,
        score=round(100.0 * ratio, 2),
        available=True,
        signals=[f"tables_with_grain:{keyed}/{len(tables)}"],
        gaps=gaps,
    )


def _score_joins(snapshot: SpaceSnapshot) -> PillarScore:
    tables = snapshot.tables
    rels = snapshot.relationships
    if len(tables) <= 1:
        return PillarScore(
            pillar=PillarId.join_graph,
            score=100.0 if tables else 0.0,
            available=bool(tables),
            signals=["single_table" if tables else "no_tables"],
            gaps=[] if tables else ["signal_absent:relationships"],
        )
    if not rels:
        return PillarScore(
            pillar=PillarId.join_graph,
            score=0.0,
            available=False,
            signals=[f"tables:{len(tables)}"],
            gaps=["joins_unverified", "signal_absent:relationships"],
        )
    need = max(1, len(tables) - 1)
    verified = [rel for rel in rels if rel.verified]
    coverage = min(1.0, len(verified) / need)
    score = 100.0 * coverage
    gaps: list[str] = []
    if coverage < 1:
        gaps.append("joins_unverified")
    unknown = sum(1 for rel in rels if rel.cardinality.value == "unknown")
    if unknown:
        gaps.append("join_cardinality_unknown")
    return PillarScore(
        pillar=PillarId.join_graph,
        score=round(score, 2),
        available=True,
        signals=[
            f"relationships:{len(rels)}",
            f"verified:{len(verified)}",
            f"tree_need:{need}",
        ],
        gaps=gaps,
    )


def _score_metrics(snapshot: SpaceSnapshot) -> PillarScore:
    metrics = snapshot.metrics
    if not metrics:
        return PillarScore(
            pillar=PillarId.metric_contracts,
            score=0.0,
            available=False,
            signals=[],
            gaps=["metrics_missing", "signal_absent:metrics"],
        )
    valid = 0
    with_slo = 0
    for metric in metrics:
        has_core = bool(metric.formula.strip() and metric.grain)
        if has_core:
            valid += 1
        if metric.slo is not None:
            with_slo += 1
    ratio = valid / len(metrics)
    slo_bonus = 10.0 * (with_slo / len(metrics))
    score = min(100.0, 90.0 * ratio + slo_bonus)
    gaps: list[str] = []
    if valid < len(metrics):
        gaps.append("metrics_incomplete")
    if with_slo == 0:
        gaps.append("metric_slo_missing")
    return PillarScore(
        pillar=PillarId.metric_contracts,
        score=round(score, 2),
        available=True,
        signals=[f"metrics:{len(metrics)}", f"complete:{valid}", f"with_slo:{with_slo}"],
        gaps=gaps,
    )


def _score_authority(snapshot: SpaceSnapshot) -> PillarScore:
    concepts = snapshot.concepts
    metrics = snapshot.metrics
    if not concepts and not metrics:
        return PillarScore(
            pillar=PillarId.authority_glossary,
            score=0.0,
            available=False,
            signals=[],
            gaps=["signal_absent:glossary"],
        )
    governed = {
        AuthorityLevel.certified,
        AuthorityLevel.steward_approved,
        AuthorityLevel.verified_query,
    }
    items = list(concepts) + list(metrics)
    high = sum(1 for item in items if item.authority in governed)
    ratio = high / len(items)
    # Duplicate terms with disagreeing definitions pull the score down.
    by_term: dict[str, list[str]] = {}
    for concept in concepts:
        by_term.setdefault(_norm(concept.term), []).append(concept.definition.strip())
    for metric in metrics:
        by_term.setdefault(_norm(metric.name), []).append(metric.formula.strip())
    conflicts = 0
    for values in by_term.values():
        uniq = {value.casefold() for value in values if value}
        if len(uniq) > 1:
            conflicts += 1
    penalty = min(40.0, 20.0 * conflicts)
    score = max(0.0, 100.0 * ratio - penalty)
    gaps: list[str] = []
    if ratio < 1:
        gaps.append("authority_ungoverned")
    if conflicts:
        gaps.append("authority_conflicts")
    return PillarScore(
        pillar=PillarId.authority_glossary,
        score=round(score, 2),
        available=True,
        signals=[f"items:{len(items)}", f"governed:{high}", f"conflicts:{conflicts}"],
        gaps=gaps,
    )


def _score_verification(snapshot: SpaceSnapshot) -> PillarScore:
    queries = snapshot.verified_queries
    vsql = sum(1 for metric in snapshot.metrics if (metric.verification_sql or "").strip())
    sampled = sum(1 for table in snapshot.tables for col in table.columns if col.sample_values)
    if not queries and vsql == 0 and sampled == 0:
        return PillarScore(
            pillar=PillarId.verification_evidence,
            score=0.0,
            available=False,
            signals=[],
            gaps=["verification_missing", "signal_absent:verified_queries"],
        )
    metric_n = max(1, len(snapshot.metrics))
    q_part = min(1.0, len(queries) / 3) * 50.0
    v_part = min(1.0, vsql / metric_n) * 40.0
    s_part = 10.0 if sampled else 0.0
    score = q_part + v_part + s_part
    gaps: list[str] = []
    if not queries:
        gaps.append("verified_queries_missing")
    if snapshot.metrics and vsql < len(snapshot.metrics):
        gaps.append("metric_verification_sql_missing")
    return PillarScore(
        pillar=PillarId.verification_evidence,
        score=round(min(100.0, score), 2),
        available=True,
        signals=[
            f"verified_queries:{len(queries)}",
            f"metric_verification_sql:{vsql}",
            f"sampled_columns:{sampled}",
        ],
        gaps=gaps,
    )


_PILLAR_FN = {
    PillarId.schema_coverage: _score_schema,
    PillarId.semantic_descriptions: _score_semantic,
    PillarId.identity_grain: _score_identity,
    PillarId.join_graph: _score_joins,
    PillarId.metric_contracts: _score_metrics,
    PillarId.authority_glossary: _score_authority,
    PillarId.verification_evidence: _score_verification,
}


def assess_space(snapshot: SpaceSnapshot) -> ReadinessReport:
    """Score a Space 0-100. Never raises on missing optional signals."""
    pillars = [_PILLAR_FN[pid](snapshot) for pid in PILLAR_IDS]
    weights = [p.weight for p in pillars]
    total_w = sum(weights) or 1.0
    score = round(sum(p.score * p.weight for p in pillars) / total_w, 2)
    missing = [g for p in pillars if not p.available for g in p.gaps]
    degraded = any(not p.available for p in pillars)
    return ReadinessReport(
        space_id=snapshot.space_id,
        score=score,
        maturity_band=maturity_band_for(score),
        pillars=pillars,
        missing_signals=missing,
        generated_at=datetime.now(UTC),
        degraded=degraded,
    )
