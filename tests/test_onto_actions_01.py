"""DMS's own objects: changed whole or not at all (dms#280, dms#285, dms#286).

The engine is tried on a memory store with a made-up source, then the same steps go over
HTTP on a real upload: a look at before and after, one approval, one undo. The Postgres
store runs the same engine cases in ``tests/control_plane/test_onto_actions_pg.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from dms_core.control_plane import onto_actions as oa
from onto_companies import trading
from onto_rig import Rig

SPACE = "5b1d3c5e-0000-4000-8000-000000000001"
ACTOR = "11111111-2222-3333-4444-555555555555"

ITEM = {
    "name": "items",
    "key": ["item_id"],
    "own_properties": [
        {"name": "min_stock", "type": "number", "title": "reorder level", "min": 0, "max": 1000},
        {"name": "note", "type": "text"},
        {"name": "state", "type": "text", "choices": ["open", "closed"]},
        {"name": "check_on", "type": "date"},
    ],
    "rules": [
        {
            "name": "not_above_shelf",
            "text": "The reorder level is above what the shelf holds.",
            "on": ["change"],
            "block_when": [
                {"left": {"property": "min_stock"}, "op": "is not empty"},
                {"left": {"property": "min_stock"}, "op": ">", "right": {"property": "shelf"}},
            ],
        },
    ],
}
BOX = {
    "name": "own:box",
    "own": True,
    "key": ["box_no"],
    "own_properties": [
        {"name": "label", "type": "text", "required": True},
        {"name": "state", "type": "text", "choices": ["open", "closed"]},
        {"name": "item", "type": "link", "to": "Item"},
        {"name": "lid", "type": "link", "to": "Lid", "one_to_one": True},
    ],
}
LID = {"name": "own:lid", "own": True, "key": ["lid_no"], "own_properties": []}


class Shelf:
    """The customer's rows. It has no way to write, which is the point."""

    rows = {str(i): {"item_id": i, "name": f"Rice {i}", "shelf": 50} for i in range(1, 6)}

    def row(self, kind: oa.ObjectType, key: Mapping[str, str]) -> dict[str, Any] | None:
        return dict(self.rows[key["item_id"]]) if key.get("item_id") in self.rows else None

    def children(self, link: oa.SourceLink, parent_key: str) -> list[dict[str, str]]:
        return [{"item_id": k} for k in self.rows if k != parent_key]


def catalog(**item: Any) -> oa.Catalog:
    kinds = [
        oa.declare(
            {**ITEM, **item}, item_id="i", title="Item", columns=["item_id", "name", "shelf"]
        ),
        oa.declare(BOX, item_id="b", title="Box", columns=[]),
        oa.declare(LID, item_id="l", title="Lid", columns=[]),
    ]
    link = oa.SourceLink("Item.name", "items", "name", "items")
    return oa.Catalog({k.name: k for k in kinds}, (link,))


class Bench:
    def __init__(self, store: Any = None) -> None:
        self.store = oa.MemoryThings() if store is None else store
        self.cat, self.shelf, self.ledger = catalog(), Shelf(), []  # type: ignore[var-annotated]
        self.fail = False

    def append(self, event: str, payload: dict[str, Any]) -> str:
        if self.fail:
            raise RuntimeError("ledger down")
        self.ledger.append((event, payload))
        return f"led_{len(self.ledger)}"

    def propose(self, *steps: dict[str, Any], **request: Any) -> oa.Run:
        body = request or {"steps": list(steps)}
        return oa.propose(body, self.cat, self.store, self.shelf, space=SPACE, actor=ACTOR)

    def apply(self, run: oa.Run) -> oa.Run:
        return oa.apply(
            run.id,
            self.cat,
            self.store,
            self.shelf,
            space=SPACE,
            actor=ACTOR,
            approval_ref="CHG-1",
            append=self.append,
        )

    def do(self, *steps: dict[str, Any], **request: Any) -> oa.Run:
        return self.apply(self.propose(*steps, **request))

    def refused(self, *steps: dict[str, Any], **request: Any) -> str:
        with pytest.raises(oa.ActionRefused) as why:
            self.propose(*steps, **request)
        return why.value.code

    def props(self, kind: str, **key: Any) -> dict[str, Any] | None:
        row = self.store.get(SPACE, kind, oa.key_text(key))
        return None if row is None or row.removed else row.props


@pytest.fixture()
def bench() -> Bench:
    return Bench()


def item(n: int = 1, action: str = "change", **values: Any) -> dict[str, Any]:
    return {"action": action, "type": "Item", "key": {"item_id": str(n)}, "set": values}


def box(n: int = 1, **values: Any) -> dict[str, Any]:
    return {"action": "create", "type": "Box", "key": {"box_no": str(n)}, "set": values}


def lid(n: int) -> dict[str, Any]:
    return {"action": "create", "type": "Lid", "key": {"lid_no": str(n)}, "set": {}}


def tie(n: int, name: str, action: str = "link", **to: Any) -> dict[str, Any]:
    step = {"action": action, "type": "Box", "key": {"box_no": str(n)}, "link": name}
    return {**step, "to": to} if to else step


def test_look_then_approve_then_undo(bench: Bench) -> None:
    run = bench.propose(item(min_stock=20, note="ask Tan first"))
    assert run.status == "waiting" and bench.props("items", item_id="1") is None
    assert [(f["name"], f["before"], f["after"]) for f in run.changes[0]["fields"]] == [
        ("min_stock", None, 20),
        ("note", None, "ask Tan first"),
    ]
    done = bench.apply(run)
    assert (done.status, done.entry_id, done.approval_ref) == ("applied", "led_1", "CHG-1")
    assert bench.props("items", item_id="1") == {"min_stock": 20, "note": "ask Tan first"}

    back = oa.undo(run.id, bench.store, space=SPACE, actor=ACTOR)
    assert bench.props("items", item_id="1") is not None  # an undo waits for approval too
    bench.apply(back)
    assert bench.props("items", item_id="1") in (None, {})
    for again in (run.id, back.id):
        with pytest.raises(oa.ActionRefused) as why:
            oa.undo(again, bench.store, space=SPACE, actor=ACTOR)
        assert why.value.code in {"already_undone", "cannot_undo"}
    # The ledger learns names and digests, never what a note says.
    assert "ask Tan" not in str(bench.ledger) and "min_stock" in str(bench.ledger)


def test_create_rules(bench: Bench) -> None:
    assert bench.refused({**box(label="A"), "type": "Crate"}) == "type_not_defined"
    assert bench.refused({**box(label="A"), "key": {}}) == "key_required"
    assert bench.refused(box()) == "property_required"
    assert bench.refused(item(9, "create", note="x")) == "source_type_read_only"
    bench.do(box(label="A"))
    assert bench.refused(box(label="B")) == "duplicate_key"
    assert bench.refused({**box(2, label="A"), "key": {"box_no": "900101-14-5678"}}) == (
        "key_value_invalid"
    )


def test_change_rules(bench: Bench) -> None:
    assert bench.refused(item(77, note="x")) == "object_not_found"
    assert bench.refused(item(1, name="Rice!")) == "source_property_read_only"
    assert bench.refused(item(1, colour="red")) == "property_not_defined"
    for bad in (
        {"min_stock": -1},
        {"min_stock": 5000},
        {"min_stock": "many"},
        {"min_stock": True},
        {"state": "ajar"},
        {"check_on": "31/3/2026"},
    ):
        assert bench.refused(item(1, **bad)) == "value_invalid", bad
    change = {"action": "change", "type": "Box", "key": {"box_no": "1"}, "set": {"state": "open"}}
    assert bench.refused(box(label="A"), change) == "created_in_same_action"
    bench.do(item(1, note="x"))
    assert bench.refused(item(1, note="x")) == "nothing_changes"


def test_link_rules(bench: Bench) -> None:
    bench.do(box(1, label="A"), box(2, label="B"), lid(1), lid(2))
    assert bench.refused(tie(1, "item", item_id="77")) == "object_not_found"
    assert bench.refused(tie(1, "colour", item_id="1")) == "link_not_defined"
    bench.do(tie(1, "item", item_id="1"), tie(2, "item", item_id="1"))  # many boxes, one item
    assert bench.refused(tie(1, "item", item_id="2")) == "already_linked"  # one box, one item
    bench.do(tie(1, "lid", lid_no="1"))
    assert bench.refused(tie(2, "lid", lid_no="1")) == "cardinality"
    # Seen inside one request as well, before anything is stored.
    assert (
        bench.refused(tie(1, "lid", "unlink"), tie(1, "lid", lid_no="2"), tie(2, "lid", lid_no="2"))
        == "cardinality"
    )
    bench.do(tie(1, "lid", "unlink"), tie(2, "lid", lid_no="1"))
    assert bench.refused(tie(1, "lid", "unlink")) == "not_linked"


def test_all_or_nothing(bench: Bench) -> None:
    assert bench.refused(box(1, label="A"), item(1, min_stock=-1)) == "value_invalid"
    assert bench.store.runs(SPACE) == [] and bench.props("own:box", box_no="1") is None
    run = bench.propose(box(1, label="A"), item(1, note="x"))
    bench.fail = True
    with pytest.raises(RuntimeError):
        bench.apply(run)
    assert bench.props("own:box", box_no="1") is None and bench.props("items", item_id="1") is None
    assert bench.store.run(SPACE, run.id).status == "waiting"
    bench.fail = False
    assert bench.apply(run).status == "applied"
    with pytest.raises(oa.ActionRefused) as why:
        bench.apply(run)
    assert why.value.code == "already_decided"


def test_a_change_in_between_is_seen(bench: Bench) -> None:
    first, second = bench.propose(item(note="a")), bench.propose(item(note="b"))
    bench.apply(first)
    with pytest.raises(oa.ActionRefused) as why:
        bench.apply(second)
    assert why.value.code == "changed_since"
    bench.do(item(note="b"))
    bench.do(item(note="a"))  # the same value as after ``first``, and still two changes later
    with pytest.raises(oa.ActionRefused) as why:
        oa.undo(first.id, bench.store, space=SPACE, actor=ACTOR)
    assert why.value.code == "changed_since"


def test_undoing_a_create_removes_it_and_the_key_is_free(bench: Bench) -> None:
    run = bench.do(box(1, label="A"))
    bench.apply(oa.undo(run.id, bench.store, space=SPACE, actor=ACTOR))
    assert bench.props("own:box", box_no="1") is None and bench.store.all(SPACE, "own:box") == []
    bench.do(box(1, label="again"))
    assert bench.props("own:box", box_no="1") == {"label": "again"}


def test_another_space_sees_nothing(bench: Bench) -> None:
    run = bench.do(item(note="x"))
    other = SPACE.replace("0001", "0002")
    assert bench.store.run(other, run.id) is None and bench.store.runs(other) == []
    assert bench.store.get(other, "items", oa.key_text({"item_id": "1"})) is None


OPS = [
    ("=", 5, 6),
    ("<>", 6, 5),
    ("<", 4, 5),
    ("<=", 5, 6),
    (">", 6, 5),
    (">=", 5, 4),
    ("in", 5, 6),
    ("not in", 6, 5),
    ("is empty", None, 5),
    ("is not empty", 5, None),
]


@pytest.mark.parametrize(("op", "stops", "passes"), OPS, ids=[o[0] for o in OPS])
def test_each_operator(op: str, stops: Any, passes: Any) -> None:
    right: dict[str, Any] = {} if "empty" in op else {"right": {"value": [5] if "in" in op else 5}}
    rule = {
        "name": "r",
        "text": "No.",
        "block_when": [{"left": {"property": "min_stock"}, "op": op, **right}],
    }
    bench = Bench()
    bench.cat = catalog(rules=[rule])
    assert bench.refused(item(min_stock=stops, note="x")) == "rule:r"
    assert bench.props("items", item_id="1") is None
    assert [r.status for r in bench.store.runs(SPACE)] == ["refused"]  # kept, so it can be read
    bench.do(item(min_stock=passes, note="x"))


def test_rules_stop_the_whole_request(bench: Bench) -> None:
    ok, stopped = item(1, min_stock=10), item(2, min_stock=60)  # the shelf holds 50
    assert bench.refused(ok, stopped) == "rule:not_above_shelf"
    assert bench.props("items", item_id="1") is None
    assert bench.store.audit == [] and bench.ledger == []
    bench.do(ok)
    assert len(bench.store.audit) == len(bench.ledger) == 1


def test_a_rule_is_checked_again_when_approved(bench: Bench, monkeypatch: Any) -> None:
    run = bench.propose(item(1, min_stock=40))
    monkeypatch.setattr(Shelf, "rows", {"1": {"item_id": 1, "name": "Rice", "shelf": 30}})
    with pytest.raises(oa.ActionRefused) as why:
        bench.apply(run)
    assert why.value.code == "rule:not_above_shelf"
    assert bench.store.run(SPACE, run.id).status == "refused"


def test_a_bad_rule_is_refused_when_it_is_written() -> None:
    def why(**rule: Any) -> str:
        body = {"name": "r", "block_when": [{"left": {"property": "shelf"}, "op": "is empty"}]}
        with pytest.raises(oa.ActionRefused) as got:
            catalog(rules=[{**body, **rule}])
        return got.value.code

    gone = [{"left": {"property": "gone"}, "op": "=", "right": {"value": 1}}]
    assert why(block_when=gone) == "rule_property_unknown"
    code = [{"left": {"property": "shelf"}, "op": "eval", "right": {"value": "1"}}]
    assert why(block_when=code) == "rule_operator_unknown"
    assert why(block_when=[]) == why(sql="1=1") == why(on=["delete"]) == "rule_invalid"


CASCADE = {
    "type": "Item",
    "key": {"item_id": "1"},
    "property": "state",
    "value": "closed",
    "link": "Box.item",
}


def test_a_function_changes_a_thing_and_its_parts(bench: Bench) -> None:
    bench.do(box(1, label="A"), box(2, label="B"), box(3, label="C"))
    bench.do(tie(1, "item", item_id="1"), tie(2, "item", item_id="1"))
    run = bench.do(function={"name": "set_with_parts", "parameters": CASCADE})
    assert run.request["function"]["version"] == "1" and len(run.changes) == 3
    assert bench.props("items", item_id="1") == {"state": "closed"}
    states = [r.props.get("state") for r in bench.store.all(SPACE, "own:box")]
    assert states == ["closed", "closed", None]
    assert bench.ledger[-1][1]["function"] == "set_with_parts"
    assert len(bench.ledger[-1][1]["objects"]) == 3
    bench.apply(oa.undo(run.id, bench.store, space=SPACE, actor=ACTOR))
    assert [r.props.get("state") for r in bench.store.all(SPACE, "own:box")] == [None] * 3


def test_a_function_is_whole_or_nothing(bench: Bench) -> None:
    bench.do(box(1, label="A"), box(2, label="B"))
    bench.do(tie(1, "item", item_id="1"), tie(2, "item", item_id="1"))
    bad = {**CASCADE, "value": "ajar"}
    assert bench.refused(function={"name": "set_with_parts", "parameters": bad}) == "value_invalid"
    assert bench.refused(function={"name": "drop_all", "parameters": {}}) == (
        "function_not_registered"
    )
    assert bench.refused(function={"name": "set_with_parts", "parameters": {}}) == (
        "parameters_invalid"
    )
    assert all("state" not in r.props for r in bench.store.all(SPACE, "own:box"))


# ---------------------------------------------------------------- over HTTP
@pytest.fixture()
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Rig, str, dict[str, str]]:
    monkeypatch.setenv("DMS_ONTO_ACTIONS", "1")
    oa.reset_things_store()
    rig, company = Rig(tmp_path, monkeypatch), trading()
    space = rig.land(company)
    return rig, space, rig.seed(company, space)


def test_a_person_changes_a_reorder_level(shop: Any) -> None:
    rig, space, ids = shop
    source = rig.sql("SELECT * FROM bronze.items ORDER BY item_id")
    it = ids["bronze.items"]
    own = [
        {"name": "our_level", "type": "number", "title": "our reorder level", "min": 0},
        {"name": "note", "type": "text"},
    ]
    rule = {
        "name": "twice",
        "text": "More than twice the level in your own system.",
        "block_when": [{"left": {"property": "our_level"}, "op": ">", "right": {"value": 200}}],
    }
    clash = [{"name": "category", "type": "text"}]
    bad = rig.post(f"/things/types/{it}", 409, space_id=space, own_properties=clash)
    assert bad["detail"]["code"] == "property_taken"
    rig.post(f"/things/types/{it}", space_id=space, own_properties=own, rules=[rule])

    step = {
        "action": "change",
        "type": "Item",
        "key": {"item_id": "3"},
        "set": {"our_level": 75, "note": "slow mover"},
    }
    run = rig.post("/things/runs", space_id=space, steps=[step])
    assert run["status"] == "waiting" and run["changes"][0]["title"] == "Item"
    page = rig.get("/things", space_id=space, type="Item", find="flour 5")
    assert [t["key"] for t in page["things"]] == [{"item_id": "5"}]

    short = rig.client.post(
        f"/v1/ontology/things/runs/{run['id']}/apply", json={"space_id": space, "approval_ref": "x"}
    )
    assert short.status_code == 400
    before = len(rig.ledger)
    done = rig.post(f"/things/runs/{run['id']}/apply", space_id=space, approval_ref="CHG-7")
    assert done["status"] == "applied" and len(rig.ledger) == before + 1
    assert rig.ledger[-1].event_type == "onto_action.apply"
    shown = {
        t["key"]["item_id"]: t["own"]
        for t in rig.get("/things", space_id=space, type="Item")["things"]
    }
    assert shown["3"] == {"our_level": 75, "note": "slow mover"} and shown["4"] == {}

    over = {**step, "set": {"our_level": 900}}
    stop = rig.post("/things/runs", 409, space_id=space, steps=[over])
    assert stop["detail"]["message"] == rule["text"]
    back = rig.post(f"/things/runs/{run['id']}/undo", space_id=space)
    rig.post(f"/things/runs/{back['id']}/apply", space_id=space, approval_ref="CHG-8")
    assert all(not t["own"] for t in rig.get("/things", space_id=space, type="Item")["things"])
    assert [r["status"] for r in rig.get("/things/runs", space_id=space)["runs"]] == [
        "applied",
        "refused",
        "applied",
    ]
    # The customer's own rows are what they were.
    assert rig.sql("SELECT * FROM bronze.items ORDER BY item_id") == source


def test_every_write_meets_the_gate_first(shop: Any) -> None:
    rig, space, ids = shop
    rig.denied = {
        "onto_action.propose",
        "onto_action.apply",
        "ontology.declare",
        "ontology.confirm",
        "ontology.refuse",
        "ontology.propose",
        "onto_action.undo",
        "onto_action.decline",
    }
    it, ledger = ids["bronze.items"], len(rig.ledger)
    run = "00000000-0000-4000-8000-000000000000"
    for path, body in (
        ("/things/runs", {"steps": []}),
        (f"/things/runs/{run}/apply", {"approval_ref": "CHG-1"}),
        (f"/things/runs/{run}/undo", {}),
        (f"/things/runs/{run}/decline", {}),
        (f"/things/types/{it}", {}),
        ("/things/types", {"title": "Task", "key": "no"}),
        (f"/review/items/{it}", {"decision": "refuse"}),
        ("/review/propose", {}),
        ("/review/need", {"kind": "measure", "words": "profit"}),
        ("/review/measure", {"title": "x", "counted_on": "Item", "expression": "COUNT(*)"}),
    ):
        rig.post(path, 403, space_id=space, **body)
    assert len(rig.ledger) == ledger and rig.get("/review", space_id=space)["confirmed"] == 18


def test_the_actor_is_never_in_the_request(shop: Any) -> None:
    rig, space, _ids = shop
    rig.post("/things/runs", 422, space_id=space, steps=[], actor="someone else")


def test_off_is_the_same_404(shop: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    rig, space, _ids = shop
    for value in ("0", "true", " 1", ""):
        monkeypatch.setenv("DMS_ONTO_ACTIONS", value)
        got = rig.get("/things", 404, space_id=space, type="Item")
        assert got["detail"] == "unknown ontology section: things"
        assert rig.get("/review", space_id=space)["actions"] is False


def test_a_thing_of_our_own(shop: Any) -> None:
    rig, space, _ids = shop
    made = rig.post("/things/types", space_id=space, title="Task", key="task_no")
    [kind] = made["item_ids"]
    rig.post(f"/review/items/{kind}", space_id=space, decision="confirm")
    rig.post(
        f"/things/types/{kind}",
        space_id=space,
        own_properties=[
            {"name": "what", "type": "text", "required": True},
            {"name": "about", "type": "link", "to": "Item"},
        ],
    )
    key = {"type": "Task", "key": {"task_no": "T1"}}
    run = rig.post(
        "/things/runs",
        space_id=space,
        steps=[{"action": "create", **key, "set": {"what": "count the rice"}}],
    )
    rig.post(f"/things/runs/{run['id']}/apply", space_id=space, approval_ref="CHG-1")
    run = rig.post(
        "/things/runs",
        space_id=space,
        steps=[{"action": "link", **key, "link": "about", "to": {"item_id": "3"}}],
    )
    rig.post(f"/things/runs/{run['id']}/apply", space_id=space, approval_ref="CHG-2")
    [task] = rig.get("/things", space_id=space, type="Task")["things"]
    assert task["own"] == {"what": "count the rice", "about": '{"item_id":"3"}'}
