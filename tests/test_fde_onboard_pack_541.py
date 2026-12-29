"""FDE-ONBOARD-01 (dms#541): nothing is sent until a person confirms the exact bytes.

OpenVault is faked at ``httpx.post``, under the DMS transport, so what is asserted
is the content that would leave the machine. No live stack, no network.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store

SPACE = "7b1f4a50-0000-4000-8000-000000000001"
OTHER = "7b1f4a50-0000-4000-8000-000000000002"
TABLES = ["bronze.customers", "bronze.orders"]
CANARIES = json.loads(
    (Path(__file__).parent / "fixtures" / "fde_onboard_canaries.json").read_text("utf-8")
)
#: Every setting that changes what these tests see. Cleared before each one.
FLAGS = (
    "DMS_FDE_ONBOARD",
    "DMS_ONTO_PROPOSE_SAMPLES",
    "DMS_ONTO_PROPOSE_HINTS",
    "DMS_ONTO_MODEL_ALIASES",
    "DMS_SEMANTIC_IMPORT",
    "DMS_AUTO_ONTO",
    "DMS_SEMANTIC_DRAFT",
    "DMS_LLM_DIRECT",
    "DMS_EGRESS_GATE",
    "DMS_AO_RESPONSE_FORMAT",
    "DMS_AO_COMPILE_RESILIENT",
    "DMS_QUALIFIER_AI",
    "DMS_TENANT_ID",
    "DMS_ONTO_PG",
    "DMS_ACTOR_ROLE",
    "DMS_ACTOR_USER_ID",
    "DMS_SPACE_KNOWLEDGE",
    "DMS_VQ_RAG",
    "DMS_PLAIN_VQ",
    "DMS_FEEDBACK_LOOP",
    "DMS_ONTO_LINK_PROPOSE",
    "DMS_AO_COMPILE",
    "DMS_ONTO_ASK",
    "DATABASE_URL",
)
#: Both prompt texts per version. A changed text needs a new version line.
PINS = {
    "fde-onboard-01/v1": {
        "questions.md": "0a0003fe6a11b9f98f47db014c264018879bc392385ab5fb1832d4a38b1bc7c6",
        "values.md": "5d66cdecb746e1e5e24939678f4280cc2cf3dfbf42e38840c834323520c38a59",
    },
    "fde-onboard-01/v2": {
        "questions.md": "05dd88185dd6b2d0a0218bda914da5b9c7a7f7f7e2c309499ffcdc3ef055cc83",
        "values.md": "5d66cdecb746e1e5e24939678f4280cc2cf3dfbf42e38840c834323520c38a59",
    },
}
DRAFT = {
    "objects": [{"table": "bronze.orders", "key": ["order_id"], "label": "Order"}],
    "measures": [{"name": "revenue", "table": "bronze.orders", "expression": "SUM(amount)"}],
}
Q_COUNT = ("How many orders are there?", "SELECT COUNT(*) AS n FROM bronze.orders")
Q_SUM = ("What is the total amount?", "SELECT SUM(amount) AS total FROM bronze.orders")
Q_ITEM = (
    "How many orders does each item have?",
    "SELECT item, COUNT(*) AS n FROM bronze.orders GROUP BY item ORDER BY item",
)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in FLAGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_ONTO_PROPOSE_AI", "1")
    monkeypatch.setenv("DMS_SPACE_KNOWLEDGE", "1")
    monkeypatch.setenv("OPENVAULT_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("OPENVAULT_API_KEY", "ov_test_fde_onboard_541")
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


class Wire:
    """Fake OpenVault. ``sent`` is the request content, byte for byte."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.replies: dict[str, Any] = {}

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        request = httpx.Request("POST", url, json=kwargs["json"])
        self.sent.append(request.content)
        body = json.loads(request.content)
        reply = self.replies.get(body["schema"], {})
        if callable(reply):
            reply = reply(body)
        content = reply if isinstance(reply, str) else json.dumps(reply)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}, request=request
        )

    def hashes(self) -> list[str]:
        return [hashlib.sha256(raw).hexdigest() for raw in self.sent]


def same_values(body: dict[str, Any]) -> dict[str, Any]:
    """The model says yes to every value group it was shown."""
    groups = json.loads(body["messages"][1]["content"])["value_groups"]
    return {
        "decisions": [{"group_id": g["group_id"], "same": True, "target": "V01"} for g in groups]
    }


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    fake = Wire()

    def other(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a request this test did not expect")

    monkeypatch.setattr(httpx, "post", fake)
    monkeypatch.setattr(httpx.Client, "post", other)
    return fake


def _sql(path: Path, *statements: str) -> None:
    con = duckdb.connect(str(path))
    for statement in statements:
        con.execute(statement)
    con.close()


@pytest.fixture
def lake(tmp_path: Path) -> Path:
    path = tmp_path / "w.duckdb"
    _sql(
        path,
        "CREATE SCHEMA bronze",
        "CREATE TABLE bronze.orders AS SELECT * FROM (VALUES "
        "(1, 1, 100, 'SKU-BETA'), (2, 1, 50, 'SKU-GAMMA'), (3, 2, 70, 'BETA'), "
        "(4, 2, 30, 'SKU-BETA')) v(order_id, customer_id, amount, item)",
        "CREATE TABLE bronze.customers AS SELECT * FROM (VALUES "
        "(1, 'Ada Lovelace', 'ada@example.com', 'Kuala Lumpur'), "
        "(2, 'Bob Stone', 'bob@example.com', 'KL'), "
        "(3, 'Cy Ng', 'cy@example.com', 'New York'), "
        "(4, 'Dee Ho', 'dee@example.com', 'NY')) v(customer_id, customer_name, email, city)",
    )
    return path


def _fo() -> Any:
    from dms_executor import fde_onboard

    return fde_onboard


def _pack(lake: Path, space: str = SPACE, tables: list[str] = TABLES) -> dict[str, Any]:
    return _fo().manifest(lake, tables, space)


def _run(
    step: str,
    lake: Path,
    digest: str,
    space: str = SPACE,
    tables: list[str] = TABLES,
) -> dict[str, Any]:
    return _fo().run_confirmed(
        step, lake, tables, space, confirmed_sha256=digest, actor="steward-1", tenant_id=""
    )


def _refused(call: Callable[[], Any]) -> str:
    with pytest.raises(_fo().PackRefused) as caught:
        call()
    return str(caught.value.code)


def _sends(pack: dict[str, Any], step: str) -> list[dict[str, Any]]:
    return [s for s in pack["manifest"]["sends"] if s["step"] == step]


def _questions(*pairs: tuple[str, str]) -> dict[str, Any]:
    return {"questions": [{"question": q, "sql": s} for q, s in pairs]}


def _ask_questions(lake: Path, wire: Wire, *pairs: tuple[str, str]) -> dict[str, Any]:
    wire.replies["QuestionsDraft"] = _questions(*pairs)
    return _run("questions", lake, _pack(lake)["sha256"])


def _decide(lake: Path, asset_id: str, decision: str, space: str = SPACE) -> dict[str, Any]:
    return _fo().decide_question(
        asset_id, lake, TABLES, space, decision=decision, actor="steward-1"
    )


def _served(lake: Path, question: str) -> list[str]:
    from dms_executor.semantic_import import store

    rows = store.approved_for_prompt(
        question, space_id=SPACE, warehouse=lake, grantable=set(TABLES), dialect="duckdb"
    )
    return [r["sql"] for r in rows]


# ---------------------------------------------------------------- the server flag
@pytest.mark.parametrize("value", [None, "0", "true", "yes", " 2"])
def test_only_the_digit_one_turns_the_flag_on(
    value: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    if value is not None:
        monkeypatch.setenv("DMS_FDE_ONBOARD", value)
    assert _fo().enabled() is False
    monkeypatch.setenv("DMS_FDE_ONBOARD", "1")
    assert _fo().enabled() is True


def test_flag_off_sends_the_same_bytes_and_auto_draft_keeps_its_flags(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import auto_onto
    from dms_executor import onto_propose as op

    wire.replies["OntologyDraft"] = DRAFT
    for value in (None, "0", "true"):
        if value is not None:
            monkeypatch.setenv("DMS_FDE_ONBOARD", value)
        out = op.draft_space_ontology(lake, TABLES, space_id=SPACE, actor="a")
        assert out["status"] == "proposed", out
    assert len(wire.sent) == 3 and len(set(wire.sent)) == 1
    body = json.loads(wire.sent[0])
    assert list(body) == ["role", "messages", "schema", "max_tokens"]
    assert body["messages"][0]["content"] == op.SYSTEM_PROMPT
    assert auto_onto.enabled() is False
    monkeypatch.setenv("DMS_AUTO_ONTO", "1")
    assert auto_onto.enabled() is True


def test_flag_on_without_a_confirmed_client_sends_nothing(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import onto_propose as op

    monkeypatch.setenv("DMS_FDE_ONBOARD", "1")
    for draft in (op.draft_space_ontology, op.propose_space_ontology):
        out = draft(lake, TABLES, space_id=SPACE, actor="a")
        assert (out["status"], out["reason"]) == ("refused", "pack_not_confirmed")
    assert wire.sent == []


@pytest.mark.parametrize("flag", ["DMS_AUTO_ONTO", "DMS_SEMANTIC_DRAFT"])
def test_flag_on_holds_the_landing_draft(
    flag: str, lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import auto_onto

    monkeypatch.setenv(flag, "1")
    monkeypatch.setenv("DMS_FDE_ONBOARD", "1")
    auto_onto.set_runner(lambda work: work())
    auto_onto.set_durable_check(lambda: True)
    try:
        got = auto_onto.after_landing(
            space_id=SPACE, warehouse=lake, tables=lambda: TABLES, trigger="upload"
        )
    finally:
        auto_onto.set_runner(None)
        auto_onto.set_durable_check(None)
        auto_onto.clear_jobs()
    assert got is None
    assert wire.sent == []


# ---------------------------------------------------------------- the confirmed bytes
def test_what_leaves_is_byte_for_byte_in_the_manifest(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_FDE_ONBOARD", "1")
    monkeypatch.setenv("DMS_AO_RESPONSE_FORMAT", "1")
    monkeypatch.setenv("DMS_QUALIFIER_AI", "1")
    _sql(
        lake,
        'CREATE TABLE bronze."品項" AS SELECT * FROM '
        """(VALUES ('Kuala Lumpur'), ('KL')) v("城市")""",
    )
    tables = [*TABLES, "bronze.品項"]
    wire.replies = {
        "OntologyDraft": DRAFT,
        "QuestionsDraft": _questions(Q_COUNT),
        "ValuesDraft": {"decisions": []},
    }
    pack = _pack(lake, tables=tables)
    assert wire.sent == []  # reading the manifest sends nothing
    assert pack["sha256"] == hashlib.sha256(_fo().canonical(pack["manifest"])).hexdigest()
    assert pack["manifest"]["format"] == "fde_send/2"
    assert pack["manifest"]["space_id"] == SPACE
    assert pack["manifest"]["skipped"] == {}
    assert "--measure" in pack["manifest"]["not_covered"][0]
    results = {step: _run(step, lake, pack["sha256"], tables=tables) for step in _fo().STEPS}
    assert results["ontology"]["status"] == "proposed", results["ontology"]
    assert results["questions"]["items"][0]["rows"] == [{"n": 4}]
    assert len(wire.sent) == 3
    for step, raw in zip(_fo().STEPS, wire.sent, strict=True):
        first = _sends(pack, step)[0]
        assert hashlib.sha256(raw).hexdigest() == first["sha256"], step
        assert len(raw) == first["bytes"], step
        assert raw == _fo().canonical(first["body"]), step
    # the values body is not ASCII-escaped: the digest covers raw UTF-8 on the wire
    assert "品項".encode() in wire.sent[2] and "城市".encode() in wire.sent[2]
    assert b'"response_format"' in wire.sent[1]
    # the whole-Space body first, then the split parts
    context = json.loads(_sends(pack, "ontology")[0]["body"]["messages"][1]["content"])
    assert [t["table"] for t in context["tables"]] == tables


def test_the_digest_is_over_the_bytes_httpx_sends(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    """httpx 0.27, which the project allows, writes the JSON with spaces and as ASCII."""
    import httpx._content as content

    def spaced(value: Any) -> tuple[dict[str, str], Any]:
        raw = json.dumps(value).encode("utf-8")
        head = {"Content-Length": str(len(raw)), "Content-Type": "application/json"}
        return head, content.ByteStream(raw)

    monkeypatch.setattr(content, "encode_json", spaced)
    wire.replies["QuestionsDraft"] = _questions(Q_COUNT)
    pack = _pack(lake)
    assert _run("questions", lake, pack["sha256"])["status"] == "proposed"
    (send,) = _sends(pack, "questions")
    assert (wire.hashes(), len(wire.sent[0])) == ([send["sha256"]], send["bytes"])


def test_the_manifest_names_what_it_does_not_cover(lake: Path) -> None:
    said = " ".join(_pack(lake)["manifest"]["not_covered"])
    for part in ("OPENVAULT_URL", "headers", "need", "estate", "--advice", "--measure"):
        assert part in said, part


def test_the_questions_body_leaves_out_bookkeeping_columns(lake: Path) -> None:
    _sql(lake, "CREATE TABLE bronze.landed AS SELECT 1 AS id, 'f' AS _src, 'b' AS _ingest_id")
    pack = _pack(lake, tables=[*TABLES, "bronze.landed"])
    (send,) = _sends(pack, "questions")
    context = json.loads(send["body"]["messages"][1]["content"])
    landed = next(t for t in context["tables"] if t["table"] == "bronze.landed")
    assert [c["name"] for c in landed["columns"]] == ["id"]


@pytest.mark.parametrize("resilient", ["0", "1"])
def test_every_part_of_a_cut_off_draft_was_in_the_manifest(
    resilient: str, lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AO_COMPILE_RESILIENT", resilient)
    _sql(
        lake,
        "CREATE TABLE bronze.d3 AS SELECT 1 AS id",
        "CREATE TABLE bronze.d4 AS SELECT 2 AS id",
    )
    tables = [*TABLES, "bronze.d3", "bronze.d4"]
    wire.replies["OntologyDraft"] = '{"objects":['
    pack = _pack(lake, tables=tables)
    assert len(_sends(pack, "ontology")) == 7
    out = _run("ontology", lake, pack["sha256"], tables=tables)
    assert (out["status"], out["reason"]) == ("refused", "output_invalid")
    assert len(wire.sent) == 7
    assert wire.hashes() == [s["sha256"] for s in _sends(pack, "ontology")]


def test_a_repair_resend_is_not_confirmed(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AO_COMPILE_RESILIENT", "1")
    wire.replies["OntologyDraft"] = {"objects": [{"nope": 1}]}
    out = _run("ontology", lake, _pack(lake)["sha256"])
    assert (out["status"], out["reason"]) == ("refused", "send_not_confirmed")
    assert len(wire.sent) == 1
    assert ontology_data_store().space_items(SPACE, "proposed") == []


def test_a_change_after_confirming_sends_nothing(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = _pack(lake)["sha256"]
    assert _pack(lake)["sha256"] == digest
    _sql(lake, "INSERT INTO bronze.orders VALUES (5, 2, 10, 'BETA')")
    for step in _fo().STEPS:
        assert _refused(lambda s=step: _run(s, lake, digest)) == "pack_changed"
    digest = _pack(lake)["sha256"]
    other = _pack(lake, OTHER)["sha256"]
    assert other != digest
    assert _refused(lambda: _run("ontology", lake, other)) == "pack_changed"
    monkeypatch.setenv("DMS_ONTO_PROPOSE_HINTS", "1")
    assert _refused(lambda: _run("ontology", lake, digest)) == "pack_changed"
    assert wire.sent == []


@pytest.mark.parametrize("bad", ["empty", "short", "upper", "spaced"])
def test_a_missing_or_malformed_digest_is_not_confirmed(bad: str, lake: Path, wire: Wire) -> None:
    good = _pack(lake)["sha256"]
    digest = {"empty": "", "short": good[:63], "upper": good.upper(), "spaced": good + " "}[bad]
    assert _refused(lambda: _run("ontology", lake, digest)) == "pack_not_confirmed"
    assert wire.sent == []


@pytest.mark.parametrize(
    "code", ["samples_on", "llm_direct_on", "type_holds_values", "onto_propose_off"]
)
def test_a_send_that_cannot_be_shown_is_refused(
    code: str, lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    tables = list(TABLES)
    if code == "samples_on":
        monkeypatch.setenv("DMS_ONTO_PROPOSE_SAMPLES", "1")
    elif code == "llm_direct_on":
        monkeypatch.setenv("DMS_LLM_DIRECT", "1")
    elif code == "type_holds_values":
        _sql(
            lake,
            f"CREATE TYPE mood AS ENUM ('{CANARIES[0]}', 'ok')",
            "CREATE TABLE bronze.moods (m mood)",
        )
        tables.append("bronze.moods")
    else:
        monkeypatch.delenv("DMS_ONTO_PROPOSE_AI")
    assert _refused(lambda: _pack(lake, tables=tables)) == code
    for step in _fo().STEPS:
        assert _refused(lambda s=step: _run(s, lake, "a" * 64, tables=tables)) == code
    assert wire.sent == []


@pytest.mark.parametrize(
    ("tables", "code"),
    [([], "no_granted_tables"), (["bronze.nothing"], "no_readable_tables")],
)
def test_no_table_to_draft_is_named(tables: list[str], code: str, lake: Path) -> None:
    assert _refused(lambda: _pack(lake, tables=tables)) == code


def test_no_cell_value_is_in_the_manifest_or_a_step_result(lake: Path, wire: Wire) -> None:
    literals = ", ".join("('" + c.replace("'", "''") + "')" for c in CANARIES)
    _sql(
        lake,
        f"CREATE TABLE bronze.notes AS SELECT * FROM (VALUES {literals}, "
        "('Qx Canary Zulu'), ('QCZ')) v(remark)",
    )
    tables = [*TABLES, "bronze.notes"]
    wire.replies = {
        "OntologyDraft": DRAFT,
        "QuestionsDraft": _questions(
            ("How many notes are there?", "SELECT COUNT(*) AS n FROM bronze.notes")
        ),
        "ValuesDraft": same_values,
    }
    pack = _pack(lake, tables=tables)
    results = [_run(step, lake, pack["sha256"], tables=tables) for step in _fo().STEPS]
    assert results[2]["items"], results[2]
    shown = json.dumps([pack, results], ensure_ascii=False)
    sent = b"".join(wire.sent).decode("utf-8")
    for raw in [*CANARIES, "Qx Canary Zulu", "Kuala Lumpur", "SKU-BETA", "Ada Lovelace"]:
        assert raw not in shown, raw
        assert raw not in sent, raw


def test_the_prompts_are_pinned_to_their_version(lake: Path) -> None:
    root = Path(__file__).resolve().parents[1] / "prompts" / "fde_onboard"
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    texts = {
        name: (root / name).read_text(encoding="utf-8").strip()
        for name in ("questions.md", "values.md")
    }
    files = {n: hashlib.sha256(t.encode("utf-8")).hexdigest() for n, t in texts.items()}
    assert PINS[version] == files
    pack = _pack(lake)
    assert pack["manifest"]["prompts"] == {"version": version, "files": files}
    for step in ("questions", "values"):
        (send,) = _sends(pack, step)
        assert send["body"]["messages"][0]["content"] == texts[f"{step}.md"]
        assert send["body"]["max_tokens"] == 8192
    # the questions call reads the same context as the ontology call
    assert (
        _sends(pack, "questions")[0]["body"]["messages"][1]["content"]
        == _sends(pack, "ontology")[0]["body"]["messages"][1]["content"]
    )


def test_the_stored_ontology_version_names_the_digest(lake: Path, wire: Wire) -> None:
    wire.replies["OntologyDraft"] = DRAFT
    digest = _pack(lake)["sha256"]
    out = _run("ontology", lake, digest)
    assert out["status"] == "proposed", out
    version = ontology_data_store()._versions[out["version_id"]]
    assert version.provenance["trigger"] == f"onboard:{digest}"
    assert version.created_by == "steward-1"


# ---------------------------------------------------------------- questions
def test_a_kept_question_waits_for_its_own_decision(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor.semantic_import import store

    monkeypatch.setenv("DMS_SEMANTIC_IMPORT", "1")
    monkeypatch.setenv("DMS_VQ_RAG", "1")
    out = _ask_questions(lake, wire, Q_COUNT, Q_SUM)
    assert (out["status"], out["reason"], out["served"]) == ("proposed", "", False)
    assert [(i["question"], i["rows"]) for i in out["items"]] == [
        (Q_COUNT[0], [{"n": 4}]),
        (Q_SUM[0], [{"total": 250}]),
    ]
    rows = store.example_rows(lake, SPACE)
    assert {r["status"] for r in rows} == {"candidate"}
    assert {r["provenance"] for r in rows} == {"onboard:fde-onboard-01/v2"}
    assert _served(lake, Q_COUNT[0]) == []

    first = out["items"][0]
    assert _refused(lambda: _decide(lake, first["id"], "approve", OTHER)) == "question_not_found"
    assert _refused(lambda: _decide(lake, "imp_nothing", "approve")) == "question_not_found"
    got = _decide(lake, first["id"], "approve")
    assert got == {"asset_id": first["id"], "status": "approved", "used_in_answers": True}
    assert _served(lake, Q_COUNT[0]) == [first["sql"]]
    assert _refused(lambda: _decide(lake, first["id"], "approve")) == "question_not_pending"

    got = _decide(lake, first["id"], "revoke")
    assert got == {"asset_id": first["id"], "status": "revoked", "used_in_answers": False}
    assert _served(lake, Q_COUNT[0]) == []
    assert _refused(lambda: _decide(lake, first["id"], "approve")) == "question_not_pending"
    assert _refused(lambda: _decide(lake, first["id"], "revoke")) == "question_not_pending"

    monkeypatch.delenv("DMS_SEMANTIC_IMPORT")
    assert _decide(lake, out["items"][1]["id"], "approve")["used_in_answers"] is False


def test_used_in_answers_is_true_only_when_the_ask_path_reads_examples(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    def approve(question: str, sql: str, **env: str) -> bool:
        asset_id = _ask_questions(lake, wire, (question, sql))["items"][0]["id"]
        with monkeypatch.context() as m:
            for name, value in env.items():
                m.setenv(name, value)
            return _decide(lake, asset_id, "approve")["used_in_answers"]

    on = {"DMS_SEMANTIC_IMPORT": "1"}
    generative, plain = {**on, "DMS_PLAIN_PATH": "0"}, {**on, "DMS_PLAIN_PATH": "1"}
    count = "SELECT COUNT({}) AS n FROM bronze.orders"
    assert approve("Q one", count.format("order_id"), **generative) is False
    assert approve("Q two", count.format("item"), **generative, DMS_VQ_RAG="1") is True
    # the default path reads them through its own flag, whatever DMS_VQ_RAG says
    assert approve("Q three", count.format("amount"), **plain, DMS_VQ_RAG="1") is False
    assert approve("Q four", count.format("customer_id"), **plain, DMS_PLAIN_VQ="1") is True


def test_an_unread_store_is_refused_and_reopens_nothing(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor.lake_registry import _Lease
    from dms_executor.semantic_import import store

    asset_id = _ask_questions(lake, wire, Q_COUNT)["items"][0]["id"]
    _decide(lake, asset_id, "revoke")
    real = _Lease.execute

    def bad(self: Any, sql: Any, *args: Any, **kwargs: Any) -> Any:
        if "FROM main._semantic_import_examples" in str(sql):
            raise duckdb.IOException("read failed")
        return real(self, sql, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(_Lease, "execute", bad)
        digest = _pack(lake)["sha256"]
        assert _refused(lambda: _run("questions", lake, digest)) == "serving_unavailable"
        assert _refused(lambda: _decide(lake, asset_id, "revoke")) == "serving_unavailable"
    assert [r["status"] for r in store.example_rows(lake, SPACE)] == ["revoked"]


def test_one_question_has_one_decision(lake: Path, wire: Wire) -> None:
    import threading

    from dms_executor.semantic_import import store

    wire.replies["QuestionsDraft"] = _questions(Q_COUNT)
    digest = _pack(lake)["sha256"]
    gate = threading.Barrier(4)
    found: list[str] = []

    def go() -> None:
        gate.wait()
        found.extend(i["id"] for i in _run("questions", lake, digest)["items"])

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(found) == 4 and len(set(found)) == 1

    other = "SELECT COUNT(DISTINCT order_id) AS n FROM bronze.orders"
    twin = _ask_questions(lake, wire, (Q_COUNT[0], other))["items"][0]["id"]
    assert twin != found[0]
    _decide(lake, found[0], "revoke")
    assert _refused(lambda: _decide(lake, twin, "approve")) == "already_decided"
    assert {r["status"] for r in store.example_rows(lake, SPACE)} == {"revoked", "candidate"}
    assert _decide(lake, twin, "revoke")["status"] == "revoked"


def test_the_same_statement_is_told_by_what_it_returns() -> None:
    from dms_executor.fde_onboard import _flat

    base = "SELECT region AS r, SUM(amount) AS s FROM bronze.orders GROUP BY region ORDER BY s DESC"
    same = "select region, sum(amount) as total /* x */ from bronze.orders group by region"
    assert _flat(base) == _flat(f"{same} ORDER BY total DESC")
    assert _flat(base) != _flat(f"{same} ORDER BY region DESC")
    assert _flat("SELECT a AS a FROM t") != _flat("SELECT b AS b FROM t")
    assert _flat("SELECT (((") == "select ((("
    star = "SELECT *, SUM(a) OVER () AS x FROM t ORDER BY"
    assert _flat(f"{star} x") != _flat(f"{star} 2")
    assert _flat("SELECT 1 FROM t WHERE r = 'A'") != _flat("SELECT 1 FROM t WHERE r = 'a'")
    assert _flat("SELECT Item FROM Orders") == _flat('select "item" from orders')
    by_item = "SELECT item, COUNT(*) AS n FROM t GROUP BY item ORDER BY"
    assert _flat(f"{by_item} item") == _flat(f"{by_item} 1") == _flat(f"{by_item} item ASC")
    for tail in ("ORDER BY ABS(x) DESC", "HAVING x > y"):
        one = f"SELECT SUM(amount) AS x, SUM(order_id) AS y FROM t {tail}"
        assert _flat(one) != _flat(f"SELECT SUM(amount) AS y, SUM(order_id) AS x FROM t {tail}")


def test_two_questions_are_not_one_by_a_demo_rewrite() -> None:
    from dms_executor.fde_onboard import _key

    assert _key("Top 5 customers without excluding returns") != _key(
        "Top 5 suppliers without excluding returns"
    )
    assert _key("How many  orders ?") == _key("how many orders")


def test_a_revoked_question_does_not_return_with_other_punctuation(lake: Path, wire: Wire) -> None:
    first = _ask_questions(lake, wire, Q_COUNT)["items"][0]["id"]
    _decide(lake, first, "revoke")
    again = _ask_questions(lake, wire, (Q_COUNT[0].rstrip("?") + " !", Q_COUNT[1]))
    assert (again["items"], again["dropped"]) == ([], {"already_decided": 1})


def test_an_approved_statement_is_not_proposed_again_in_other_words(lake: Path, wire: Wire) -> None:
    """Else ``--measure`` grades an ask that is shown its own answer as an example."""
    first = _ask_questions(lake, wire, Q_COUNT)["items"][0]["id"]
    _decide(lake, first, "approve")
    again = _ask_questions(lake, wire, ("What is the number of orders?", Q_COUNT[1] + "\n"))
    assert (again["items"], again["dropped"]) == ([], {"already_decided": 1})


def test_an_import_row_is_not_decided_here(lake: Path) -> None:
    from dms_executor.semantic_import import store

    (asset_id,) = store.write_examples(
        [{"question": Q_COUNT[0], "sql": Q_COUNT[1]}],
        space_id=SPACE,
        warehouse=lake,
        actor="a",
        provenance="import:dbt",
    )
    for decision in ("approve", "revoke"):
        assert _refused(lambda d=decision: _decide(lake, asset_id, d)) == "question_not_found"


def test_approve_checks_the_statement_again(lake: Path, wire: Wire) -> None:
    from dms_executor.semantic_import import store

    out = _ask_questions(lake, wire, Q_ITEM)
    assert out["items"][0]["rows"] == [
        {"item": "BETA", "n": 1},
        {"item": "SKU-BETA", "n": 2},
        {"item": "SKU-GAMMA", "n": 1},
    ]
    _sql(lake, "DELETE FROM bronze.orders")
    assert _refused(lambda: _decide(lake, out["items"][0]["id"], "approve")) == "no_rows"
    assert store.example_rows(lake, SPACE)[0]["status"] == "candidate"


def test_a_second_run_reuses_pending_and_skips_decided(lake: Path, wire: Wire) -> None:
    from dms_executor.semantic_import import store

    first = _ask_questions(lake, wire, Q_COUNT, Q_SUM, Q_ITEM)
    ids = [i["id"] for i in first["items"]]
    _decide(lake, ids[0], "approve")
    _decide(lake, ids[1], "revoke")
    again = _ask_questions(lake, wire, Q_COUNT, Q_SUM, Q_ITEM)
    assert again["dropped"] == {"already_decided": 2}
    assert [i["id"] for i in again["items"]] == [ids[2]]
    assert again["drafted"] == 3
    assert len(store.example_rows(lake, SPACE)) == 3


def test_every_draft_is_either_kept_or_counted(lake: Path, wire: Wire) -> None:
    out = _ask_questions(
        lake,
        wire,
        Q_COUNT,
        ("Orders of item BETA?", "SELECT COUNT(*) AS n FROM bronze.orders WHERE item = 'BETA'"),
        ("Drop it", "DROP TABLE bronze.orders"),
    )
    assert out["drafted"] == 3
    assert out["dropped"] == {"literal_value": 1, "not_one_select": 1}
    assert out["drafted"] == len(out["items"]) + sum(out["dropped"].values())

    many = [(f"Question {n}?", Q_COUNT[1]) for n in range(25)]
    capped = _ask_questions(lake, wire, *many)
    assert (capped["drafted"], len(capped["items"])) == (25, 20)
    assert capped["dropped"] == {"over_limit": 5}
    twice = _ask_questions(lake, wire, Q_SUM, Q_SUM)
    assert (twice["drafted"], len(twice["items"]), twice["dropped"]) == (2, 1, {"duplicate": 1})

    none = _ask_questions(lake, wire, ("Drop it", "DROP TABLE bronze.orders"))
    assert (none["status"], none["reason"]) == ("refused", "nothing_survived_checks")
    assert (none["drafted"], none["items"], none["dropped"]) == (1, [], {"not_one_select": 1})


def test_a_scored_statement_is_not_stored(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor.semantic_import import store
    from dms_executor.skills_quarantine import item_content_hash

    monkeypatch.setenv("DMS_SCORED_ITEM_HASHES", item_content_hash(Q_COUNT[1]))
    out = _ask_questions(lake, wire, Q_COUNT, Q_SUM)
    assert out["dropped"] == {"scored_pack_write_blocked": 1}
    assert [i["question"] for i in out["items"]] == [Q_SUM[0]]
    assert [r["question"] for r in store.example_rows(lake, SPACE)] == [Q_SUM[0]]


def test_a_failed_call_is_refused_by_name(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire.replies["QuestionsDraft"] = "not json"
    wire.replies["ValuesDraft"] = {"decisions": [{"same": True}]}
    digest = _pack(lake)["sha256"]
    for step in ("questions", "values"):
        out = _run(step, lake, digest)
        assert (out["status"], out["reason"]) == ("refused", "output_invalid")
        assert out["items"] == [] and out["served"] is False
    monkeypatch.delenv("OPENVAULT_API_KEY")
    monkeypatch.delenv("CORTEX_API_KEY", raising=False)
    out = _run("questions", lake, digest)
    assert (out["status"], out["reason"]) == ("refused", "ao_ov_api_key_missing")


# ---------------------------------------------------------------- value mappings
def test_a_kept_mapping_is_a_proposed_note(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import space_knowledge as sk

    def reply(body: dict[str, Any]) -> dict[str, Any]:
        groups = json.loads(body["messages"][1]["content"])["value_groups"]
        city = [g for g in groups if g["column"] == "city"]
        (item,) = [g for g in groups if g["column"] == "item"]
        assert len(city) == 2
        kl = next(g for g in city if "U1L4S1U1L5" in [m["shape"] for m in g["members"]])
        long = next(m["mask"] for m in kl["members"] if m["shape"] == "U1L4S1U1L5")
        new_york = next(g for g in city if g is not kl)
        return {
            "decisions": [
                {"group_id": kl["group_id"], "same": True, "target": long},
                {"group_id": new_york["group_id"], "same": False},
                {"group_id": item["group_id"], "same": True, "target": "V99"},
                {"group_id": "g999", "same": True, "target": "V01"},
            ]
        }

    wire.replies["ValuesDraft"] = reply
    out = _run("values", lake, _pack(lake)["sha256"])
    assert (out["status"], out["reason"], out["served"]) == ("proposed", "", False)
    assert out["dropped"] == {"model_says_distinct": 1, "unknown_target": 1, "unknown_group": 1}
    (kept,) = out["items"]
    assert set(kept) == {"note_id", "table", "column", "folds", "spellings"}
    assert (kept["table"], kept["column"], kept["folds"], kept["spellings"]) == (
        "bronze.customers",
        "city",
        ["initials"],
        2,
    )
    (note,) = sk.list_notes(space_id=SPACE, path=lake)
    assert (note["note_id"], note["status"]) == (kept["note_id"], "proposed")

    monkeypatch.delenv("OPENVAULT_URL")  # no rank call: approval is what decides
    ask = "orders for Kuala Lumpur"
    assert sk.knowledge_prompt(ask, space_id=SPACE, warehouse=lake) == ""
    monkeypatch.setenv("OPENVAULT_URL", "http://127.0.0.1:9")
    again = _run("values", lake, _pack(lake)["sha256"])
    assert [i["note_id"] for i in again["items"]] == [kept["note_id"]]
    assert len(sk.list_notes(space_id=SPACE, path=lake)) == 1

    sk.approve_note(note_id=kept["note_id"], actor="steward-1", path=lake)
    after = _run("values", lake, _pack(lake)["sha256"])
    assert after["dropped"]["already_decided"] == 1
    assert (after["status"], after["reason"]) == ("refused", "nothing_survived_checks")
    monkeypatch.delenv("OPENVAULT_URL")
    assert "Kuala Lumpur" in sk.knowledge_prompt(ask, space_id=SPACE, warehouse=lake)


def test_a_mapping_the_steward_replaced_is_not_proposed_again(lake: Path, wire: Wire) -> None:
    from dms_executor import space_knowledge as sk

    wire.replies["ValuesDraft"] = same_values
    first = _run("values", lake, _pack(lake)["sha256"])["items"]
    note = first[0]["note_id"]
    sk.approve_note(note_id=note, actor="s", path=lake)
    new = sk.revise_note(note_id=note, body="KL is another place here", actor="s", path=lake)
    sk.approve_note(note_id=new["note_id"], actor="s", path=lake)
    again = _run("values", lake, _pack(lake)["sha256"])
    assert again["dropped"] == {"already_decided": 1}
    assert [i["note_id"] for i in again["items"]] == [i["note_id"] for i in first[1:]]


def test_every_value_group_is_kept_or_counted(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    def reply(body: dict[str, Any]) -> dict[str, Any]:
        first = same_values(body)["decisions"][0]
        return {"decisions": [first, first, {**first, "same": False}]}

    wire.replies["ValuesDraft"] = reply
    out = _run("values", lake, _pack(lake)["sha256"])
    assert (len(out["items"]), out["dropped"]) == (1, {"duplicate": 2, "not_answered": 2})
    monkeypatch.setattr(_fo(), "MAX_GROUPS", 1)
    out = _run("values", lake, _pack(lake)["sha256"])
    assert (len(out["items"]), out["dropped"]) == (1, {"duplicate": 2, "over_limit": 2})


@pytest.mark.parametrize("reason", ["space_knowledge_off", "no_value_groups"])
def test_a_skipped_values_step_sends_nothing(
    reason: str, lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    tables = list(TABLES)
    if reason == "space_knowledge_off":
        monkeypatch.delenv("DMS_SPACE_KNOWLEDGE")
    else:
        _sql(lake, "CREATE TABLE bronze.plain AS SELECT 1 AS id")
        tables = ["bronze.plain"]
    pack = _pack(lake, tables=tables)
    assert pack["manifest"]["skipped"] == {"values": reason}
    assert _sends(pack, "values") == []
    out = _run("values", lake, pack["sha256"], tables=tables)
    assert out == {"status": "off", "reason": reason, "served": False, "items": [], "dropped": {}}
    assert wire.sent == []


def test_a_busy_lake_is_serving_unavailable(
    lake: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import demo_warehouse
    from dms_executor.lake_registry import ServingWaitCancelled

    def busy(_path: Path) -> Any:
        raise ServingWaitCancelled()

    out = _ask_questions(lake, wire, Q_COUNT)
    digest = _pack(lake)["sha256"]
    monkeypatch.setattr(demo_warehouse, "connect_serving", busy)
    for call in (
        lambda: _pack(lake),
        lambda: _run("ontology", lake, digest),
        lambda: _decide(lake, out["items"][0]["id"], "approve"),
    ):
        assert _refused(call) == "serving_unavailable"
