"""AST polarity (E11/FF-02) and scalar-rate (E10/FF-01) regressions.

Zero benchmark hardcoding: the shapes are the SQLite/SQLGlot forms the word
scan missed (``NOT col IS 'val'``, ``AVG(x) / 12``, CASE WHEN invert). A
positive filter on a negated ask still demotes when ``judged=False``.
"""

from __future__ import annotations

from dms_executor.envelope import (
    _should_demote_polarity_mismatch,
    _should_demote_scalar_ask_got_ranking,
    _should_demote_shape_mismatch,
    assert_envelope_valid,
    build_answer_envelope,
)

ANGEL_SQL = (
    "SELECT COUNT(*) FROM cards WHERE originalType = 'Summon - Angel' AND NOT subtypes IS 'Angel'"
)
AVG_SQL = "SELECT AVG(Consumption) / 12 FROM yearmonth WHERE Date LIKE '2016%'"


def test_not_col_is_val_is_not_demoted_by_e11() -> None:
    """``NOT subtypes IS 'Angel'`` is a negated filter, not a positive one."""
    question = "How many Summon - Angel cards are not Angel?"
    env = build_answer_envelope(
        answer_id="ans_e11_is",
        text="Result: n = 3",
        badge="L2_VALIDATED",
        abstained=False,
        values=[{"id": "v0", "value": 3, "label": "n"}],
        sql_used=ANGEL_SQL,
        rows=[{"n": 3}],
        question=question,
        judged=False,
    )
    assert env["badge"] == "L2_VALIDATED", env.get("assumptions")
    assert env["abstained"] is False
    assert env["rows"] == [{"n": 3}]
    assert "3" in env["text"]
    assert_envelope_valid(env)
    assert _should_demote_polarity_mismatch(question=question, sql=ANGEL_SQL, judged=False) is False


def test_avg_over_literal_is_not_demoted_by_e10() -> None:
    """A single-value monthly average is a rate, not a dropped grouping."""
    question = "What is the average consumption per month in 2016?"
    rows = [{"monthly": 12.5}]
    env = build_answer_envelope(
        answer_id="ans_e10_rate",
        text="Result: monthly = 12.5",
        badge="L2_VALIDATED",
        abstained=False,
        values=[{"id": "v0", "value": 12.5, "label": "monthly"}],
        sql_used=AVG_SQL,
        rows=list(rows),
        question=question,
        judged=False,
    )
    assert env["badge"] == "L2_VALIDATED", env.get("assumptions")
    assert env["abstained"] is False
    assert env["rows"] == rows
    assert "12.5" in env["text"]
    assert_envelope_valid(env)
    assert _should_demote_shape_mismatch(question=question, sql=AVG_SQL, rows=rows) is False


def test_positive_filter_on_negated_ask_still_demotes_when_unjudged() -> None:
    """True E11: ``status = 'active'`` does not answer "not active"."""
    question = "How many users are not active?"
    sql = "SELECT COUNT(*) AS n FROM users WHERE status = 'active'"
    env = build_answer_envelope(
        answer_id="ans_e11_true",
        text="Result: n = 9",
        badge="L2_VALIDATED",
        abstained=False,
        values=[{"id": "v0", "value": 9, "label": "n"}],
        sql_used=sql,
        rows=[{"n": 9}],
        question=question,
        judged=False,
    )
    assert env["badge"] == "ABSTAIN"
    assert env["abstained"] is True
    assert not env["rows"]
    assert "9" not in env["text"]
    assert any("E11/FF-02" in str(a) for a in env.get("assumptions") or [])
    assert_envelope_valid(env)
    assert _should_demote_polarity_mismatch(question=question, sql=sql, judged=False) is True
    assert _should_demote_polarity_mismatch(question=question, sql=sql, judged=True) is False


def test_case_when_then_zero_is_a_negated_filter() -> None:
    """``CASE WHEN isTextless = 1 THEN 0 ELSE 1`` counts the complement."""
    question = "How many cards are not textless?"
    sql = "SELECT SUM(CASE WHEN isTextless = 1 THEN 0 ELSE 1 END) AS n FROM cards"
    assert _should_demote_polarity_mismatch(question=question, sql=sql, judged=False) is False
    env = build_answer_envelope(
        answer_id="ans_e11_case",
        text="Result: n = 40",
        badge="L2_VALIDATED",
        abstained=False,
        values=[{"id": "v0", "value": 40, "label": "n"}],
        sql_used=sql,
        rows=[{"n": 40}],
        question=question,
        judged=False,
    )
    assert env["badge"] == "L2_VALIDATED", env.get("assumptions")
    assert env["abstained"] is False
    assert env["rows"] == [{"n": 40}]
    assert_envelope_valid(env)


def test_entity_lookup_is_not_a_grouped_ranking() -> None:
    """Multi-column attributes are not E12's ranking-of-totals shape."""
    sql = (
        "SELECT s.School, t.AvgScrWrite FROM schools s "
        "JOIN sat t ON t.school = s.school GROUP BY s.School, t.AvgScrWrite"
    )
    rows = [{"School": "A", "AvgScrWrite": 400}, {"School": "B", "AvgScrWrite": 410}]
    assert (
        _should_demote_scalar_ask_got_ranking(
            question="What is total writing score?",
            sql=sql,
            rows=rows,
        )
        is False
    )


def test_grouped_cte_and_vendor_agg_still_demote_e12() -> None:
    """A ranking wrapped in a CTE, or MEAN/MODE, is still a grouped total."""
    rows = [{"category": "A", "kg": 1}, {"category": "B", "kg": 2}]
    q = "What is total inventory quantity?"
    cte = (
        "WITH g AS (SELECT i.category AS category, SUM(i.quantity_kg) AS kg "
        "FROM inventory i GROUP BY i.category) SELECT category, kg FROM g"
    )
    assert _should_demote_scalar_ask_got_ranking(question=q, sql=cte, rows=rows) is True
    mean_sql = "SELECT i.category, MEAN(i.quantity_kg) FROM inventory i GROUP BY i.category"
    assert _should_demote_scalar_ask_got_ranking(question=q, sql=mean_sql, rows=rows) is True
    mode_sql = "SELECT i.category, MODE(i.unit_cost_myr) FROM inventory i GROUP BY i.category"
    assert _should_demote_scalar_ask_got_ranking(question=q, sql=mode_sql, rows=rows) is True
    having_sql = (
        "SELECT i.category FROM inventory i GROUP BY i.category HAVING SUM(i.quantity_kg) > 3000"
    )
    assert _should_demote_scalar_ask_got_ranking(question=q, sql=having_sql, rows=rows) is True


def test_neq_except_and_is_null_are_negated_filters() -> None:
    assert (
        _should_demote_polarity_mismatch(
            question="How many rows are not active?",
            sql="SELECT COUNT(*) FROM t WHERE status != 'active'",
            judged=False,
        )
        is False
    )
    assert (
        _should_demote_polarity_mismatch(
            question="How many names are not Angel?",
            sql=("SELECT name FROM cards EXCEPT SELECT name FROM cards WHERE subtypes = 'Angel'"),
            judged=False,
        )
        is False
    )
    assert (
        _should_demote_polarity_mismatch(
            question="How many rows are not labelled?",
            sql="SELECT COUNT(*) FROM t WHERE labelled IS NULL",
            judged=False,
        )
        is False
    )
