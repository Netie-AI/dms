"""DMS_ONTO_ASK=1: only what a steward confirmed reaches the planner (dms#284, dms#520).

Every case posts ``POST /v1/chat/ask`` and asserts the envelope, the text and the rows
(rules 10 and 10a). The model is scripted (``onto_rig``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from dms_core.control_plane.onto_data import ontology_data_store
from dms_executor.envelope import assert_envelope_valid
from onto_companies import Company, Q, by, flt, link, logistics, mea, obj, trading
from onto_rig import ACTOR, Rig


@pytest.fixture()
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Rig, Company, str]:
    rig, company = Rig(tmp_path, monkeypatch), trading()
    return rig, company, rig.land(company)


SALES = Q("What are our total {m|sales}?", None, {"measures": ["sales"]})


def _script(rig: Rig, *questions: Q) -> None:
    for q in questions:
        rig.model.plans[q.text] = [q.full_plan()]


def _refused(env: dict[str, Any], reason: str) -> str:
    assert_envelope_valid(env)
    assert (env["badge"], env["abstained"], env["abstain_reason"]) == ("ABSTAIN", True, reason), env
    assert env["rows"] == [] and env["values"] == [] and env["sql_used"] is None
    return str(env["text"])


def test_nothing_confirmed_is_said_before_any_model_call(shop: Any) -> None:
    rig, company, space = shop
    _script(rig, SALES)
    assert "Nothing is confirmed" in _refused(rig.ask(SALES.text, space), "no_confirmed_ontology")
    # Proposed and refused items are not confirmed either.
    store = ontology_data_store()
    got = store.store_proposal(
        {
            "status": "proposed",
            "import_items": [{"kind": k, "payload": p} for k, p in company.confirmed],
        },
        created_by=ACTOR,
        space_id=space,
    )
    _refused(rig.ask(SALES.text, space), "no_confirmed_ontology")
    for row in got["items"]:
        store.revoke(row["id"], actor=ACTOR)
    _refused(rig.ask(SALES.text, space), "no_confirmed_ontology")
    assert rig.model.sent == []


def test_with_rest_a_space_moves_over_only_when_something_is_confirmed(
    shop: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, company, space = shop
    other = rig.land(logistics())
    rig.seed(company, space)
    _script(rig, SALES)
    monkeypatch.setenv("DMS_ONTO_ASK_REST", "1")
    assert rig.ask(SALES.text, space).get("plan_origin") == "ontology_plan"
    # Nothing confirmed there: the next lane is asked. The rig has no model for it, so it is
    # caught at its door.
    went: list[str | None] = []

    def plain(question: str, **kw: Any) -> None:
        went.append(kw["space_id"])
        raise LookupError("the old lane was asked")

    monkeypatch.setattr("dms_executor.plain_path.take_plain", plain)
    with pytest.raises((AssertionError, LookupError), match="the old lane was asked"):
        rig.ask(SALES.text, other)
    assert len(went) == 1
    monkeypatch.setenv("DMS_ONTO_ASK_REST", "true")
    _refused(rig.ask(SALES.text, other), "no_confirmed_ontology")


def test_with_rest_a_gap_goes_to_the_old_lane_and_the_answer_says_so(
    shop: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, company, space = shop
    rig.seed(company, space)
    gap = next(q for q in company.questions if "average order value" in q.text)
    _script(rig, SALES, gap)
    monkeypatch.setenv("DMS_ONTO_ASK_REST", "1")
    sure = rig.ask(SALES.text, space)
    assert "not confirmed a definition" not in sure["text"]
    old: list[dict[str, Any]] = []

    def plain(question: str, **_kw: Any) -> dict[str, Any]:
        env = {k: v for k, v in sure.items() if k not in ("plan_origin", "not_confirmed")}
        old.append({**env, "assumptions": list(env.get("assumptions") or [])})
        return dict(old[-1])

    monkeypatch.setattr("dms_executor.plain_path.take_plain", plain)
    env = rig.ask(gap.text, space)
    assert_envelope_valid(env)
    assert len(old) == 1 and env["rows"] == sure["rows"] and not env["abstained"]
    assert env["text"].endswith("Your company has not confirmed a definition for it yet.")
    assert "not_confirmed:no_declared_measure" in env["assumptions"]
    # The old lane has nothing either: the reply that names the gap is the useful one.
    refused = rig.ask("nothing", space)
    monkeypatch.setattr("dms_executor.plain_path.take_plain", lambda q, **_k: dict(refused))
    _refused(rig.ask(gap.text, space), "no_declared_measure")


def test_another_spaces_ontology_is_not_ours(shop: Any) -> None:
    rig, company, space = shop
    other = rig.land(logistics())
    rig.seed(company, space)  # confirmed for the shop only
    _script(rig, SALES)
    _refused(rig.ask(SALES.text, other), "no_confirmed_ontology")
    assert rig.model.sent == []


def test_what_leaves_dms_is_confirmed_and_masked(shop: Any) -> None:
    rig, company, space = shop
    rig.seed(company, space)
    _script(rig, SALES)
    env = rig.ask(SALES.text, space)
    assert env["abstained"] is False
    first = json.dumps(rig.model.sent[0])
    for name in ("late_orders", "shipped from", "Customer", "Rice"):
        assert name in first, name
    # A waiting measure and link, a refused measure, and any SQL stay here.
    for hidden in ("average_order_value", "counted in", "booked", "SUM(", "bronze."):
        assert hidden not in first, hidden


def test_a_personal_column_goes_out_masked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path, monkeypatch)
    people = Company(
        "people",
        {
            "guests": [
                ("guest_id", "email", "town"),
                (1, "ada@example.com", "Ipoh"),
                (2, "bob@example.com", "Klang"),
            ]
        },
        [
            obj("guests", "guest_id", "Guest"),
            mea("guests", "guests", "COUNT(*)", "number of guests"),
        ],
        [],
        [],
        [],
    )
    space = rig.land(people)
    rig.seed(people, space)
    q = Q("How many {m|guests}?", None, {"measures": ["guests"]})
    _script(rig, q)
    env = rig.ask(q.text, space)
    assert env["rows"] == [{"guests": 2}] and "2" in env["text"]
    wire = json.dumps(rig.model.sent)
    assert "ada@example.com" not in wire and "DMSMASK_" in wire and "Ipoh" in wire


def test_a_link_that_stopped_fitting_is_not_used(tmp_path: Path, monkeypatch: Any) -> None:
    """Three incidents name a trip that is gone. The confirm does not outrank the data."""
    rig, company = Rig(tmp_path, monkeypatch), logistics()
    space = rig.land(company)
    rig.seed(company, space)
    q = Q(
        "{m|Incidents} {b|by driver}?",
        None,
        {"measures": ["incident_count"], "by": [by("Driver", "driver")]},
    )
    _script(rig, q)
    env = rig.ask(q.text, space)
    text = _refused(env, "no_declared_link")
    assert "Incident" in text and "Driver" in text
    assert env["not_confirmed"]["from"] == "Incident"
    assert "happened on" not in json.dumps(rig.model.sent[0])


def test_the_reply_names_what_waits(shop: Any) -> None:
    rig, company, space = shop
    rig.seed(company, space)
    q = next(q for q in company.questions if "average order value" in q.text)
    _script(rig, q)
    env = rig.ask(q.text, space)
    text = _refused(env, "no_declared_measure")
    assert "average order value" in text and "sales" in text and "propose" in text
    assert env["not_confirmed"]["waiting"] is True
    # Nothing after the lane may offer another way in.
    assert "reconfirm" not in env


def test_his_word_is_not_the_stewards_so_he_is_asked(shop: Any) -> None:
    rig, company, space = shop
    rig.seed(company, space)
    said = Q("What is our {m|turnover}?", None, {"measures": ["sales"]})
    again = Q("What is our {m|sales}?", None, {"measures": ["sales"]})
    _script(rig, said, again)
    env = rig.ask(said.text, space)
    assert "turnover" in _refused(env, "measure_unclear")
    picked = rig.client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": env["clarify"]["clarify_id"], "reading_id": "r1"},
    )
    assert picked.status_code == 200, picked.text
    assert picked.json()["abstained"] is False
    assert (
        picked.json()["rows"][0]["sales"]
        == rig.sql("SELECT SUM(amount) FROM bronze.order_lines WHERE state <> 'cancelled'")[0][0]
    )


def test_a_synonym_the_steward_wrote_is_enough(shop: Any) -> None:
    rig, company, space = shop
    ids = rig.seed(company, space)
    rig.post(
        f"/review/items/{ids['sales']}",
        space_id=space,
        decision="confirm",
        changes={"synonyms": "turnover, takings"},
    )
    said = Q("What is our {m|turnover}?", None, {"measures": ["sales"]})
    _script(rig, said)
    assert rig.ask(said.text, space)["abstained"] is False


def test_the_link_he_picks_answers(shop: Any) -> None:
    rig, company, space = shop
    rig.seed(company, space)
    q = next(q for q in company.questions if q.text == "Number of orders by warehouse?")
    _script(rig, q)
    env = rig.ask(q.text, space)
    text = _refused(env, "link_unclear")
    assert "shipped from" in text and "billed from" in text
    second = env["clarify"]["readings"][1]
    assert second["label"] == "billed from"
    asked = "Number of orders by warehouse? (Warehouse: billed from, Order.bill_from)"
    rig.model.plans[asked] = [
        Q(
            "{m|Number of orders} {b|by warehouse? (Warehouse: billed from, Order.bill_from)}",
            None,
            {"measures": ["orders"], "by": [by("Warehouse", "wh_name", through="Order.bill_from")]},
        ).full_plan()
    ]
    got = rig.client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": env["clarify"]["clarify_id"], "reading_id": "r2"},
    ).json()
    assert got["abstained"] is False, got
    truth = rig.sql(
        "SELECT w.wh_name, COUNT(*) FROM bronze.orders o JOIN bronze.warehouses w "
        "ON w.wh_code = o.bill_from GROUP BY 1"
    )
    assert {tuple(r.values()) for r in got["rows"]} == set(truth)


def test_blank_pointers_stay_in_the_total(tmp_path: Path, monkeypatch: Any) -> None:
    rig = Rig(tmp_path, monkeypatch)
    jobs = Company(
        "jobs",
        {
            "areas": [("area_code", "area"), ("A", "Hill"), ("B", "Port")],
            "crews": [("crew_code", "area_code"), ("C1", "A"), ("C2", "B")],
            "jobs": [("job_no", "crew_code", "pay"), (1, "C1", 10), (2, "C2", 20), (3, None, 40)],
        },
        [
            obj("areas", "area_code", "Area"),
            obj("crews", "crew_code", "Crew"),
            obj("jobs", "job_no", "Job"),
            link("jobs", "crew_code", "crews", "crew_code", "done by"),
            link("crews", "area_code", "areas", "area_code", "works in"),
            mea("pay", "jobs", "SUM(pay)", "pay for jobs"),
        ],
        [],
        [],
        [],
    )
    space = rig.land(jobs)
    rig.seed(jobs, space)
    crew = Q("{m|Pay} {b|by crew}?", None, {"measures": ["pay"], "by": [by("Crew", "crew_code")]})
    area = Q("{m|Pay} {b|by area}?", None, {"measures": ["pay"], "by": [by("Area", "area")]})
    _script(rig, crew, area)
    rows = rig.ask(crew.text, space)["rows"]
    assert sorted((str(r["crew_code"]), r["pay"]) for r in rows) == [
        ("C1", 10),
        ("C2", 20),
        ("None", 40),
    ]
    # Going on through a blank would lose the 40, so it is said instead.
    assert "without losing them" in _refused(rig.ask(area.text, space), "cannot_plan")


def test_a_ticked_file_narrows_what_may_be_used(shop: Any) -> None:
    rig, company, space = shop
    rig.seed(company, space)
    q = Q(
        "Show {m|sales} {b|by region}.",
        None,
        {"measures": ["sales"], "by": [by("Customer", "region")]},
    )
    _script(rig, q)
    res = rig.client.post(
        "/v1/chat/ask",
        json={"question": q.text, "space_id": space, "grounded_tables": ["bronze.order_lines"]},
    )
    assert res.status_code == 200, res.text
    _refused(res.json(), "no_declared_object")
    assert "Customer" not in json.dumps(rig.model.sent[0]["messages"][0])


def test_a_value_that_is_not_there_is_never_a_zero(shop: Any) -> None:
    rig, company, space = shop
    rig.seed(company, space)
    q = Q(
        "{m|Sales} {f|to the Moon}?",
        None,
        {"measures": ["sales"], "filters": [flt("Customer", "region", "=", "Moon")]},
    )
    _script(rig, q)
    _refused(rig.ask(q.text, space), "plan_not_usable")


def test_no_model_is_no_answer(shop: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.ov_chat import CODE_UNREACHABLE, OvCallError

    rig, company, space = shop
    rig.seed(company, space)

    def down(*_a: Any, **_k: Any) -> Any:
        raise OvCallError(CODE_UNREACHABLE)

    monkeypatch.setattr("dms_executor.plain_path.ov_chat", down)
    _refused(rig.ask(SALES.text, space), "model_unavailable")


@pytest.mark.parametrize("value", [None, "0", "true", " 1", "1 ", "yes"])
def test_only_the_exact_digit_turns_it_on(shop: Any, monkeypatch: Any, value: str | None) -> None:
    rig, company, space = shop
    rig.seed(company, space)
    if value is None:
        monkeypatch.delenv("DMS_ONTO_ASK")
    else:
        monkeypatch.setenv("DMS_ONTO_ASK", value)
    # The plain path runs as it did: its own tool, its own SQL, no ontology fields.
    monkeypatch.setenv("DMS_PLAIN_PATH", "1")
    rig.model.sqls[SALES.text] = "SELECT SUM(amount) AS sales FROM bronze.order_lines"
    env = rig.ask(SALES.text, space)
    assert "ontology_used" not in env and "not_confirmed" not in env
    assert all("plan_answer" not in json.dumps(s["tools"]) for s in rig.model.sent)
    off = rig.client.get("/v1/ontology/review", params={"space_id": space})
    unknown = rig.client.get("/v1/ontology/nosuch", params={"space_id": space})
    assert off.status_code == unknown.status_code == 404
    assert off.json()["detail"] == unknown.json()["detail"].replace("nosuch", "review")
    assert "/v1/ontology/review" not in rig.client.get("/openapi.json").text


def test_the_gate_reads_date_trunc_only_for_this_lane() -> None:
    """The one allowed shape added to rule 16's gate, and what it still refuses."""
    from dms_executor.onto_ask import DATE_BUCKETS
    from dms_executor.ontology import Ontology
    from dms_executor.space_ontology import unverified_join_reason

    onto = Ontology()
    onto.add_object("a.line", "a.line", ["line_id"])
    onto.add_object("a.head", "a.head", ["head_id"])
    onto.add_link("l", "a.line", ["head_id"], "a.head", ["head_id"])
    from dataclasses import replace

    onto.links["l"] = replace(onto.links["l"], cardinality="many_to_one", max_fanout=1)
    onto.verified = True
    cols = {"a.line": {"line_id", "head_id", "x"}, "a.head": {"head_id", "d", "fee"}}
    join = "FROM a.line f JOIN a.head h ON f.head_id = h.head_id"

    def why(select: str, tail: str = "", fns: Any = DATE_BUCKETS) -> str | None:
        return unverified_join_reason(
            f"SELECT {select} {join} {tail}", onto, [], columns_of=cols, row_functions=fns
        )

    month = "DATE_TRUNC('month', h.d)"
    assert why(f"{month} AS m, SUM(f.x)", f"GROUP BY {month}") is None
    assert "fan_trap" in str(why(f"{month} AS m, SUM(f.x)", f"GROUP BY {month}", ()))
    for select in (
        "SUM(h.fee)",
        f"COUNT({month})",
        f"COUNT(DISTINCT {month})",
        f"SUM(h.fee * MONTH({month}))",
        # Beside a child's column, or the older sqlglot reads a bare LIST as a plain listing
        # and refuses it one rule earlier.
        f"SUM(f.x), LIST({month})",
    ):
        assert "fan_trap" in str(why(select)), select
    assert str(why(f"LIST({month})")).startswith("unverified_join:")


def test_a_table_read_twice_is_let_through_only_when_named() -> None:
    from dms_executor.total_guard import repeated_input_reason

    twice = (
        "SELECT COUNT(*) FROM s.trips t JOIN s.places a ON a.c = t.o JOIN s.places b ON b.c = t.d"
    )
    assert "repeated_input" in str(repeated_input_reason(twice))
    assert repeated_input_reason(twice, once=frozenset({"places"})) is None
    fact = "SELECT SUM(t.x) FROM s.trips t JOIN s.trips u ON t.o = u.o"
    assert "repeated_input" in str(repeated_input_reason(fact, once=frozenset({"places"})))


def test_a_seeded_space_is_left_alone(shop: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    rig, _company, _space = shop
    demo = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    rig.get("/review", 404, space_id=demo)
    monkeypatch.setenv("DMS_PLAIN_PATH", "1")
    rig.model.sqls["How many locations?"] = "SELECT COUNT(*) AS n FROM locations"
    env = rig.ask("How many locations?", demo)
    assert env.get("plan_origin") != "ontology_plan" and "not_confirmed" not in env
