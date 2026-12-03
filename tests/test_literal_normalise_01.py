"""LITERAL-NORMALISE-01 (F-TBD-115, dms#892), PR-a: the readings, pick and held-Yes doors.

After F-TBD-110 the live R09 and R22 cards refuse one step from the answer: the card SQL
writes a literal that differs from one stored value only by case or separators
(``status != 'cancelled'`` against ``CANCELLED``), or a case-sensitive LIKE whose
pattern matches one stored value only without regard to case (``status LIKE
'%transit%'`` against ``IN_TRANSIT``). Clause 1 now reads such a literal as the stored
value, under the ruled guards (dms#892 rules 1-10, L1-L7), and says so: "I read
'cancelled' as CANCELLED, the value stored in shipments.status." Everything else is
refused as today, listing the stored values.

Rig: the F-TBD-110 route rig (``test_impossible_filter_zero_01._ask``). The readings
door posts ``POST /v1/chat/ask`` with a vague question (the model's readings are
planted), then ``POST /v1/chat/clarify/pick``; the held-Yes door posts
``POST /v1/chat/ask/confirm``. Every envelope runs ``assert_envelope_valid`` and the
badge, text, rows, values and ``sql_used`` are asserted (CLAUDE.md rules 10 and 10a).
The generative doors are PR-b; the VQ door is never rewritten (case V).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import (
    OPS,
    R09_REF,
    R22_REF,
    VAGUE_Q,
    ZERO,
    _ask,
    _one,
)

#: The R09 card exactly as the live model wrote it (dms#892, VM at 939ac5ef).
R09_CARD = (
    "SELECT COUNT(*) AS in_transit_count FROM shipments "
    "WHERE carrier = 'DHL MY' AND status LIKE '%transit%'"
)
#: The R22 card exactly as the live model wrote it.
R22_CARD = (
    "SELECT COUNT(*) AS n FROM shipments WHERE destination_location_id IN "
    "(SELECT location_id FROM locations WHERE city = 'Shah Alam') AND status != 'cancelled'"
)
_OTHER = "SELECT COUNT(*) AS n FROM shipments"
_REGIONS = [f"ZONE {chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(41)]


def _extra(_client: TestClient, db: Path) -> None:
    """Columns for the refusal cases: case-bearing codes, digits, a sign, a personal
    column and a 41-value column. Each column name is one the mask clears by name, so
    each case is refused by its own rule, not by the masker."""
    con = duckdb.connect(str(db))
    try:
        for col in ("element_code", "terms_code", "grade_code", "region", "manager_name"):
            con.execute(f"ALTER TABLE shipments ADD COLUMN IF NOT EXISTS {col} VARCHAR")
        listed = con.execute("SELECT shipment_id FROM shipments ORDER BY 1").fetchall()
        ids = [str(r[0]) for r in listed]
        for i, sid in enumerate(ids):
            con.execute(
                "UPDATE shipments SET element_code = ?, terms_code = ?, grade_code = ?, "
                "region = ?, manager_name = ? WHERE shipment_id = ?",
                [
                    ("Co", "CO", "Ni")[i % 3],
                    ("Net 30", "Net 60")[i % 2],
                    ("A", "B")[i % 2],
                    _REGIONS[i % len(_REGIONS)] if i < len(_REGIONS) else _REGIONS[0],
                    ("Tan Mei Ling", "Ops Lead")[i % 2],
                    sid,
                ],
            )
        # 48 rows, 41 region values: the column holds more than the listing cap.
        assert len(ids) >= len(_REGIONS)
    finally:
        con.close()


def _flags(monkeypatch: pytest.MonkeyPatch, *, diff: bool = False, memory: bool = False) -> None:
    monkeypatch.setenv("DMS_ASKBACK_SPECIFIC", "1")
    monkeypatch.setenv("DMS_ASKBACK_PICK", "1")
    for name, on in (("DMS_ASKBACK_DIFF", diff), ("DMS_PICK_MEMORY", memory)):
        if on:
            monkeypatch.setenv(name, "1")
        else:
            monkeypatch.delenv(name, raising=False)
    for name in ("DMS_AI_CLARIFY", "DMS_ASK_LADDER"):
        monkeypatch.delenv(name, raising=False)


class _Picked:
    def __init__(self) -> None:
        self.card: dict[str, Any] = {}
        self.env: dict[str, Any] = {}
        self.db: Path | None = None


def _pick(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    sql: str,
    *,
    extra: bool = False,
    prepare: Callable[[TestClient, Path], None] | None = None,
) -> _Picked:
    """The vague ask's card offers ``sql`` as Reading 1; the customer picks it."""
    from dms_executor.envelope import assert_envelope_valid

    _flags(monkeypatch)
    out = _Picked()

    def _card_then_pick(client: TestClient, db: Path) -> None:
        if extra:
            _extra(client, db)
        if prepare is not None:
            prepare(client, db)
        first = client.post(
            "/v1/chat/ask", json={"question": VAGUE_Q, "session_id": "ses_ln", "space_id": OPS}
        )
        assert first.status_code == 200, first.text
        out.card = first.json()
        assert_envelope_valid(out.card)
        card = out.card["clarify"]
        reading = next(r for r in card["readings"] if r["label"] == "Reading 1")
        chosen = client.post(
            "/v1/chat/clarify/pick",
            json={"clarify_id": card["clarify_id"], "reading_id": reading["reading_id"]},
        )
        assert chosen.status_code == 200, chosen.text
        out.env = chosen.json()
        assert_envelope_valid(out.env)
        out.db = db

    _ask(
        monkeypatch,
        tmp_path,
        asked=VAGUE_Q,
        planted=[sql, _OTHER],
        door="readings",
        before=_card_then_pick,
    )
    return out


def _served(env: dict[str, Any], truth: Any, *, column: str = "n") -> str:
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["rows"] == [{column: truth}], env["rows"]
    assert all(v.get("value") == truth for v in env.get("values") or []), env.get("values")
    assert "value_not_found" not in str(env.get("text") or "")
    return str(env.get("text") or "")


def _refused(env: dict[str, Any], *, column: str, listed: tuple[str, ...] = ()) -> str:
    assert env["abstained"] is True, (env.get("badge"), env.get("rows"), env.get("text"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") is None
    assert not env.get("drillthrough_token")
    text = str(env.get("text") or "")
    assert "value_not_found" in text, text
    assert f"shipments.{column}" in text, text
    for value in listed:
        assert value in text, (value, text)
    assert "I read" not in text, text
    assert not any(str(a).startswith("value_normalised:") for a in env.get("assumptions") or [])
    return text


def _normalised(env: dict[str, Any]) -> list[str]:
    return [str(a) for a in env.get("assumptions") or [] if str(a).startswith("value_normalised:")]


# -- N1, N2: the exact live cards, card then pick -------------------------------------------


def test_n1_r09_card_reads_like_without_regard_to_case(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    picked = _pick(monkeypatch, tmp_path, R09_CARD)
    assert picked.db is not None
    truth = _one(picked.db, R09_REF)
    assert truth > 0 and _one(picked.db, R09_CARD) == 0  # main's live behaviour: 0 or refuse
    card = next(r for r in picked.card["clarify"]["readings"] if r["label"] == "Reading 1")
    assert "ILIKE '%transit%'" in card["sql_preview"], card  # the card shows what runs
    text = _served(picked.env, truth, column="in_transit_count")
    assert (
        "I read LIKE '%transit%' on shipments.status without regard to case; "
        "it matches only IN_TRANSIT." in text
    ), text
    assert "ILIKE '%transit%'" in str(picked.env["sql_used"])
    assert "carrier = 'DHL MY'" in str(picked.env["sql_used"])
    assert _normalised(picked.env) == [
        "value_normalised:shipments.status:LIKE '%transit%'->ILIKE (IN_TRANSIT)"
    ]


def test_n2_r22_card_reads_the_exclusion_as_the_stored_value(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    picked = _pick(monkeypatch, tmp_path, R22_CARD)
    assert picked.db is not None
    truth, inflated = _one(picked.db, R22_REF), _one(picked.db, R22_CARD)
    assert inflated > truth  # as written the exclusion removes nothing
    text = _served(picked.env, truth)
    assert "I read 'cancelled' as CANCELLED, the value stored in shipments.status." in text
    assert str(inflated) not in text
    assert all(v.get("value") != inflated for v in picked.env.get("values") or [])
    assert "'CANCELLED'" in str(picked.env["sql_used"])
    assert _normalised(picked.env) == ["value_normalised:shipments.status:cancelled->CANCELLED"]


def test_n1_readings_that_agree_once_read_are_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """N1 and N5: two readings that differ only in how the value is written agree on the
    true count; the agreed answer carries the read-as line."""
    _flags(monkeypatch, diff=True)
    ref = R09_REF.replace("COUNT(*) AS n", "COUNT(*) AS in_transit_count")
    asked = _ask(
        monkeypatch, tmp_path, asked=VAGUE_Q, planted=[R09_CARD, ref], door="readings"
    )
    truth = _one(asked.db, ref)
    text = _served(asked.env, truth, column="in_transit_count")
    assert "The readings I considered all return this same result." in text, text
    assert "it matches only IN_TRANSIT." in text, text
    assert "askback_diff:agree" in asked.env["assumptions"]
    assert len(_normalised(asked.env)) == 1


# -- LIKE guards L-a .. L-g, pick door -----------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "ref", "line"),
    [
        (
            "SELECT COUNT(*) AS n FROM shipments WHERE status NOT LIKE '%cancel%'",
            "SELECT COUNT(*) AS n FROM shipments WHERE status <> 'CANCELLED'",
            "I read NOT LIKE '%cancel%' on shipments.status without regard to case; "
            "it matches only CANCELLED.",
        ),
        (
            "SELECT COUNT(*) AS n FROM shipments WHERE status LIKE '%in_transit%'",
            "SELECT COUNT(*) AS n FROM shipments WHERE status = 'IN_TRANSIT'",
            "I read LIKE '%in_transit%' on shipments.status without regard to case; "
            "it matches only IN_TRANSIT.",
        ),
        (
            "SELECT COUNT(*) AS n FROM shipments WHERE NOT (status LIKE '%cancel%')",
            "SELECT COUNT(*) AS n FROM shipments WHERE status <> 'CANCELLED'",
            "I read NOT LIKE '%cancel%' on shipments.status without regard to case; "
            "it matches only CANCELLED.",
        ),
    ],
    ids=["l_a_not_like", "l_b_underscore_between_letters", "l_a_not_over_parens"],
)
def test_like_reads_case_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str, ref: str, line: str
) -> None:
    picked = _pick(monkeypatch, tmp_path, sql)
    assert picked.db is not None
    text = _served(picked.env, _one(picked.db, ref))
    assert line in text, text
    assert "ILIKE" in str(picked.env["sql_used"])


@pytest.mark.parametrize(
    ("sql", "column", "listed"),
    [
        (
            "SELECT COUNT(*) AS n FROM shipments WHERE status LIKE '%del%'",
            "status",
            ("DELAYED", "DELIVERED"),
        ),
        ("SELECT COUNT(*) AS n FROM shipments WHERE status LIKE '%in transit%'", "status", ()),
        ("SELECT COUNT(*) AS n FROM shipments WHERE status LIKE '%ca%'", "status", ()),
        (
            "SELECT COUNT(*) AS n FROM shipments WHERE destination_location_id LIKE 'loc-%'",
            "destination_location_id",
            (),
        ),
        ("SELECT COUNT(*) AS n FROM shipments WHERE status ILIKE '%in transit%'", "status", ()),
    ],
    ids=["l_c_two_values", "l_d_no_separator_fold", "l_e_three_letters", "l_f_edge", "l_g_ilike"],
)
def test_like_outside_the_guards_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str, column: str, listed: tuple[str, ...]
) -> None:
    picked = _pick(monkeypatch, tmp_path, sql)
    assert picked.db is not None
    text = _refused(picked.env, column=column, listed=listed)
    if listed:  # L-c: neither count nor their sum
        delayed = _one(picked.db, "SELECT COUNT(*) FROM shipments WHERE status = 'DELAYED'")
        delivered = _one(picked.db, "SELECT COUNT(*) FROM shipments WHERE status = 'DELIVERED'")
        for figure in (delayed, delivered, delayed + delivered):
            assert f" {figure} " not in f" {text} ", (figure, text)


# -- N4: only the literal changes -------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "ref"),
    [
        (
            "SELECT COUNT(*) AS n FROM shipments s WHERE COALESCE(s.status, '') <> 'Cancelled'",
            "SELECT COUNT(*) AS n FROM shipments s WHERE COALESCE(s.status, '') <> 'CANCELLED'",
        ),
        (
            "SELECT COUNT(*) AS n FROM shipments WHERE UPPER(status) = 'In Transit'",
            "SELECT COUNT(*) AS n FROM shipments WHERE UPPER(status) = 'IN_TRANSIT'",
        ),
    ],
    ids=["coalesce_keeps_null_rows", "upper_wrapper"],
)
def test_n4_only_the_literal_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str, ref: str
) -> None:
    def _null_status(client: TestClient, db: Path) -> None:
        con = duckdb.connect(str(db))
        try:
            con.execute("UPDATE shipments SET status = NULL WHERE shipment_id = 'SH-001'")
        finally:
            con.close()

    from dms_executor.envelope import assert_envelope_valid

    _flags(monkeypatch)
    out: dict[str, Any] = {}

    def _card_then_pick(client: TestClient, db: Path) -> None:
        _null_status(client, db)
        first = client.post(
            "/v1/chat/ask", json={"question": VAGUE_Q, "session_id": "ses_ln", "space_id": OPS}
        )
        card = first.json()["clarify"]
        reading = next(r for r in card["readings"] if r["label"] == "Reading 1")
        chosen = client.post(
            "/v1/chat/clarify/pick",
            json={"clarify_id": card["clarify_id"], "reading_id": reading["reading_id"]},
        )
        out["env"] = chosen.json()
        assert_envelope_valid(out["env"])

    asked = _ask(
        monkeypatch,
        tmp_path,
        asked=VAGUE_Q,
        planted=[sql, _OTHER],
        door="readings",
        before=_card_then_pick,
    )
    env = out["env"]
    text = _served(env, _one(asked.db, ref))
    # The Title-Case literal is withheld by the mask (amendment 2026-12-03c).
    assert "I read the value written for shipments.status as " in text, text
    assert "'Cancelled'" not in text and "'In Transit'" not in text, text
    assert _normalised(env)[0].startswith("value_normalised:shipments.status:<withheld>->")
    used = str(env["sql_used"])
    assert ("COALESCE" in used) == ("COALESCE" in sql) and ("UPPER" in used) == ("UPPER" in sql)


# -- A1, A2, X, M: refused as today -----------------------------------------------------------


def test_a1_two_stored_values_that_fold_to_the_literal_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE status = 'in transit'"

    def _two(client: TestClient, db: Path) -> None:
        con = duckdb.connect(str(db))
        try:
            con.execute("UPDATE shipments SET status = 'In Transit' WHERE shipment_id = 'SH-000'")
        finally:
            con.close()

    from dms_executor.envelope import assert_envelope_valid

    _flags(monkeypatch)
    out: dict[str, Any] = {}

    def _card_then_pick(client: TestClient, db: Path) -> None:
        _two(client, db)
        card = client.post(
            "/v1/chat/ask", json={"question": VAGUE_Q, "session_id": "ses_ln", "space_id": OPS}
        ).json()["clarify"]
        reading = next(r for r in card["readings"] if r["label"] == "Reading 1")
        out["env"] = client.post(
            "/v1/chat/clarify/pick",
            json={"clarify_id": card["clarify_id"], "reading_id": reading["reading_id"]},
        ).json()
        assert_envelope_valid(out["env"])

    _ask(
        monkeypatch,
        tmp_path,
        asked=VAGUE_Q,
        planted=[sql, _OTHER],
        door="readings",
        before=_card_then_pick,
    )
    _refused(out["env"], column="status", listed=("IN_TRANSIT",))


@pytest.mark.parametrize(
    ("sql", "column"),
    [
        ("SELECT COUNT(*) AS n FROM shipments WHERE element_code = 'NI'", "element_code"),
        ("SELECT COUNT(*) AS n FROM shipments WHERE terms_code = 'net 30'", "terms_code"),
        ("SELECT COUNT(*) AS n FROM shipments WHERE grade_code = 'a-'", "grade_code"),
        ("SELECT COUNT(*) AS n FROM shipments WHERE manager_name = 'ops lead'", "manager_name"),
        ("SELECT COUNT(*) AS n FROM shipments WHERE region = 'zone ab'", "region"),
        ("SELECT COUNT(*) AS n FROM shipments WHERE status ILIKE 'in transit'", "status"),
        ("SELECT COUNT(*) AS n FROM shipments WHERE status = 'Canceled'", "status"),
        ("SELECT COUNT(*) AS n FROM shipments WHERE UPPER(carrier) = 'DHL'", "carrier"),
        ("SELECT COUNT(*) AS n FROM shipments WHERE carrier = 'dhl my'", "carrier"),
        # 'delayed' folds to DELAYED, but LEFT(status, 3) = 'DEL' also selects DELIVERED:
        # the exactness probe refuses it.
        ("SELECT COUNT(*) AS n FROM shipments WHERE LEFT(status, 3) = 'delayed'", "status"),
    ],
    ids=[
        "a2_case_bearing_column",
        "x_digit",
        "x_edge_sign",
        "x_personal_column",
        "x_41_values",
        "x_ilike",
        "x_semantic_misspelling",
        "x_dhl",
        "x_column_not_cleared",
        "x_wrapper_not_exact",
    ],
)
def test_refused_as_today(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str, column: str
) -> None:
    picked = _pick(monkeypatch, tmp_path, sql, extra=True)
    text = _refused(picked.env, column=column)
    if column == "manager_name":
        dumped = json.dumps(picked.env, default=str).lower()
        assert "ops lead" not in dumped and "tan mei ling" not in dumped, dumped[:400]
    else:
        assert "Stored values of" in text or "values" in text, text


def test_a_column_with_two_spellings_of_one_value_reads_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Rule 4 alone: 'in transit' folds to IN_TRANSIT only, but the column also stores
    DELAYED and 'Delayed' (redteam B-057's shape). Nothing in it is read."""

    def _variant(_client: TestClient, db: Path) -> None:
        con = duckdb.connect(str(db))
        try:
            con.execute("UPDATE shipments SET status = 'Delayed' WHERE shipment_id = 'SH-003'")
        finally:
            con.close()

    sql = "SELECT COUNT(*) AS n FROM shipments WHERE status = 'in transit'"
    picked = _pick(monkeypatch, tmp_path, sql, prepare=_variant)
    _refused(picked.env, column="status", listed=("IN_TRANSIT",))


def test_m_two_misses_refuse_on_the_one_that_does_not_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = (
        "SELECT COUNT(*) AS n FROM shipments "
        "WHERE status = 'In Transit' AND carrier = 'DHL'"
    )
    picked = _pick(monkeypatch, tmp_path, sql)
    text = _refused(picked.env, column="carrier", listed=("DHL MY",))
    assert "shipments.status" not in text, text


def test_a_column_the_ontology_tags_non_personal_is_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``carrier`` is not cleared by name (x_column_not_cleared). The ontology this ask
    binds tags it non_personal with a source and a field: the pick then reads it."""
    from dms_executor import Executor
    from dms_executor.ontology import demo_ontology

    def _turn(self: Any, space_id: str | None) -> Any:
        onto = demo_ontology(Path(self._engine_lake()))
        onto.non_personal = [  # type: ignore[attr-defined]
            {"table": "shipments", "column": "carrier", "source": "steward", "field": "carrier"}
        ]
        return onto

    monkeypatch.setattr(Executor, "_demo_turn_ontology", _turn)
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE carrier = 'dhl my'"
    picked = _pick(monkeypatch, tmp_path, sql)
    assert picked.db is not None
    ref = "SELECT COUNT(*) AS n FROM shipments WHERE carrier = 'DHL MY'"
    text = _served(picked.env, _one(picked.db, ref))
    assert "I read 'dhl my' as DHL MY, the value stored in shipments.carrier." in text, text


# -- Z, C: zeros and exact values -------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "read"),
    [
        (
            "SELECT COUNT(*) AS n FROM shipments WHERE status = 'cancelled' AND carrier = 'GDEX'",
            True,
        ),
        (ZERO, False),
        (R09_REF, False),
        (R22_REF, False),
    ],
    ids=["z_true_zero_after_reading", "z_exact_zero", "c_r09_ref", "c_r22_ref"],
)
def test_zeros_and_exact_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str, read: bool
) -> None:
    picked = _pick(monkeypatch, tmp_path, sql)
    assert picked.db is not None
    truth = _one(picked.db, sql.replace("'cancelled'", "'CANCELLED'"))
    text = _served(picked.env, truth)
    assert ("I read" in text) is read, text
    assert bool(_normalised(picked.env)) is read
    if not read:
        assert picked.env["sql_used"] == sql


# -- V: the VQ door is never rewritten ---------------------------------------------------------


def test_v_the_vq_door_is_not_rewritten(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from test_impossible_filter_zero_01 import R09_Q

    sql = "SELECT COUNT(*) AS n FROM shipments WHERE status = 'in transit'"
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[sql], door="vq")
    # The registered statement is never rewritten, so it is not served as L0. Its wrong
    # spelling falls through to the generative door (F-TBD-115 PR-b), which reads it as
    # the stored value and says so; that is an L2 answer, not the verified query.
    assert asked.env["badge"] != "L0_CERTIFIED"
    stored = "SELECT COUNT(*) FROM shipments WHERE status = 'IN_TRANSIT'"
    text = _served(asked.env, _one(asked.db, stored))
    assert "I read 'in transit' as IN_TRANSIT" in text, text


# -- the held Yes (demo Space) ------------------------------------------------------------------


def test_a_held_yes_reads_the_literal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.reconfirm import _save_pending

    monkeypatch.setenv("DMS_RECONFIRM_RUN_HELD", "1")
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE status != 'cancelled'"
    out: dict[str, Any] = {}

    def _yes(client: TestClient, db: Path) -> None:
        token = _save_pending(
            {
                "question": "how many shipments are not cancelled",
                "sql": sql,
                "grantable": ["shipments"],
                "reason_code": "undeclared_join",
                "definition": "shipments not cancelled",
                "space_id": OPS,
                "session_id": "ses_ln",
            }
        )
        resp = client.post("/v1/chat/ask/confirm", json={"token": token, "yes": True})
        assert resp.status_code == 200, resp.text
        out["env"] = resp.json()
        assert_envelope_valid(out["env"])

    asked = _ask(monkeypatch, tmp_path, asked=VAGUE_Q, planted=[_OTHER], before=_yes)
    env = out["env"]
    ref = "SELECT COUNT(*) AS n FROM shipments WHERE status <> 'CANCELLED'"
    text = _served(env, _one(asked.db, ref))
    assert "I read 'cancelled' as CANCELLED, the value stored in shipments.status." in text
    assert _normalised(env) == ["value_normalised:shipments.status:cancelled->CANCELLED"]


def test_the_ask_binding_does_not_outlive_its_ask() -> None:
    """A bound ontology's groups and tags are gone once the ask's binding closes."""
    from dms_executor.ontology import Ontology
    from dms_executor.stated_values import (
        _ASK_GROUPS,
        _ASK_TAGS,
        bind_ask_values,
        bind_value_groups,
        reset_ask_values,
    )

    onto = Ontology()
    onto.non_personal = [  # type: ignore[attr-defined]
        {"table": "shipments", "column": "carrier", "source": "steward", "field": "carrier"}
    ]
    before = (_ASK_GROUPS.get(), _ASK_TAGS.get())
    tokens = bind_ask_values()
    bind_value_groups(onto)
    assert ("shipments", "carrier") in _ASK_TAGS.get()
    reset_ask_values(tokens)
    assert (_ASK_GROUPS.get(), _ASK_TAGS.get()) == before
