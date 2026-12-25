"""MODEL-GATE-01: the gate passes a model that behaves, and fails three that do not.

The stand-in models sit behind the real ask path (``POST /v1/chat/ask``), so
what is judged is the envelope a customer would get.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "verify"))
import model_gate  # noqa: E402

MODEL = "claude-sonnet-5-6"
CASES = [("depots", "depot"), ("classes", "eq_class"), ("machines", "equipment")]


class _Stub:
    """A local model. ``kind`` is good, wrong, garbage or gone."""

    def __init__(self) -> None:
        self.kind = "good"
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                status, payload = outer.reply(body)
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reply(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.kind == "gone":
            return 404, {"error": {"type": "model_not_found"}}
        messages = body["messages"]
        asked = next(m["content"] for m in messages if m["role"] == "user")
        table = next((t for q, t in CASES if q in str(asked)), "depot")
        ran = any(m["role"] == "tool" for m in messages)
        if self.kind == "garbage":
            message: dict[str, Any] = {"role": "assistant", "content": "<sql>SELECT"}
        elif not body.get("tools"):
            message = {"role": "assistant", "content": "{}"}
        else:
            plus = " + 1" if self.kind == "wrong" else ""
            name, args = (
                ("return_answer", {"direct_answer": "There are {f1}."})
                if ran
                else ("run_sql", {"sql": f"SELECT COUNT(*){plus} AS n FROM sinar_erp.{table}"})
            )
            call = {"name": name, "arguments": json.dumps(args)}
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": f"c_{name}", "type": "function", "function": call}],
            }
        return 200, {"model": MODEL, "choices": [{"message": message}]}


@pytest.fixture()
def gate(rig: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:  # noqa: F811
    stub = _Stub()
    monkeypatch.setenv("DMS_LLM_DIRECT_HOPS", f"{stub.url}|{MODEL}")
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(tmp_path))
    envelopes: list[dict[str, Any]] = []

    def post(path: str, body: dict[str, Any]) -> tuple[int, Any]:
        res = rig.client.post(path, json=body)
        if path == "/v1/chat/ask" and res.status_code == 200:
            envelopes.append(res.json())
        return res.status_code, res.json()

    db = model_gate.invented_db(tmp_path)
    space = model_gate.bird_run.connect_space(post, "sinar_erp", db, "gate")
    want = {"depot": 0, "eq_class": 0, "equipment": 0}
    import sqlite3

    con = sqlite3.connect(db)
    for table in want:
        want[table] = con.execute(f"select count(*) from {table}").fetchone()[0]  # noqa: S608
    con.close()
    cases = [
        {
            "id": f"inv:{table}",
            "question": f"How many {word} are there?",
            "space_id": space,
            "judge": model_gate.invented_judge(
                "value", {"numbers": [want[table]], "labels": []}, []
            ),
        }
        for word, table in CASES
    ]

    def run(kind: str, name: str = MODEL) -> dict[str, Any]:
        stub.kind = kind
        envelopes.clear()
        out = tmp_path / f"run_{kind}_{len(list(tmp_path.glob('run_*')))}"
        result = model_gate.run_cases(post, cases, model=name, out=out)
        for env in envelopes:
            assert_envelope_valid(env)
        result["envelopes"] = list(envelopes)
        return result

    yield run
    stub.server.shutdown()
    stub.server.server_close()


def test_a_model_that_behaves_is_adopted(gate: Any, tmp_path: Path) -> None:
    base, again = gate("good"), gate("good")
    assert model_gate.counts(base)["right"] == 3
    for env in base["envelopes"]:
        assert env["rows"] and str(env["rows"][0]["n"]) in env["text"], env["text"]
    found = model_gate.verdict(base, again, min_cases=3)
    assert found["verdict"] == "ADOPT", found["why"]
    pin = tmp_path / "pin.json"
    model_gate.adopt(found, pin, by="test")
    assert json.loads(pin.read_text())["model"] == MODEL


@pytest.mark.parametrize(
    ("kind", "outcome", "reason"),
    [
        ("wrong", "wrong", "newly wrong"),
        ("garbage", "refused", "right fell"),
        ("gone", "no_answer", "got no answer"),
    ],
)
def test_a_bad_model_is_kept_out(
    gate: Any, tmp_path: Path, kind: str, outcome: str, reason: str
) -> None:
    base, bad = gate("good"), gate(kind)
    assert model_gate.counts(bad)[outcome] == 3, model_gate.counts(bad)
    if outcome != "wrong":
        assert all(not e["rows"] and e["abstained"] for e in bad["envelopes"])
    found = model_gate.verdict(base, bad, min_cases=3)
    assert found["verdict"] == "KEEP"
    assert any(reason in why for why in found["why"]), found["why"]
    with pytest.raises(RuntimeError):
        model_gate.adopt(found, tmp_path / "pin.json", by="test")
    assert not (tmp_path / "pin.json").exists()


def test_a_shim_that_answers_with_another_model_is_not_adopted(gate: Any) -> None:
    base = gate("good")
    other = gate("good", name="claude-haiku-5-5")
    found = model_gate.verdict(base, other, min_cases=3)
    assert found["verdict"] == "KEEP"
    assert any("another model answered" in why for why in found["why"])


def test_the_pack_is_fixed_and_holds_no_held_out_question() -> None:
    ids = [str(i) for i in range(500)]
    dev = model_gate.bird_run.split_ids(ids)
    picked = model_gate.pick(list(dev), model_gate.BIRD_N)
    assert picked == model_gate.pick(list(reversed(list(dev))), model_gate.BIRD_N)
    assert set(picked) <= dev and len(picked) == 30


def test_a_pinned_install_says_the_model_is_gone(
    gate: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = tmp_path / "model_pin.json"
    pin.write_text(json.dumps({"model": MODEL}), encoding="utf-8")
    monkeypatch.setenv("DMS_MODEL_PIN_FILE", str(pin))
    gone = gate("gone")
    for env in gone["envelopes"]:
        assert env["abstained"] is True and not env["rows"]
        assert "no longer available" in env["text"], env["text"]
        assert "model_error: model_gone" in env["assumptions"]


SONNET = "claude-sonnet-5-6"


def _result(model: str, outs: list[str], served: Any = None, run: str = "") -> dict[str, Any]:
    ids = [f"q{i}" for i in range(len(outs))]
    cases = {
        i: {
            "outcome": o,
            "served": model if served is None else served(n),
            "model_calls": 1,
            "seconds": 1.0,
        }
        for n, (i, o) in enumerate(zip(ids, outs, strict=True))
    }
    return {
        "candidate": model,
        "run_id": run or f"run-{model}-{id(cases)}",
        "pack": model_gate.pack_id(ids),
        "cases": cases,
    }


_OUTS = ["right"] * 29 + ["wrong"] * 4 + ["refused"] * 27


@pytest.mark.parametrize("name", ["claude", "sonnet", "claude-sonnet-5", "zzz-1"])
def test_part_of_a_model_id_is_not_the_model(name: str) -> None:
    base = _result(SONNET, _OUTS)
    found = model_gate.verdict(base, _result(name, _OUTS, lambda n: SONNET))
    assert found["verdict"] == "KEEP"
    assert any("another model answered" in why for why in found["why"])


@pytest.mark.parametrize(
    ("base", "cand", "reason"),
    [
        (_result("a", ["right"]), _result("b", ["right"]), "not enough"),
        (
            _result("a", _OUTS),
            _result("b", _OUTS, lambda n: "b" if n == 0 else ""),
            "did not name",
        ),
        (
            _result("a", ["no_answer"] * 60, lambda n: ""),
            _result("b", ["refused"] * 60),
            "baseline",
        ),
    ],
    ids=["one_question", "one_named_of_sixty", "dead_baseline"],
)
def test_too_little_evidence_is_not_a_pass(
    base: dict[str, Any], cand: dict[str, Any], reason: str
) -> None:
    found = model_gate.verdict(base, cand)
    assert found["verdict"] == "KEEP"
    assert any(reason in why for why in found["why"]), found["why"]


def test_a_run_compared_with_itself_is_not_a_pass() -> None:
    one = _result("b", ["wrong"] * 60)
    found = model_gate.verdict(one, json.loads(json.dumps(one)))
    assert found["verdict"] == "KEEP"
    assert any("same run" in why for why in found["why"]), found["why"]


def test_a_new_wrong_blocks_until_a_person_says_why(tmp_path: Path) -> None:
    base = _result(SONNET, _OUTS)
    moved = ["right"] * 29 + ["refused"] * 4 + ["wrong"] * 4 + ["refused"] * 23
    cand = _result("new-1", moved)
    found = model_gate.verdict(base, cand)
    assert found["verdict"] == "KEEP" and found["newly_wrong"] == ["q33", "q34", "q35", "q36"]
    pin = tmp_path / "pin.json"
    with pytest.raises(RuntimeError):
        model_gate.adopt(found, pin, by="test")
    model_gate.adopt(found, pin, by="test", accept_wrong="gold is out of date")
    last = json.loads(pin.read_text())["history"][-1]
    assert last["accepted_wrong"] == found["newly_wrong"] and last["reason"]


def test_a_reason_does_not_override_anything_else(tmp_path: Path) -> None:
    found = model_gate.verdict(_result("a", ["right"]), _result("b", ["wrong"]))
    with pytest.raises(RuntimeError):
        model_gate.adopt(found, tmp_path / "pin.json", by="t", accept_wrong="because")


def test_a_question_no_model_saw_needs_no_model_name() -> None:
    base = _result("a", _OUTS, lambda n: "a" if n < 50 else "")
    cand = _result("b", _OUTS, lambda n: "b" if n < 50 else "")
    for result in (base, cand):
        for n, case in enumerate(result["cases"].values()):
            case["model_calls"] = 1 if n < 50 else 0
    assert model_gate.verdict(base, cand)["verdict"] == "ADOPT"


def test_an_answer_from_the_stand_in_says_so(
    gate: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = tmp_path / "model_pin.json"
    old = "claude-sonnet-5-5"
    pin.write_text(json.dumps({"model": old, "last_good": MODEL}), encoding="utf-8")
    monkeypatch.setenv("DMS_MODEL_PIN_FILE", str(pin))
    served = gate("good")
    for env in served["envelopes"]:
        assert env["rows"] and str(env["rows"][0]["n"]) in env["text"]
        assert f"model_fallback: {old} -> {MODEL}" in env["assumptions"]


def test_a_file_the_gate_did_not_write_is_not_a_pass() -> None:
    base, cand = _result("a", _OUTS), _result("b", _OUTS)
    del base["run_id"]
    found = model_gate.verdict(base, cand)
    assert found["verdict"] == "KEEP" and any("no run id" in w for w in found["why"])


def test_the_baseline_must_be_the_pinned_model(tmp_path: Path) -> None:
    pin = tmp_path / "pin.json"
    pin.write_text(json.dumps({"model": "pinned-good"}), encoding="utf-8")
    weak, cand = _result("weak-old", _OUTS), _result("cand-poor", _OUTS)
    found = model_gate.verdict(weak, cand, pinned="pinned-good")
    assert found["verdict"] == "KEEP" and not found["overridable"]
    assert any("pinned model" in why for why in found["why"]), found["why"]
    # ``adopt`` checks it again, for a verdict made without the pin.
    with pytest.raises(RuntimeError, match="pinned model"):
        model_gate.adopt(model_gate.verdict(weak, cand), pin, by="x")
    assert json.loads(pin.read_text()) == {"model": "pinned-good"}


def test_adopt_from_the_command_line_refuses_another_baseline(tmp_path: Path) -> None:
    pin = tmp_path / "pin.json"
    pin.write_text(json.dumps({"model": "pinned-good"}), encoding="utf-8")
    for name, result in (("base", _result("weak-old", _OUTS)), ("cand", _result("new", _OUTS))):
        (tmp_path / f"{name}.json").write_text(json.dumps(result), encoding="utf-8")
    argv = ["adopt", "--baseline", str(tmp_path / "base.json")]
    argv += ["--candidate", str(tmp_path / "cand.json"), "--pin-file", str(pin), "--by", "x"]
    assert model_gate.main(argv) == 1
    assert json.loads(pin.read_text()) == {"model": "pinned-good"}


def test_all_refused_against_all_refused_measures_nothing() -> None:
    nothing = ["refused"] * 60
    found = model_gate.verdict(_result("a", nothing), _result("b", nothing))
    assert found["verdict"] == "KEEP" and not found["overridable"]
    assert any("nothing was measured" in why for why in found["why"]), found["why"]
