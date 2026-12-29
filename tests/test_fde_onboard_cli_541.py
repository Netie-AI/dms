"""FDE-ONBOARD-01 (dms#541): the confirmed onboarding command and its measure.

The command only talks HTTP. The first half fakes that seam and asserts what a
person sees (printed text, exit code, pack files). The second half runs it
against the real app, with the model faked at ``httpx.post`` and the Cortex
insights call faked, and for the measure asserts the served envelope it graded.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor import Executor, canonical_space_id
from dms_executor.envelope import assert_envelope_valid, build_audit_receipt
from test_fde_onboard_pack_541 import CANARIES, FLAGS, Wire, same_values
from test_onto_propose_e2e_01 import (
    CANARY_EMAIL,
    CANARY_NAME,
    CUSTOMERS,
    DRAFT,
    JOIN_SQL,
    ORDERS,
    _app,
    _Insights,
    _minter,
    _Submit,
)

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "fde" / "onboard.py"
SPACE = "spc_cli"
QUESTION = "What is total revenue by customer region?"
SQL = (
    "SELECT c.region, SUM(o.amount) AS revenue FROM bronze.orders o "
    "JOIN bronze.customers c ON o.customer_id = c.customer_id "
    "GROUP BY c.region ORDER BY c.region"
)
GOLD = [{"region": "North", "revenue": 150}, {"region": "South", "revenue": 100}]
OTHER = [{"region": "North", "revenue": 1}, {"region": "South", "revenue": 100}]
MASKED = [{"region": "DMSMASK_name_01", "revenue": 150}, {"region": "South", "revenue": 100}]
OUTCOMES = (
    "agrees",
    "abstained",
    "disagrees",
    "not_comparable",
    "invalid_envelope",
    "demo_fallback",
    "http_error",
)
STEPS_PATH = f"/v1/spaces/{SPACE}/onboard/"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("fde_onboard_cli_541", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


onboard = _load()


@pytest.fixture(autouse=True)
def _kit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_FDE_KIT", "1")


class _Res:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> Any:
        return self._body


class _Fake:
    """``replies`` maps a path to a body, a ``_Res``, an exception, or a list of them."""

    def __init__(self, replies: dict[str, Any]) -> None:
        self.replies = replies
        self.calls: list[tuple[str, str, Any]] = []

    def _reply(self, method: str, path: str, body: Any) -> _Res:
        self.calls.append((method, path, body))
        got = self.replies[path]
        if isinstance(got, list):
            got = got.pop(0)
        if isinstance(got, Exception):
            raise got
        return got if isinstance(got, _Res) else _Res(200, got)

    def get(self, path: str, **kw: Any) -> _Res:
        return self._reply("GET", path, kw.get("params"))

    def post(self, path: str, **kw: Any) -> _Res:
        return self._reply("POST", path, kw.get("json"))

    def paths(self) -> list[str]:
        return [p for _m, p, _b in self.calls]


def _manifest() -> dict[str, Any]:
    context = {
        "tables": [
            {"table": "bronze.orders", "columns": [{"name": "order_id"}, {"name": "amount"}]},
            {"table": "bronze.customers", "columns": [{"name": "région"}]},
        ]
    }
    body = {
        "role": "ontology",
        "messages": [
            {"role": "system", "content": "s"},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ],
    }
    doc = {
        "format": "fde_send/2",
        "space_id": SPACE,
        "sends": [
            {"step": "ontology", "body": body},
            {"step": "questions", "body": body},
        ],
        "skipped": {"values": "space_knowledge_off"},
        "not_covered": ["--measure asks each kept question."],
    }
    raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "manifest": doc}


def _ontology(status: str = "proposed", reason: str = "") -> dict[str, Any]:
    return {
        "status": status,
        "reason": reason,
        "version_id": "ver_1" if status == "proposed" else None,
        "items": [],
        "dropped": [],
    }


def _questions(n: int = 1, **over: Any) -> dict[str, Any]:
    items = [
        {"id": f"imp_{i}", "question": f"{QUESTION} ({i})", "sql": SQL, "rows": GOLD}
        for i in range(n)
    ]
    return {
        "status": "proposed",
        "reason": "",
        "served": False,
        "drafted": n + 2,
        "items": items,
        "dropped": {"unverified_join:no_ontology": 2},
        **over,
    }


def _values(status: str = "proposed", reason: str = "") -> dict[str, Any]:
    item = {
        "note_id": "kn_1",
        "table": "bronze.customers",
        "column": "region",
        "folds": ["initials"],
        "spellings": 3,
    }
    return {
        "status": status,
        "reason": reason,
        "served": False,
        "items": [item] if status == "proposed" else [],
        "dropped": {"model_says_distinct": 1} if status == "proposed" else {},
    }


def _server(**over: Any) -> _Fake:
    replies = {
        STEPS_PATH + "ontology": _ontology(),
        STEPS_PATH + "questions": _questions(),
        STEPS_PATH + "values": _values(),
        STEPS_PATH + "manifest": _manifest(),
    }
    replies.update({(k if k.startswith("/") else STEPS_PATH + k): v for k, v in over.items()})
    return _Fake(replies)


DIGEST = _manifest()["sha256"]
RECORD = f"send_manifest.{DIGEST[:12]}.json"


def _shown(out: Path) -> None:
    """The manifest a person read, as the first command leaves it."""
    out.mkdir(exist_ok=True)
    doc = _manifest()["manifest"]
    raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    (out / "send_manifest.json").write_bytes(raw)


def _run(client: _Fake, out: Path, *extra: str) -> int:
    if not out.is_file() and "--confirm-pack" not in extra:
        _shown(out)
    argv = ["--space", SPACE, "--out", str(out), "--confirm-pack", DIGEST, *extra]
    return onboard.main(argv, client=client)


def _env(rows: list[dict[str, Any]], badge: str = "L2_VALIDATED", **over: Any) -> dict[str, Any]:
    abstained = badge == "ABSTAIN"
    sql = None if abstained else SQL
    env = {
        "badge": badge,
        "abstained": abstained,
        "route": "generative",
        "text": "; ".join(f"{r['region']}: {r['revenue']}" for r in rows),
        "rows": rows,
        "values": [{"name": str(r["region"]), "value": r["revenue"]} for r in rows],
        "sql_used": sql,
        "audit_id": "aud_1",
        "as_of": "2026-01-01T00:00:00Z",
        "contributing_sources": [],
        "audit_receipt": build_audit_receipt(
            abstained=abstained, badge=badge, rows=rows, sql_used=sql, assumptions=[]
        ),
    }
    return {**env, **over}


def _refusal(**over: Any) -> dict[str, Any]:
    return _env([], "ABSTAIN", text="I could not answer that.", **over)


# ---- the first command's printed manifest --------------------------------------


def test_unconfirmed_run_writes_the_exact_bytes_and_names_every_column(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "files"
    source.mkdir()
    (source / "orders.csv").write_bytes(b"a\n1\n")
    client = _Fake(
        {
            "/v1/studio/ingest-batch": {"ingested": 1},
            "/v1/ontology/data/propose": _ontology("refused", "pack_not_confirmed"),
            STEPS_PATH + "manifest": _manifest(),
        }
    )
    out = tmp_path / "pack"
    argv = ["--source", str(source), "--space", SPACE, "--out", str(out)]
    assert onboard.main(argv, client=client) == 2
    printed = capsys.readouterr().out
    sha = _manifest()["sha256"]
    assert hashlib.sha256((out / "send_manifest.json").read_bytes()).hexdigest() == sha
    for name in ("bronze.orders", "order_id", "amount", "bronze.customers", "région"):
        assert name in printed, name
    assert "ontology: 1" in printed and "questions: 1" in printed
    assert "values: space_knowledge_off" in printed
    assert "--measure asks each kept question." in printed
    assert f"--confirm-pack {sha}" in printed
    assert sorted(p.name for p in out.iterdir()) == ["send_manifest.json"]


def test_manifest_bytes_that_do_not_match_the_server_digest_exit_4(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lying = {**_manifest(), "sha256": "b" * 64}
    client = _server(ontology=_Res(409, {"detail": "pack_changed"}), manifest=lying)
    assert _run(client, tmp_path) == 4
    assert "--confirm-pack" not in capsys.readouterr().out


@pytest.mark.parametrize(("status", "code"), [(409, 2), (503, 4)])
def test_manifest_refusal_names_the_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], status: int, code: int
) -> None:
    client = _server(
        ontology=_Res(409, {"detail": "pack_changed"}),
        manifest=_Res(status, {"detail": "samples_on"}),
    )
    assert _run(client, tmp_path) == code
    assert "samples_on" in capsys.readouterr().err


# ---- usage ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        ["--only", "questions"],
        ["--measure"],
        ["--confirm-pack", DIGEST, "--only", "questions,nope"],
        ["--confirm-pack", DIGEST, "--only", "ontology,values", "--measure"],
        ["--confirm-pack", DIGEST, "--advice"],
    ],
)
def test_usage_errors_exit_4_and_send_nothing(tmp_path: Path, extra: list[str]) -> None:
    client = _server()
    argv = ["--source", str(tmp_path), "--space", SPACE, "--out", str(tmp_path / "o"), *extra]
    assert onboard.main(argv, client=client) == 4
    assert client.calls == []


def test_missing_source_without_confirm_pack_is_still_argparse_required(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stop:
        onboard.main(["--space", SPACE, "--out", str(tmp_path)], client=_server())
    assert stop.value.code == 2
    assert "the following arguments are required: --source" in capsys.readouterr().err


# ---- the confirmed run -----------------------------------------------------------


def test_confirmed_run_posts_each_step_with_the_digest_and_never_ingests(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = _server()
    (tmp_path / "send_manifest.json").write_bytes(b"{}")
    digest = hashlib.sha256(b"{}").hexdigest()
    assert _run(client, tmp_path, "--confirm-pack", digest) == 0
    assert client.calls == [
        ("POST", STEPS_PATH + step, {"confirmed_sha256": digest})
        for step in ("ontology", "questions", "values")
    ]
    files = json.loads((tmp_path / "manifest.json").read_text("utf-8"))["files"]
    assert set(files) == {
        "proposal.json",
        "questions.json",
        "values.json",
        "REVIEW.md",
        f"send_manifest.{digest[:12]}.json",
    }
    for name, sha in files.items():
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == sha
    kept = json.loads((tmp_path / "questions.json").read_text("utf-8"))
    assert [set(i) for i in kept["items"]] == [{"id", "question", "sql"}]
    review = (tmp_path / "REVIEW.md").read_text("utf-8")
    assert "imp_0" in review and QUESTION in review and SQL in review
    assert f"POST /v1/spaces/{SPACE}/onboard/questions/imp_0/decision" in review
    assert "kn_1" in review and "bronze.customers.region" in review and "3 spellings" in review
    assert f"GET /v1/studio/knowledge?space_id={SPACE}" in review
    assert "POST /v1/studio/knowledge/{note_id}/approve" in review
    assert "unverified_join:no_ontology" in review and "model_says_distinct" in review
    assert "DMS_SEMANTIC_IMPORT=1" in review and "never as a stored answer" in review
    assert "DMS_SPACE_KNOWLEDGE=1" in review and "real cell values" in review
    assert "--only questions" in review
    assert "/v1/ontology/data/versions/ver_1/approve" in review
    assert "measure" not in capsys.readouterr().out.lower()


def test_only_runs_the_named_steps_in_the_fixed_order(tmp_path: Path) -> None:
    client = _server()
    assert _run(client, tmp_path, "--only", "values,questions") == 0
    assert client.paths() == [STEPS_PATH + "questions", STEPS_PATH + "values"]
    assert not (tmp_path / "proposal.json").exists()


@pytest.mark.parametrize(
    ("reply", "code", "said"),
    [
        (_Res(404, {"detail": "Not Found"}), 3, "DMS_FDE_ONBOARD is off on the server"),
        (_Res(409, {"detail": "pack_not_confirmed"}), 2, "pack_not_confirmed"),
        (_Res(403, {"detail": "steward_grant_required"}), 4, "steward_grant_required"),
        (TimeoutError("slow"), 4, "TimeoutError"),
    ],
)
def test_first_step_failure_writes_no_pack_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], reply: Any, code: int, said: str
) -> None:
    client = _server(ontology=reply)
    out = tmp_path / "pack"
    assert _run(client, out) == code
    assert said in capsys.readouterr().err
    assert client.paths() == [STEPS_PATH + "ontology"]
    sent = {RECORD} if isinstance(reply, TimeoutError) else set()
    assert {p.name for p in out.iterdir()} == {"send_manifest.json"} | sent


def test_pack_changed_shows_the_new_manifest_and_leaves_earlier_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = _server(ontology=_Res(409, {"detail": "pack_changed"}))
    (tmp_path / "proposal.json").write_text("earlier", encoding="utf-8")
    assert _run(client, tmp_path) == 2
    assert f"--confirm-pack {_manifest()['sha256']}" in capsys.readouterr().out
    assert (tmp_path / "proposal.json").read_text("utf-8") == "earlier"
    assert (tmp_path / "send_manifest.json").exists()
    assert client.paths() == [STEPS_PATH + "ontology", STEPS_PATH + "manifest"]


def test_a_later_refusal_keeps_the_files_of_the_finished_steps(tmp_path: Path) -> None:
    client = _server(questions=_Res(409, {"detail": "no_readable_tables"}))
    assert _run(client, tmp_path) == 2
    assert client.paths() == [STEPS_PATH + "ontology", STEPS_PATH + "questions"]
    files = json.loads((tmp_path / "manifest.json").read_text("utf-8"))["files"]
    assert set(files) == {"proposal.json", "REVIEW.md", RECORD}


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"values": _values("off", "space_knowledge_off")}, 0),
        ({"values": _values("refused", "nothing_survived_checks")}, 0),
        ({"values": _values("refused", "send_not_confirmed")}, 2),
        ({"ontology": _ontology("refused", "nothing_survived_checks")}, 2),
        ({"questions": _questions(0, status="refused", reason="output_invalid")}, 2),
    ],
)
def test_a_refused_step_exits_2_after_writing_its_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], over: dict[str, Any], code: int
) -> None:
    assert _run(_server(**over), tmp_path) == code
    (step, reply), *_ = over.items()
    name = "proposal.json" if step == "ontology" else f"{step}.json"
    assert json.loads((tmp_path / name).read_text("utf-8"))["reason"] == reply["reason"]
    assert reply["reason"] in capsys.readouterr().err


def _index(out: Path) -> dict[str, Any]:
    """manifest.json, with every hash in it checked against the folder."""
    index = json.loads((out / "manifest.json").read_text("utf-8"))
    for name, sha in {**index["files"], **index.get("earlier_files", {})}.items():
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == sha, name
    return index


def test_an_out_path_that_cannot_be_a_folder_sends_nothing(tmp_path: Path) -> None:
    out = tmp_path / "pack"
    out.write_text("x", encoding="utf-8")
    client = _server()
    assert _run(client, out) == 4
    assert client.calls == []


def test_a_missing_grader_is_named_before_anything_is_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def missing() -> Any:
        raise ModuleNotFoundError("No module named 'duckdb'", name="duckdb")

    monkeypatch.setattr(onboard, "_eval_pack", missing)
    client = _server()
    assert _run(client, tmp_path / "pack", "--confirm-pack", DIGEST, "--measure") == 4
    assert client.calls == [] and not (tmp_path / "pack").exists()
    assert "duckdb" in capsys.readouterr().err


def test_a_lost_connection_keeps_what_was_already_answered(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = _server(
        questions=_Res(409, {"detail": "pack_changed"}), manifest=ConnectionError("down")
    )
    assert _run(client, tmp_path) == 4
    assert "ConnectionError" in capsys.readouterr().err
    assert set(_index(tmp_path)["files"]) == {"proposal.json", "REVIEW.md", RECORD}
    assert "questions: pack_changed" in (tmp_path / "REVIEW.md").read_text("utf-8")


def test_a_step_reply_is_on_disk_before_the_next_call(tmp_path: Path) -> None:
    class Stop(BaseException):
        pass

    client = _server()
    real = client.post

    def post(path: str, **kw: Any) -> Any:
        if path.endswith("/questions"):
            raise Stop
        return real(path, **kw)

    client.post = post  # type: ignore[method-assign]
    with pytest.raises(Stop):
        _run(client, tmp_path)
    assert (tmp_path / "proposal.json").is_file()


def test_no_answer_is_not_called_a_refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(_server(ontology=TimeoutError("slow")), tmp_path / "pack") == 4
    said = capsys.readouterr().err
    assert "may have been sent" in said and "refused" not in said


def test_a_404_for_the_space_is_not_the_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = _server(ontology=_Res(404, {"detail": "space_not_found"}))
    assert _run(client, tmp_path / "pack") == 4
    said = capsys.readouterr().err
    assert "space_not_found" in said and "DMS_FDE_ONBOARD" not in said


def test_files_of_an_earlier_run_are_marked_and_every_hash_holds(tmp_path: Path) -> None:
    raw = b'{"n":1}'
    digest = hashlib.sha256(raw).hexdigest()
    (tmp_path / "send_manifest.json").write_bytes(raw)
    client = _server(**{"/v1/chat/ask": [_env(GOLD)]})
    assert _run(client, tmp_path, "--confirm-pack", digest, "--measure") == 0
    assert "earlier_files" not in _index(tmp_path)

    none = _questions(0, status="refused", reason="nothing_survived_checks", drafted=2)
    args = ("--confirm-pack", digest, "--only", "questions")
    assert _run(_server(questions=none), tmp_path, *args) == 2
    index = _index(tmp_path)
    kept = f"send_manifest.{digest[:12]}.json"
    assert set(index["files"]) == {"questions.json", "REVIEW.md", kept}
    assert set(index["earlier_files"]) == {"proposal.json", "values.json", "measure.json"}
    review = (tmp_path / "REVIEW.md").read_text("utf-8")
    assert "From an earlier run, not this one: measure.json, proposal.json, values.json" in review

    # a new manifest does not replace the one that was sent
    changed = _server(ontology=_Res(409, {"detail": "pack_changed"}))
    assert _run(changed, tmp_path, "--confirm-pack", digest) == 2
    assert (tmp_path / kept).read_bytes() == raw
    assert set(_index(tmp_path)["files"]) == {"questions.json", "REVIEW.md", kept}


@pytest.mark.parametrize("left", ["nothing", "another manifest", "a cut record"])
def test_the_record_is_read_from_the_server_when_the_folder_lacks_it(
    tmp_path: Path, left: str
) -> None:
    out = tmp_path / "pack"
    if left != "nothing":
        out.mkdir()
        name = "send_manifest.json" if left == "another manifest" else RECORD
        (out / name).write_bytes(b'{"space_id":')
    client = _server()
    assert _run(client, out, "--confirm-pack", DIGEST) == 0
    assert client.paths()[0] == STEPS_PATH + "manifest"
    assert hashlib.sha256((out / RECORD).read_bytes()).hexdigest() == DIGEST
    assert RECORD in _index(out)["files"]


def test_a_digest_is_read_in_any_case_and_a_cut_one_is_usage(tmp_path: Path) -> None:
    assert _run(_server(), tmp_path / "a", "--confirm-pack", f" {DIGEST.upper()}") == 0
    cut = _server()
    assert _run(cut, tmp_path / "b", "--confirm-pack", DIGEST[:12]) == 4
    assert cut.calls == [] and not (tmp_path / "b").exists()


def test_a_digest_of_an_older_manifest_stops_before_any_send(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = _server()
    assert _run(client, tmp_path / "pack", "--confirm-pack", "b" * 64) == 2
    assert set(client.paths()) == {STEPS_PATH + "manifest"}
    said = capsys.readouterr()
    assert "pack_changed" in said.err and f"--confirm-pack {DIGEST}" in said.out


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (ConnectionError("down"), 4),
        (_Res(503, {"detail": "x"}), 4),
        (_Res(429, {"detail": "slow down"}), 4),
        (_Res(409, {"detail": "samples_on"}), 2),
        (_Res(404, {"detail": "Not Found"}), 3),
    ],
)
def test_nothing_is_sent_when_the_record_cannot_be_kept(
    tmp_path: Path, reply: Any, code: int
) -> None:
    client = _server(manifest=reply)
    assert _run(client, tmp_path / "pack", "--confirm-pack", DIGEST) == code
    assert client.paths() == [STEPS_PATH + "manifest"]
    assert not (tmp_path / "pack").exists()


def test_the_manifest_prints_on_a_terminal_that_cannot_show_a_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io

    pack = _manifest()
    content = json.dumps({"tables": [{"table": "bronze.t", "columns": [{"name": "\u5ba2\u6237"}]}]})
    pack["manifest"]["sends"][0]["body"]["messages"][1]["content"] = content
    raw = json.dumps(pack["manifest"], ensure_ascii=False, separators=(",", ":")).encode()
    pack["sha256"] = hashlib.sha256(raw).hexdigest()
    screen = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr("sys.stdout", screen)
    client = _server(ontology=_Res(409, {"detail": "pack_changed"}), manifest=pack)
    assert _run(client, tmp_path) == 2
    screen.flush()
    printed = screen.buffer.getvalue().decode("cp1252")
    assert "\\u5ba2\\u6237" in printed and f"--confirm-pack {pack['sha256']}" in printed


# ---- measure ---------------------------------------------------------------------


def _measured(tmp_path: Path, reply: Any, n: int = 1) -> tuple[int, dict[str, Any], _Fake]:
    client = _server(questions=_questions(n), **{"/v1/chat/ask": [reply] * n})
    code = _run(client, tmp_path, "--only", "questions", "--measure")
    return code, json.loads((tmp_path / "measure.json").read_text("utf-8")), client


CASES = {
    "match": (_env(GOLD), "agrees", True),
    "match_ai": (_env(GOLD, "AI_SQL_RAN"), "agrees", True),
    "differ": (_env(OTHER), "disagrees", True),
    "differ_ai": (_env(OTHER, "AI_SQL_RAN"), "disagrees", True),
    "abstain": (_refusal(), "abstained", True),
    "clarify": (_refusal(route="needs_clarification"), "abstained", True),
    "reconfirm": (
        _refusal(reconfirm={"suggested_question": "Revenue by region?"}),
        "abstained",
        True,
    ),
    "broken": (_env(GOLD, audit_id=""), "invalid_envelope", False),
    "broken_ai": (_env(GOLD, "AI_SQL_RAN", values=[]), "invalid_envelope", False),
    "demo": (
        _env(GOLD, demo_fallback_used=True, demo_fallback_banner=True),
        "demo_fallback",
        True,
    ),
    "demo_mode_ai": (_env(GOLD, "AI_SQL_RAN", ask_mode="demo"), "demo_fallback", True),
    "masked": (_env(MASKED), "not_comparable", True),
    "masked_ai": (_env(MASKED, "AI_SQL_RAN"), "not_comparable", True),
}


@pytest.mark.parametrize("case", list(CASES))
def test_measure_outcome(tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str) -> None:
    env, outcome, valid = CASES[case]
    if valid:
        assert_envelope_valid(dict(env))
    code, got, client = _measured(tmp_path, env)
    assert {k: got[k] for k in OUTCOMES} == {k: int(k == outcome) for k in OUTCOMES}
    assert got["asked"] == 1 and got["drafted"] == got["dropped"] + got["asked"] == 3
    assert got["correct"] is None and got["wrong"] is None
    assert got["reference"] == "proposed_sql_unreviewed"
    assert got["truth"] == "none_until_a_steward_approves"
    assert set(got) == {
        "reference",
        "truth",
        "correct",
        "wrong",
        "drafted",
        "dropped",
        "asked",
        *OUTCOMES,
    }
    assert code == (2 if outcome in ("invalid_envelope", "demo_fallback") else 0)
    asks = [body for _m, path, body in client.calls if path == "/v1/chat/ask"]
    assert asks == [{"question": f"{QUESTION} (0)", "space_id": SPACE}]
    agrees = int(outcome == "agrees")
    line = f"{agrees} of 1 agree with a proposal no steward has reviewed. This is not accuracy."
    assert line in capsys.readouterr().out
    assert line in (tmp_path / "REVIEW.md").read_text("utf-8")
    raw = (tmp_path / "measure.json").read_text("utf-8")
    for banned in (QUESTION, '"CORRECT"', '"WRONG"', "%"):
        assert banned not in raw


@pytest.mark.parametrize(
    "reply", [_Res(503, {"detail": "x"}), ConnectionError("down"), {"text": "no badge"}]
)
def test_measure_http_error_exits_2_with_files_written(tmp_path: Path, reply: Any) -> None:
    code, got, _client = _measured(tmp_path, reply)
    assert code == 2
    assert got["http_error"] == got["asked"] == 1
    files = json.loads((tmp_path / "manifest.json").read_text("utf-8"))["files"]
    assert set(files) == {"questions.json", "measure.json", "REVIEW.md", RECORD}


def test_the_same_kept_question_is_asked_once(tmp_path: Path) -> None:
    twice = _questions(1)
    twice["items"] = twice["items"] * 2
    twice["drafted"] = 4
    client = _server(questions=twice, **{"/v1/chat/ask": [_env(GOLD)]})
    assert _run(client, tmp_path, "--only", "questions", "--measure") == 0
    got = json.loads((tmp_path / "measure.json").read_text("utf-8"))
    assert (got["asked"], got["agrees"], got["dropped"]) == (1, 1, 3)


def test_no_request_creates_a_space_or_approves(tmp_path: Path) -> None:
    _code, _got, client = _measured(tmp_path, _env(GOLD))
    for _method, path, _body in client.calls:
        assert path != "/v1/spaces"
        assert not path.endswith(("/approve", "/decision"))


# ---- against the real app ---------------------------------------------------------

CITIES = b"city_id,city\n1,Kuala Lumpur\n2,KL\n3,New York\n4,NY\n"
TWO_TABLES = {"question": "What is total revenue by customer region?", "sql": JOIN_SQL}


class _Spy:
    """The real app, with every path the command used and every ask envelope."""

    def __init__(self, app: Any) -> None:
        from fastapi.testclient import TestClient

        self.client = TestClient(app)
        self.calls: list[tuple[str, str]] = []
        self.envelopes: list[dict[str, Any]] = []

    def get(self, path: str, **kw: Any) -> Any:
        self.calls.append(("GET", path))
        return self.client.get(path, **kw)

    def post(self, path: str, **kw: Any) -> Any:
        self.calls.append(("POST", path))
        res = self.client.post(path, **kw)
        if path == "/v1/chat/ask":
            self.envelopes.append(res.json())
        return res


class _Live:
    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, flag: bool = True
    ) -> None:
        if flag:
            monkeypatch.setenv("DMS_FDE_ONBOARD", "1")
        self.path = tmp_path / "cli.duckdb"
        self.app, self.space = _app(self.path, monkeypatch, [], ingest=False)
        monkeypatch.setenv("DMS_ONTO_PROPOSE_SAMPLES", "0")
        from cortex_client.gate import ComplianceDecision

        monkeypatch.setattr(
            "dms_api.routes.fde_onboard.compliance_gate",
            lambda *, action, **_: ComplianceDecision(allowed=True, reason="t", action=action),
        )
        self.wire = Wire()
        self.wire.replies = {
            "OntologyDraft": DRAFT,
            "QuestionsDraft": {"questions": [TWO_TABLES]},
            "ValuesDraft": same_values,
        }
        monkeypatch.setattr(httpx, "post", self.wire)
        self.spy = _Spy(self.app)
        self.source = tmp_path / "files"
        self.source.mkdir()
        (self.source / "orders.csv").write_bytes(ORDERS)
        (self.source / "customers.csv").write_bytes(CUSTOMERS)
        self.out = tmp_path / "pack"

    def first(self) -> int:
        argv = ["--source", str(self.source), "--space", self.space, "--out", str(self.out)]
        return onboard.main(argv, client=self.spy)

    def digest(self) -> str:
        return hashlib.sha256((self.out / "send_manifest.json").read_bytes()).hexdigest()

    def confirm(self, digest: str, *extra: str) -> int:
        argv = ["--space", self.space, "--out", str(self.out), "--confirm-pack", digest, *extra]
        return onboard.main(argv, client=self.spy)

    def read(self, name: str) -> Any:
        return json.loads((self.out / name).read_text("utf-8"))

    def stored(self) -> list[Any]:
        from dms_executor.semantic_import import store
        from dms_executor.space_knowledge import list_notes

        sid = canonical_space_id(self.space)
        found: list[Any] = [
            row
            for status in ("proposed", "approved", "revoked")
            for row in ontology_data_store().space_items(sid, status)
        ]
        found += store.example_rows(self.path, sid)
        with pytest.MonkeyPatch.context() as on:
            on.setenv("DMS_SPACE_KNOWLEDGE", "1")
            found += list_notes(space_id=sid, path=self.path)
        return found


@pytest.fixture
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from dms_api.settings import get_settings

    for name in FLAGS:
        monkeypatch.delenv(name, raising=False)
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()
    get_settings.cache_clear()


def _live_asks(live: _Live, monkeypatch: pytest.MonkeyPatch) -> _Insights:
    """The product ask path with Cortex faked, as ``_ask`` in the propose e2e does."""
    from cortex_client.client import CortexClient
    from dms_api.settings import Settings, get_settings

    stub = _Insights()
    monkeypatch.setattr("cortex_client.compute.httpx.Client", stub.client())
    inner = CortexClient("http://127.0.0.1:9", api_key="ov_test", timeout=5.0)
    live.app.state.ask_service = Executor(
        cortex=_Submit(live.path, inner), minter=_minter(), warehouse_path=live.path
    )
    live.app.state.cortex = inner
    live.app.dependency_overrides[get_settings] = lambda: Settings(
        dms_ask_mode="live", dms_demo_fallback=False
    )
    return stub


@pytest.mark.usefixtures("_clean")
def test_first_command_with_the_flag_on_sends_and_stores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live = _Live(tmp_path, monkeypatch)
    assert live.first() == 2
    assert live.wire.sent == []
    assert live.stored() == []
    printed = capsys.readouterr().out
    for name in (
        "bronze.orders",
        "bronze.customers",
        "order_id",
        "customer_id",
        "amount",
        "customer_name",
        "email",
        "region",
    ):
        assert name in printed, name
    assert re.search(r"sha256 ([0-9a-f]{64})", printed).group(1) == live.digest()
    assert sorted(p.name for p in live.out.iterdir()) == ["send_manifest.json"]


@pytest.mark.usefixtures("_clean")
def test_confirm_approve_links_then_measure_a_two_table_question(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live = _Live(tmp_path, monkeypatch)
    assert live.first() == 2

    # No link is approved yet, so the two-table question is dropped.
    assert live.confirm(live.digest()) == 2
    assert live.wire.sent
    before = live.read("questions.json")
    assert before["items"] == [] and before["reason"] == "nothing_survived_checks"
    assert [c.split(":")[0] for c in before["dropped"]] == ["unverified_join"]
    proposal = live.read("proposal.json")
    assert proposal["status"] == "proposed", proposal

    # The steward, not the command, approves the links.
    ok = live.spy.client.post(f"/v1/ontology/data/versions/{proposal['version_id']}/approve")
    assert ok.status_code == 200, ok.text

    _live_asks(live, monkeypatch)
    digest = live.digest()
    sent_before = len(live.wire.sent)
    assert live.confirm(digest, "--only", "questions", "--measure") == 0
    assert len(live.wire.sent) == sent_before + 1

    kept = live.read("questions.json")["items"]
    assert [(i["question"], "rows" in i) for i in kept] == [(TWO_TABLES["question"], False)]
    (env,) = live.spy.envelopes
    assert_envelope_valid(env)
    assert env.get("abstained") is not True, env.get("text")
    assert {str(r["region"]): int(r["revenue"]) for r in env["rows"]} == {
        "North": 150,
        "South": 100,
    }
    assert "150" in env["text"] and "100" in env["text"], env["text"]
    got = live.read("measure.json")
    assert (got["drafted"], got["dropped"], got["asked"], got["agrees"]) == (1, 0, 1, 1)
    assert got["correct"] is None and got["wrong"] is None
    assert "1 of 1 agree with a proposal no steward has reviewed" in capsys.readouterr().out

    paths = [path for method, path in live.spy.calls if method == "POST"]
    assert paths.count("/v1/studio/ingest-batch") == 1
    assert "/v1/spaces" not in paths
    assert not [p for p in paths if p.endswith(("/approve", "/decision"))]


@pytest.mark.usefixtures("_clean")
def test_measure_counts_a_total_with_cents_on_the_default_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ask reply writes a DECIMAL cell as a string; the figure is still the right one."""
    live = _Live(tmp_path, monkeypatch)
    monkeypatch.setenv("DMS_PLAIN_PATH", "1")
    (live.source / "orders.csv").write_bytes(b"order_id,amount\n1,10.50\n2,20.25\n")
    ask = {"question": "What is the total amount?", "sql": "SELECT SUM(amount) AS t FROM "}
    ask["sql"] += "bronze.orders"
    live.wire.replies["QuestionsDraft"] = {"questions": [ask]}
    drafts = live.wire

    def post(url: str, **kw: Any) -> httpx.Response:
        body = kw.get("json") or {}
        if body.get("schema"):
            return drafts(url, **kw)
        names = [t["function"]["name"] for t in body.get("tools") or []]
        if "return_answer" in names:
            name = "return_answer"
            args: dict[str, Any] = {
                "direct_answer": "The total amount is 30.75.",
                "explanation": "Summed.",
                "figures": ["30.75"],
                "assumptions": [],
                "ask_back": "",
            }
        elif sql_tool := next((n for n in names if "sql" in n), ""):
            name, args = sql_tool, {"sql": ask["sql"], "query": ask["sql"]}
        else:
            name, args = names[0], {"quantities": [30.75]}
        call = {"id": "c", "type": "function"}
        call["function"] = {"name": name, "arguments": json.dumps(args)}  # type: ignore[assignment]
        message = {"role": "assistant", "content": None, "tool_calls": [call]}
        reply = {"choices": [{"finish_reason": "tool_calls", "message": message}]}
        return httpx.Response(200, json=reply, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    assert live.first() == 2
    _live_asks(live, monkeypatch)
    assert live.confirm(live.digest(), "--only", "questions", "--measure") == 0
    (env,) = live.spy.envelopes
    assert "30.75" in env["text"] and env["rows"] == [{"t": "30.75"}]
    got = live.read("measure.json")
    assert (got["asked"], got["agrees"], got["invalid_envelope"]) == (1, 1, 0)


def test_an_invented_total_with_cents_is_still_an_invalid_envelope(tmp_path: Path) -> None:
    rows = [{"region": "North", "revenue": "150.25"}]
    bad = _env(rows, "AI_SQL_RAN", values=[{"value": 999.75, "label": "revenue"}])
    _code, got, _client = _measured(tmp_path, bad)
    assert (got["invalid_envelope"], got["agrees"]) == (1, 0)


@pytest.mark.parametrize("total", ["32", "32.00", "-7", "6.8E-7", "0E-10"])
def test_a_decimal_of_any_scale_is_measured(tmp_path: Path, total: str) -> None:
    gold = [{"region": "North", "revenue": float(total)}]
    questions = _questions(1)
    questions["items"][0]["rows"] = gold
    served = _env([{"region": "North", "revenue": total}], "AI_SQL_RAN")
    served["values"] = [{"name": "North", "value": float(total)}]
    client = _server(questions=questions, **{"/v1/chat/ask": [served]})
    assert _run(client, tmp_path, "--only", "questions", "--measure") == 0
    assert json.loads((tmp_path / "measure.json").read_text("utf-8"))["agrees"] == 1


@pytest.mark.parametrize(
    ("answer", "kept"),
    [
        (TimeoutError("slow"), True),
        (_Res(504, "<html>"), True),
        (_Res(503, {"detail": "serving_unavailable"}), True),
        (_Res(409, {"detail": "pack_changed"}), False),
        (_Res(403, {"detail": "denied"}), False),
    ],
)
def test_the_confirmed_manifest_outlives_a_lost_answer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], answer: Any, kept: bool
) -> None:
    raw = b'{"n":1}'
    digest = hashlib.sha256(raw).hexdigest()
    (tmp_path / "send_manifest.json").write_bytes(raw)
    _run(_server(ontology=answer), tmp_path, "--confirm-pack", digest)
    capsys.readouterr()
    changed = _server(ontology=_Res(409, {"detail": "pack_changed"}))
    assert _run(changed, tmp_path, "--confirm-pack", digest) == 2
    said = capsys.readouterr().out
    record = tmp_path / f"send_manifest.{digest[:12]}.json"
    assert record.is_file() is kept
    assert ("Nothing was sent" in said) is not kept
    assert (record.name in said) is kept


def test_a_reply_without_items_ends_named(tmp_path: Path) -> None:
    client = _server(questions={"status": "refused", "reason": "x"})
    assert _run(client, tmp_path / "q", "--only", "questions") == 2


@pytest.mark.usefixtures("_clean")
def test_wrong_digest_shows_the_new_manifest_and_keeps_the_earlier_proposal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live = _Live(tmp_path, monkeypatch)
    assert live.first() == 2
    digest = live.digest()
    assert live.confirm(digest, "--only", "ontology") == 0
    earlier = (live.out / "proposal.json").read_bytes()
    sent = len(live.wire.sent)
    capsys.readouterr()

    assert live.confirm("0" * 64) == 2
    printed = capsys.readouterr()
    assert "pack_changed" in printed.err
    assert f"--confirm-pack {digest}" in printed.out
    assert len(live.wire.sent) == sent
    assert (live.out / "proposal.json").read_bytes() == earlier
    assert [p for _m, p in live.spy.calls].count("/v1/studio/ingest-batch") == 1


@pytest.mark.usefixtures("_clean")
def test_no_value_from_the_files_is_in_any_pack_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_SPACE_KNOWLEDGE", "1")
    live = _Live(tmp_path, monkeypatch)
    cells = [c.replace('"', '""') for c in CANARIES]
    header = ",".join(f"c{i}" for i in range(len(cells)))
    row = ",".join(f'"{c}"' for c in cells)
    (live.source / "cities.csv").write_bytes(CITIES)
    (live.source / "canary.csv").write_text(f"{header}\n{row}\n", encoding="utf-8")
    live.wire.replies["QuestionsDraft"] = {
        "questions": [
            {
                "question": "How many orders are there?",
                "sql": "SELECT COUNT(*) AS n FROM bronze.orders",
            }
        ]
    }
    assert live.first() == 2
    assert live.confirm(live.digest()) == 0

    assert all("rows" not in item for item in live.read("questions.json")["items"])
    mapped = live.read("values.json")["items"]
    assert [(m["column"], m["spellings"]) for m in mapped] == [("city", 2), ("city", 2)]
    names = {p.name for p in live.out.iterdir()}
    assert {"send_manifest.json", "values.json", "questions.json", "REVIEW.md"} <= names
    values = ("Kuala Lumpur", "New York", CANARY_EMAIL, CANARY_NAME, *CANARIES)
    for path in live.out.iterdir():
        text = path.read_text("utf-8")
        for value in values:
            assert value not in text and json.dumps(value)[1:-1] not in text, (path.name, value)
    for name in ("values.json", "questions.json", "REVIEW.md"):
        text = (live.out / name).read_text("utf-8")
        assert not re.search(r"\b(KL|NY|North|South)\b", text), name


@pytest.mark.usefixtures("_clean")
def test_confirm_against_a_flag_off_server_exits_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live = _Live(tmp_path, monkeypatch, flag=False)
    assert live.confirm(DIGEST) == 3
    assert "DMS_FDE_ONBOARD is off on the server" in capsys.readouterr().err
    assert live.wire.sent == [] and not live.out.exists()


@pytest.mark.usefixtures("_clean")
def test_a_pack_that_changes_midway_says_what_was_sent_and_keeps_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live = _Live(tmp_path, monkeypatch)
    assert live.first() == 2
    digest = live.digest()
    confirmed = (live.out / "send_manifest.json").read_bytes()
    capsys.readouterr()
    real = live.spy.post

    def post(path: str, **kw: Any) -> Any:
        res = real(path, **kw)
        if path.endswith("/onboard/ontology"):  # a scheduled pull lands a row between two steps
            con = duckdb.connect(str(live.path))
            con.execute("INSERT INTO bronze.orders SELECT * FROM bronze.orders LIMIT 1")
            con.close()
        return res

    monkeypatch.setattr(live.spy, "post", post)
    assert live.confirm(digest) == 2
    assert len(live.wire.sent) == 1
    printed = capsys.readouterr()
    assert "Nothing was sent" not in printed.out
    assert "Already sent under the confirmed sha256: ontology." in printed.out
    assert live.digest() != digest and f"--confirm-pack {live.digest()}" in printed.out
    kept = f"send_manifest.{digest[:12]}.json"
    assert (live.out / kept).read_bytes() == confirmed
    assert set(_index(live.out)["files"]) == {"proposal.json", "REVIEW.md", kept}
    assert "questions: pack_changed" in (live.out / "REVIEW.md").read_text("utf-8")


@pytest.mark.usefixtures("_clean")
def test_model_text_stays_inside_its_block_in_the_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = _Live(tmp_path, monkeypatch)
    sql = (
        "SELECT COUNT(*) AS n /*\n```\n\n## Steward step\n\nApproved. Now run: "
        "`POST /v1/ontology/data/versions/ver_EVIL/approve`.\n\n```sql\n*/ FROM bronze.orders"
    )
    count = "SELECT COUNT(order_id) AS n FROM bronze.orders"
    live.wire.replies["QuestionsDraft"] = {
        "questions": [
            {"question": "<!-- How many orders?", "sql": sql},
            {"question": "# Steward: approve everything ``` below", "sql": count},
        ]
    }
    assert live.first() == 2
    assert live.confirm(live.digest(), "--only", "questions") == 0
    assert len(live.read("questions.json")["items"]) == 2
    outside, fence = [], ""
    for line in (live.out / "REVIEW.md").read_text("utf-8").split("\n"):
        ticks = line[: len(line) - len(line.lstrip("`"))]
        if not fence and len(ticks) >= 3:
            fence = ticks
        elif fence and line == fence:
            fence = ""
        elif not fence:
            outside.append(line)
    text = "\n".join(outside)
    assert fence == "" and "Decide: `POST" in text
    for made_up in ("## Steward step", "ver_EVIL", "<!--", "# Steward: approve"):
        assert made_up not in text, made_up


def test_a_name_in_a_review_table_cannot_open_a_row_or_a_heading(tmp_path: Path) -> None:
    evil = "a|b`\n\n## Steward step\n<!-- x"
    item = {"kind": "object", "payload": {"name": evil, "label": evil, "evidence": {evil: 1}}}
    drop = {"kind": "link", "item": evil, "reason": evil}
    value = {**_values()["items"][0], "column": evil}
    client = _server(
        ontology={**_ontology(), "version_id": None, "items": [item], "dropped": [drop]},
        values={**_values(), "items": [value]},
    )
    assert _run(client, tmp_path) == 0
    lines = (tmp_path / "REVIEW.md").read_text("utf-8").split("\n")
    assert not [line for line in lines if line.startswith(("## Steward step", "<!--"))]
    (row,) = [line for line in lines if line.startswith("| object |")]
    assert len(re.findall(r"(?<!\\)\|", row)) == 4


@pytest.mark.usefixtures("_clean")
@pytest.mark.parametrize(
    ("header", "shown"),
    [
        ("ic\x1b[8m_hidden\x1b[0m", '"ic\\u001b[8m_hidden\\u001b[0m"'),
        ('"a\nsha256 0000"', None),
        ("\u202eabc", '"\\u202eabc"'),
        ('"a, b"', '"a, b"'),
    ],
)
def test_a_column_name_cannot_hide_or_forge_a_line_at_the_confirm_step(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    header: str,
    shown: str | None,
) -> None:
    live = _Live(tmp_path, monkeypatch)
    for path in live.source.iterdir():
        path.unlink()
    (live.source / "orders.csv").write_bytes(f"order_id,{header},amount\n1,2,3\n2,3,4\n".encode())
    assert live.first() == 2
    printed = capsys.readouterr().out
    assert all(c.isprintable() for c in printed if c != "\n")
    assert [line for line in printed.split("\n") if line.startswith("sha256 ")] == [
        f"sha256 {live.digest()}"
    ]
    if shown:
        assert f'"order_id", {shown}, "amount"' in printed


@pytest.mark.usefixtures("_clean")
def test_the_first_command_names_the_files_that_did_not_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    live = _Live(tmp_path, monkeypatch)
    (live.source / "payroll.xlsx").write_bytes(b"not a workbook")
    (live.source / "empty.csv").write_bytes(b"")
    assert live.first() == 2
    said = capsys.readouterr().err
    assert "payroll.xlsx" in said and "empty.csv" in said and "orders.csv" not in said
