"""FDE-ONBOARD-01 (dms#541): the gated onboarding routes.

A fresh CSV Space, the model faked at ``httpx.post`` (under the DMS transport), so
``wire.sent`` is what would leave the machine. No live stack, no network.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from cortex_client.gate import ComplianceDecision
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor import canonical_space_id
from dms_executor.envelope import assert_envelope_valid
from fastapi.testclient import TestClient
from test_fde_onboard_pack_541 import FLAGS, Wire, same_values
from test_onto_propose_e2e_01 import DRAFT, JOIN_SQL, QUESTION, _app, _ask

FLAG = "DMS_FDE_ONBOARD"
STEPS = ("ontology", "questions", "values")
CITIES = b"city_id,city\n1,Kuala Lumpur\n2,KL\n3,New York\n4,NY\n"
COUNT = {"question": "How many orders are there?", "sql": "SELECT COUNT(*) AS n FROM bronze.orders"}
ROUTE_MODULES = ("fde_onboard", "onto_review", "semantic_import")


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from dms_api.settings import get_settings

    for name in FLAGS:
        monkeypatch.delenv(name, raising=False)
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()
    get_settings.cache_clear()


def _set(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    from dms_api.settings import get_settings

    for name, value in env.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()


class Env:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.mp = monkeypatch
        self.path = tmp_path / "fde.duckdb"
        self.gates: list[dict[str, Any]] = []
        _set(monkeypatch, **{FLAG: "1"})
        self.app, self.space = _app(self.path, monkeypatch, [])
        monkeypatch.setenv("DMS_ONTO_PROPOSE_SAMPLES", "0")
        self.gate(ComplianceDecision(allowed=True, reason="test_allow", action="a"))
        self.client = TestClient(self.app)
        got = self.client.post(
            "/v1/studio/ingest-batch",
            data={"space_id": self.space},
            files=[("files", ("cities.csv", CITIES, "text/csv"))],
        )
        assert got.status_code == 200 and got.json()["ingested"] == 1, got.text
        spaces = self.client.get("/v1/spaces").json()["spaces"]
        self.other = next(str(s["id"]) for s in spaces if s["name"] == "Other")
        self.wire = Wire()
        self.wire.replies = {
            "OntologyDraft": DRAFT,
            "QuestionsDraft": {"questions": [COUNT]},
            "ValuesDraft": same_values,
        }
        monkeypatch.setattr(httpx, "post", self.wire)

    def gate(self, decision: ComplianceDecision | None) -> None:
        """Every gate call answers ``decision``. None: the real gate, Cortex unreached."""
        import cortex_client

        def fake(**kwargs: Any) -> ComplianceDecision:
            self.gates.append(kwargs)
            assert decision is not None
            return decision

        for module in ROUTE_MODULES:
            self.mp.setattr(
                f"dms_api.routes.{module}.compliance_gate",
                cortex_client.compliance_gate if decision is None else fake,
            )

    def url(self, tail: str, space: str | None = None) -> str:
        return f"/v1/spaces/{space or self.space}/onboard/{tail}"

    def manifest(self) -> dict[str, Any]:
        res = self.client.get(self.url("manifest"))
        assert res.status_code == 200, res.text
        return res.json()

    def run(self, step: str, sha: str | None = None) -> dict[str, Any]:
        sha = self.manifest()["sha256"] if sha is None else sha
        res = self.client.post(self.url(step), json={"confirmed_sha256": sha})
        assert res.status_code == 200, res.text
        return res.json()

    def decide(self, asset_id: str, decision: str, space: str | None = None) -> Any:
        url = self.url(f"questions/{asset_id}/decision", space)
        return self.client.post(url, json={"decision": decision})

    def stored(self) -> tuple[list[Any], list[Any], list[Any]]:
        """Ontology items, question rows and value notes this Space holds."""
        from dms_executor.semantic_import import store
        from dms_executor.space_knowledge import list_notes

        sid = canonical_space_id(self.space)
        items = [
            row
            for status in ("proposed", "approved", "revoked")
            for row in ontology_data_store().space_items(sid, status)
        ]
        with self.mp.context() as on:
            on.setenv("DMS_SPACE_KNOWLEDGE", "1")
            notes = list_notes(space_id=sid, path=self.path)
        return items, store.example_rows(self.path, sid), notes


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return Env(tmp_path, monkeypatch)


NOTHING: tuple[list[Any], list[Any], list[Any]] = ([], [], [])


def _paths(env_space: str) -> list[tuple[str, str, dict[str, Any] | None]]:
    base = f"/v1/spaces/{env_space}/onboard"
    return [
        ("GET", f"{base}/manifest", None),
        ("POST", f"{base}/ontology", {"confirmed_sha256": "a" * 64}),
        ("POST", f"{base}/questions/imp_x/decision", {"decision": "approve"}),
    ]


# ---------------------------------------------------------------- the server flag
@pytest.mark.parametrize("value", ["0", "true", "yes"])
def test_flag_off_mounts_nothing(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.app import create_app
    from dms_api.settings import get_settings

    get_settings.cache_clear()
    unset = TestClient(create_app()).get("/openapi.json").json()
    assert not [p for p in unset["paths"] if "/onboard" in p]
    _set(monkeypatch, **{FLAG: value})
    client = TestClient(create_app())
    assert client.get("/openapi.json").json() == unset
    for method, url, body in _paths("s1"):
        res = client.request(method, url, json=body)
        assert (res.status_code, res.json()) == (404, {"detail": "Not Found"}), url


def test_flag_on_mounts_the_three_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.app import create_app

    _set(monkeypatch, **{FLAG: "1"})
    paths = create_app().openapi()["paths"]
    assert sorted(p for p in paths if "/onboard" in p) == [
        "/v1/spaces/{space_id}/onboard/manifest",
        "/v1/spaces/{space_id}/onboard/questions/{asset_id}/decision",
        "/v1/spaces/{space_id}/onboard/{step}",
    ]


# ---------------------------------------------------------------- steward and gate
def test_every_route_needs_the_steward_grant(env: Env) -> None:
    _set(env.mp, DMS_ACTOR_ROLE="viewer")
    for method, url, body in _paths(env.space):
        res = env.client.request(method, url, json=body)
        assert (res.status_code, res.json()) == (403, {"detail": "steward_grant_required"}), url
    assert env.gates == []
    assert env.wire.sent == []
    assert env.stored() == NOTHING


@pytest.mark.parametrize("reason", ["denied", "gate_task_unknown", "gate_unavailable"])
def test_a_refused_or_unreached_gate_stops_every_post(reason: str, env: Env) -> None:
    sha = env.manifest()["sha256"]
    (asset_id,) = [i["id"] for i in env.run("questions", sha)["items"]]
    before, sent = env.stored(), len(env.wire.sent)
    if reason == "gate_unavailable":
        env.gate(None)  # the real client gate, with no Cortex behind it
    else:
        env.gate(ComplianceDecision(allowed=False, reason=reason, action="a"))
    calls = [env.client.post(env.url(s), json={"confirmed_sha256": sha}) for s in STEPS]
    calls += [env.decide(asset_id, d) for d in ("approve", "revoke")]
    for res in calls:
        assert (res.status_code, res.json()) == (403, {"detail": reason}), res.text
    assert len(env.wire.sent) == sent
    assert env.stored() == before
    assert [row["status"] for row in before[1]] == ["candidate"]


def test_the_manifest_read_sends_and_stores_nothing(env: Env) -> None:
    pack = env.manifest()
    assert pack["manifest"]["space_id"] == canonical_space_id(env.space)
    assert [s["step"] for s in pack["manifest"]["sends"]][0] == "ontology"
    assert env.wire.sent == []
    assert env.stored() == NOTHING
    # a read: a refusal stops it, an unreached gate does not (gatekeeping.enforce)
    env.gate(ComplianceDecision(allowed=False, reason="denied", action="a"))
    res = env.client.get(env.url("manifest"))
    assert (res.status_code, res.json()) == (403, {"detail": "denied"})
    env.gate(None)
    assert env.manifest() == pack
    assert env.wire.sent == []


def test_the_gate_is_told_what_is_being_confirmed(env: Env) -> None:
    sha = env.manifest()["sha256"]
    (asset_id,) = [i["id"] for i in env.run("questions", sha)["items"]]
    assert env.decide(asset_id, "approve").status_code == 200
    assert env.decide(asset_id, "revoke").status_code == 200
    actor = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    assert {g["actor"] for g in env.gates} == {actor}
    assert [(g["action"], g["metadata"]) for g in env.gates] == [
        ("ontology.propose", {"task_id": "ontology.propose", "space_id": env.space}),
        (
            "ontology.propose",
            {
                "task_id": "ontology.propose",
                "space_id": env.space,
                "step": "questions",
                "pack_sha256": sha,
            },
        ),
        (
            "ontology.approve",
            {"task_id": "ontology.approve", "space_id": env.space, "item_id": asset_id},
        ),
        (
            "ontology.revoke",
            {"task_id": "ontology.revoke", "space_id": env.space, "item_id": asset_id},
        ),
    ]


# ---------------------------------------------------------------- the confirmed send
def test_nothing_is_sent_without_the_confirmed_digest(env: Env) -> None:
    from dms_executor.demo_warehouse import connect_file

    sha = env.manifest()["sha256"]
    for step in STEPS:
        for body in ({}, {"confirmed_sha256": ""}, {"confirmed_sha256": sha.upper()}):
            res = env.client.post(env.url(step), json=body)
            assert (res.status_code, res.json()) == (409, {"detail": "pack_not_confirmed"})
    con = connect_file(env.path, write=True)
    try:
        con.execute("INSERT INTO bronze.orders SELECT * FROM bronze.orders LIMIT 1")
    finally:
        con.close()
    for step in STEPS:
        res = env.client.post(env.url(step), json={"confirmed_sha256": sha})
        assert (res.status_code, res.json()) == (409, {"detail": "pack_changed"})
    assert env.wire.sent == []
    assert env.stored() == NOTHING


def test_the_confirmed_steps_send_and_store_pending_items(env: Env) -> None:
    _set(env.mp, DMS_SPACE_KNOWLEDGE="1")
    pack = env.manifest()
    out = {step: env.run(step, pack["sha256"]) for step in STEPS}
    assert [out[s]["status"] for s in STEPS] == ["proposed"] * 3, out
    assert out["questions"]["items"][0]["rows"] == [{"n": 4}]
    assert out["values"]["items"][0]["table"] == "bronze.cities"
    assert env.wire.hashes() == [
        next(s["sha256"] for s in pack["manifest"]["sends"] if s["step"] == step) for step in STEPS
    ]
    items, rows, notes = env.stored()
    assert {r["status"] for r in items} == {"proposed"}
    assert [r["status"] for r in rows] == ["candidate"]
    assert {n["status"] for n in notes} == {"proposed"}


@pytest.mark.parametrize(
    ("step", "body", "status"),
    [
        ("ontology", {"confirmed_sha256": "", "actor": "someone"}, 422),
        ("ontology", {"confirmed_sha256": "", "tenant_id": "t"}, 422),
        ("ontology", {"confirmed_sha256": "a" * 129}, 422),
        ("manifest", {"confirmed_sha256": ""}, 404),
        ("everything", {"confirmed_sha256": ""}, 404),
    ],
)
def test_a_bad_request_is_named(step: str, body: dict[str, Any], status: int, env: Env) -> None:
    res = env.client.post(env.url(step), json=body)
    assert res.status_code == status, res.text
    if status == 404:
        assert res.json() == {"detail": "unknown_step"}
    assert env.gates == [] and env.wire.sent == []


def test_a_space_with_no_tables_is_a_named_409(env: Env) -> None:
    res = env.client.get(env.url("manifest", "7b1f4a50-0000-4000-8000-000000000009"))
    assert (res.status_code, res.json()) == (409, {"detail": "no_granted_tables"})


def test_a_busy_lake_is_503_on_every_route(env: Env) -> None:
    from dms_executor import demo_warehouse
    from dms_executor.lake_registry import ServingWaitCancelled

    def busy(_path: Path) -> Any:
        raise ServingWaitCancelled()

    env.mp.setattr(demo_warehouse, "connect_serving", busy)
    for method, url, body in _paths(env.space):
        res = env.client.request(method, url, json=body)
        assert (res.status_code, res.json()) == (503, {"detail": "serving_unavailable"}), url
    assert env.wire.sent == []


def test_the_direct_draft_routes_send_nothing_while_the_flag_is_on(env: Env) -> None:
    # the review routes refuse the default actor
    _set(env.mp, DMS_ONTO_ASK="1", DMS_ACTOR_USER_ID="cccccccc-cccc-cccc-cccc-cccccccccccc")
    res = env.client.post("/v1/ontology/data/propose", params={"space_id": env.space})
    assert res.status_code == 200, res.text
    assert (res.json()["status"], res.json()["reason"]) == ("refused", "pack_not_confirmed")
    assert env.stored() == NOTHING
    res = env.client.post("/v1/ontology/review/propose", json={"space_id": env.space})
    assert res.status_code == 200, res.text
    assert res.json().get("measures_by", "") == ""  # DMS measured keys itself, no model
    assert env.wire.sent == []


def test_a_landed_source_and_the_compile_send_nothing_while_the_flag_is_on(
    env: Env, tmp_path: Path
) -> None:
    """Both draft with real cell values, through their own transport."""
    import sqlite3

    _set(
        env.mp,
        DMS_ONTO_LINK_PROPOSE="1",
        DMS_AO_COMPILE="1",
        DMS_SQLITE_SOURCE_ROOT=str(tmp_path),
    )
    con = sqlite3.connect(tmp_path / "shop.db")
    con.executescript(
        "create table suppliers(supplier_id integer primary key, note text);"
        "insert into suppliers values(7700131,'x'),(7700252,'y'),(7700373,'z');"
        "create table invoices(invoice_no integer primary key, supplier_ref integer);"
        "insert into invoices values(1,7700131),(2,7700252),(3,7700373);"
    )
    con.close()
    source = {"kind": "sqlite", "host": "localhost", "database": "shop.db", "user": ""}
    res = env.client.post("/v1/studio/sources/sql", json={**source, "space_id": env.space})
    assert res.status_code == 200, res.text
    assert env.wire.sent == []
    res = env.client.post(f"/v1/spaces/{env.space}/ontology/derive")
    assert res.status_code == 200, res.text
    assert env.wire.sent == []
    res = env.client.post("/v1/ontology/data/compile", params={"space_id": env.space})
    assert res.status_code == 200, res.text
    assert (res.json()["status"], res.json()["reason"]) == ("refused", "pack_not_confirmed")
    assert env.wire.sent == []


# ---------------------------------------------------------------- the decision
def test_a_question_is_decided_one_at_a_time_in_its_own_space(env: Env) -> None:
    (asset_id,) = [i["id"] for i in env.run("questions")["items"]]
    res = env.decide(asset_id, "approve", env.other)
    assert (res.status_code, res.json()) == (404, {"detail": "question_not_found"})
    res = env.decide("imp_nothing", "approve")
    assert (res.status_code, res.json()) == (404, {"detail": "question_not_found"})
    assert env.decide(asset_id, "confirm").status_code == 422
    body = {"decision": "approve", "actor": "someone"}
    assert env.client.post(env.url(f"questions/{asset_id}/decision"), json=body).status_code == 422
    assert [r["status"] for r in env.stored()[1]] == ["candidate"]

    res = env.decide(asset_id, "approve")
    assert res.status_code == 200, res.text
    assert res.json() == {"asset_id": asset_id, "status": "approved", "used_in_answers": False}
    res = env.decide(asset_id, "revoke")
    assert res.json() == {"asset_id": asset_id, "status": "revoked", "used_in_answers": False}
    res = env.decide(asset_id, "approve")
    assert (res.status_code, res.json()) == (409, {"detail": "question_not_pending"})


def test_the_blanket_import_approval_leaves_the_question_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set(monkeypatch, DMS_SEMANTIC_IMPORT="1")  # before the app: the router mounts at build
    env = Env(tmp_path, monkeypatch)
    env.run("questions")
    res = env.client.post(f"/v1/spaces/{env.space}/semantic-import/approve")
    assert res.status_code == 200, res.text
    assert res.json() == {"approved": 0, "served": False}
    assert [r["status"] for r in env.stored()[1]] == ["candidate"]


def test_pending_items_do_not_reach_an_ask(env: Env) -> None:
    _set(env.mp, DMS_SEMANTIC_IMPORT="1", DMS_SPACE_KNOWLEDGE="1", DMS_VQ_RAG="1")
    pack = env.manifest()
    version = env.run("ontology", pack["sha256"])["version_id"]
    assert env.client.post(f"/v1/ontology/data/versions/{version}/approve").status_code == 200
    env.wire.replies["QuestionsDraft"] = {"questions": [{"question": QUESTION, "sql": JOIN_SQL}]}

    def ask() -> tuple[dict[str, Any], list[Any]]:
        sent = len(env.wire.sent)
        got, posts = _ask(env.app, env.path, env.space, env.mp)
        assert_envelope_valid(got)
        seen = {k: got.get(k) for k in ("text", "rows", "badge", "abstained", "values")}
        return seen, [posts, env.wire.sent[sent:]]

    before, prompts = ask()
    assert before["abstained"] is not True, before
    assert {r["region"]: int(r["revenue"]) for r in before["rows"]} == {"North": 150, "South": 100}
    assert "150" in before["text"] and "100" in before["text"]

    pack = env.manifest()
    (asset_id,) = [i["id"] for i in env.run("questions", pack["sha256"])["items"]]
    (note, *_) = env.run("values", pack["sha256"])["items"]
    after, after_prompts = ask()
    assert after == before
    assert after_prompts == prompts

    # the control: once approved, each one does reach the prompt
    assert env.decide(asset_id, "approve").json()["used_in_answers"] is True
    _, with_question = ask()
    assert with_question != prompts
    assert "Kuala Lumpur" not in str(with_question)
    from dms_executor.space_knowledge import approve_note

    approve_note(note_id=note["note_id"], actor="steward-1", path=env.path)
    _, with_note = ask()
    assert "Kuala Lumpur" in str(with_note)


def test_compose_passes_every_flag_the_runbook_needs_and_leaves_them_off() -> None:
    compose = Path(__file__).resolve().parents[1] / "deploy" / "compose" / "docker-compose.yml"
    env = yaml.safe_load(compose.read_text(encoding="utf-8"))["services"]["api"]["environment"]
    for name in (
        FLAG,
        "DMS_SEMANTIC_IMPORT",
        "DMS_SPACE_KNOWLEDGE",
        "DMS_ONTO_PROPOSE_AI",
        "DMS_ONTO_FROM_DATA",
        "DMS_ONTO_SPACE_SCOPE",
        "DMS_VQ_RAG",
        "DMS_PLAIN_VQ",
    ):
        assert env.get(name) == "${" + name + ":-0}", name
