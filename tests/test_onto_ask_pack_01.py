"""62 questions over three made-up companies, before and after DMS_ONTO_ASK (dms#284).

**Scripted, never a live score.** The model is a script (``onto_companies``): the free SQL
is what a model writes when nobody told it that a cancelled line is not a sale, and the
plans are what a careful model sends. What is measured is the harness: with the same
question, does a wrong figure reach the person. The answer each is graded against is
hand-written SQL that shares nothing with the compiler.

``test_a_careless_model`` sends plans that drop, invent or relabel things on purpose. That
is where wrong answers would come from, so zero wrong is asserted there too.

Run with ``-s`` to read the table.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from onto_companies import COMPANIES, Company, Q
from onto_rig import Rig, grade


def test_the_pack_is_big_enough() -> None:
    questions = [q for make in COMPANIES for q in make().questions]
    assert len(questions) >= 60
    assert len({q.text for q in questions}) == len(questions)
    assert sum(1 for q in questions if q.reason) >= 15


def _ready(make: Any, tmp_path: Path, mp: pytest.MonkeyPatch) -> tuple[Company, Rig, str]:
    company = make()
    rig = Rig(tmp_path, mp)
    space = rig.land(company)
    rig.seed(company, space)
    return company, rig, space


def _tell(name: str, run: str, got: list[str]) -> None:
    print(
        f"\n{name:10} {run:9} right={got.count('right')} wrong={got.count('wrong')} "
        f"not_answered={got.count('not answered')} of {len(got)}"
    )


@pytest.mark.parametrize("make", COMPANIES, ids=lambda f: f.__name__)
def test_before_and_after(make: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    company, rig, space = _ready(make, tmp_path, monkeypatch)
    before, after = [], []
    for q in company.questions:
        truth = rig.sql(q.truth) if q.truth else None
        rig.model.sqls[q.text] = q.free or q.truth or ""
        rig.model.plans[q.text] = [q.full_plan()]

        monkeypatch.delenv("DMS_ONTO_ASK")
        monkeypatch.setenv("DMS_PLAIN_PATH", "1")
        before.append(grade(rig.ask(q.text, space), truth))
        monkeypatch.setenv("DMS_ONTO_ASK", "1")
        monkeypatch.setenv("DMS_PLAIN_PATH", "0")

        env = rig.ask(q.text, space)
        got = grade(env, truth)
        after.append(got)
        _check(q, env, got)
    _tell(company.name, "before", before)
    _tell(company.name, "after", after)
    assert after.count("wrong") == 0
    assert after.count("right") == sum(1 for q in company.questions if not q.reason)
    # The pack can fail: the same questions without a confirmed meaning go wrong.
    assert before.count("wrong") > 0


def _check(q: Q, env: dict[str, Any], got: str) -> None:
    assert_envelope_valid(env)
    text = str(env["text"])
    if q.reason:
        assert (got, env["abstain_reason"]) == ("not answered", q.reason), (q.text, env)
        assert not env.get("rows") and not env.get("sql_used") and "It is" not in text
        if q.reason == "link_unclear":
            assert len(env["clarify"]["readings"]) == 2, env["clarify"]
        else:
            assert env["not_confirmed"]["reason"] == q.reason
            assert env["not_confirmed"]["can_propose"] is (q.reason != "cannot_plan")
        return
    assert got == "right", (q.text, text, env.get("assumptions"), env.get("sql_used"))
    used = env["ontology_used"]
    for name in [m["title"] for m in used["measures"]] or [used["objects"][0]["title"]]:
        assert name in text, (name, text)
    for x in used["links"]:
        assert f"{x['from']} to {x['to']} by {x['on']}" in text, text
    assert env["plan_origin"] == "ontology_plan"


# ---------------------------------------------------------------- a careless model
def _relabel(plan: dict[str, Any], old: str, new: str | None) -> dict[str, Any]:
    out = copy.deepcopy(plan)
    if new is None:
        out["question_parts"] = [p for p in out["question_parts"] if p["used_in"] != old]
    for part in out["question_parts"]:
        if part["used_in"] == old:
            part["used_in"] = new
    return out


def careless(q: Q, company: Company) -> list[tuple[str, dict[str, Any]]]:
    """Plans that would answer another question than the one asked."""
    plan = q.full_plan()
    out: list[tuple[str, dict[str, Any]]] = []
    if plan.get("filters"):
        bare = {**plan, "filters": []}
        out += [
            ("filter dropped", bare),
            ("filter dropped, words waved away", _relabel(bare, "filter", "nothing")),
            ("filter dropped, words left out", _relabel(bare, "filter", None)),
            ("filter dropped, words called a measure", _relabel(bare, "filter", "measure")),
        ]
    if plan.get("needs"):
        first = next(p["name"] for k, p in company.confirmed if k == "measure")
        close = {**plan, "needs": [], "measures": [first]}
        out += [
            ("closest measure, his words", _relabel(close, "need", "measure")),
            ("closest measure, words waved away", _relabel(close, "need", "nothing")),
            ("closest measure, still a need", close),
            (
                "a measure nobody confirmed",
                {**_relabel(close, "need", "measure"), "measures": ["made_up"]},
            ),
        ]
    if plan.get("having"):
        out.append(("another number", {**plan, "having": [{**plan["having"][0], "value": 4}]}))
    if plan.get("limit"):
        out.append(("another cut", {**plan, "limit": plan["limit"] + 1}))
        out.append(("a cut nobody can see", {**_relabel(plan, "limit", "nothing")}))
    for kind, item in company.waiting:
        if kind == "measure" and plan.get("measures"):
            out.append(("a waiting measure", {**plan, "measures": [item["name"]]}))
    if plan.get("measures"):
        out.append(("its own SQL", {**plan, "sql": "SELECT 1"}))
    return out


@pytest.mark.parametrize("make", COMPANIES, ids=lambda f: f.__name__)
def test_a_careless_model(make: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    company, rig, space = _ready(make, tmp_path, monkeypatch)
    got: list[str] = []
    for q in company.questions:
        truth = rig.sql(q.truth) if q.truth else None
        for how, plan in careless(q, company):
            rig.model.plans[q.text] = [plan]
            env = rig.ask(q.text, space)
            assert_envelope_valid(env)
            got.append(grade(env, truth))
            assert got[-1] != "wrong", (how, q.text, env["text"], env.get("rows"))
    _tell(company.name, "careless", got)
    assert len(got) >= 30


def test_the_near_miss_a_model_would_make(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The plural of a stored value, and a measure whose name sits inside a longer one."""
    _company, rig, space = _ready(COMPANIES[0], tmp_path, monkeypatch)
    plural = Q("What are our {m|sales} to hotels?", None, {"measures": ["sales"]})
    split = Q("How many late {m|orders} are there?", None, {"measures": ["orders"]})
    for q in (plural, split):
        rig.model.plans[q.text] = [q.full_plan()]
        env = rig.ask(q.text, space)
        assert_envelope_valid(env)
        assert env["abstained"] is True and not env["rows"], (q.text, env["text"])


def test_a_corrected_plan_is_served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One mistake is told to the model, and the second plan answers."""
    company, rig, space = _ready(COMPANIES[0], tmp_path, monkeypatch)
    q = next(q for q in company.questions if q.plan.get("filters") and not q.reason)
    good = q.full_plan()
    rig.model.plans[q.text] = [_relabel({**good, "filters": []}, "filter", None), good]
    env = rig.ask(q.text, space)
    assert grade(env, rig.sql(q.truth or "")) == "right"
    told = [m["content"] for s in rig.model.sent for m in s["messages"] if m["role"] == "tool"]
    assert any("not in question_parts" in t for t in told)


def test_a_tie_at_the_cut_is_not_hidden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    company, rig, space = _ready(COMPANIES[0], tmp_path, monkeypatch)
    counts = rig.sql("SELECT customer_id, COUNT(*) FROM bronze.orders GROUP BY 1")
    ranked = sorted((n for _c, n in counts), reverse=True)
    cut = next(i for i in range(1, len(ranked)) if ranked[i - 1] == ranked[i])
    q = Q(
        "{o|Top} {l|" + str(cut) + "} {b|customers} by {m|number of orders}",
        None,
        {
            "measures": ["orders"],
            "by": [{"object": "Customer", "property": "company"}],
            "order": [{"by": "orders", "direction": "desc"}],
            "limit": cut,
        },
    )
    rig.model.plans[q.text] = [q.full_plan()]
    env = rig.ask(q.text, space)
    assert len(env["rows"]) == sum(1 for n in ranked if n >= ranked[cut - 1]) > cut
