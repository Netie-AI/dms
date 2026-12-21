"""K8 inspect and K5 accuracy kits, and kit.py handing engagement verbs to them.

No network: /health bodies and ask envelopes are fed through the kits' seams or a
patched ``httpx``. The held-out pack here is synthetic and says nothing about any
real pack.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
FDE = ROOT / "scripts" / "fde"
sys.path.insert(0, str(FDE))

import kit  # noqa: E402
from kits import accuracy, inspection  # noqa: E402

TOKEN = "planted-dms-token-5e1b"
SECRET_Q = "planted question text 7c2d"

HEALTHY: dict[str, Any] = {
    "status": "ok",
    "version": "0.1.0",
    "contract": "1.12.0",
    "demo_fallback": False,
    "backend": "postgres",
    "database_configured": True,
    "database": {"url_set": True},
    "dependencies": {
        "cortex": {"ok": True, "contract_routes": True, "jwks_refresh": {"ok": True}},
        "openvault": {"ok": True, "trust": {"jwks_ok": True, "key_count": 2}},
    },
}


class _Ctx:
    def __init__(self, engagement_dir: Path, engagement: dict[str, Any] | None = None) -> None:
        self.engagement_dir = engagement_dir
        if engagement is not None:
            self.engagement = engagement


def _rows(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in doc["checks"]}


def _body(**changes: Any) -> dict[str, Any]:
    body = json.loads(json.dumps(HEALTHY))
    for path, value in changes.items():
        node = body
        keys = path.split("__")
        for key in keys[:-1]:
            node = node[key]
        node[keys[-1]] = value
    return body


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DMS_API_BASE", "DMS_API_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_FDE_KIT", "1")


# --------------------------------------------------------------------------- inspect


def test_healthy_install_passes_all_six(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_API_BASE", "http://dms.test/")
    seen: list[str] = []

    def get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, Any]:
        seen.append(url)
        return 200, HEALTHY

    doc = inspection.run(_Ctx(tmp_path, {"name": "acme"}), get=get)
    assert seen == ["http://dms.test/health"]
    assert [c["id"] for c in doc["checks"]] == [cid for cid, _t, _s in inspection.CATALOGUE]
    assert {c["status"] for c in doc["checks"]} == {"PASS"}
    assert doc["status"] == "PASS"


@pytest.mark.parametrize(
    ("changes", "failed"),
    [
        ({"backend": "memory", "database_configured": False}, "K8.02"),
        ({"dependencies__cortex__ok": False}, "K8.03"),
        ({"contract": "2.0.0"}, "K8.04"),
        ({"contract": "1.1.9"}, "K8.04"),
        ({"contract": None}, "K8.04"),
        ({"dependencies__openvault__trust__key_count": 0}, "K8.05"),
        ({"dependencies__openvault__ok": False}, "K8.05"),
        ({"demo_fallback": True}, "K8.06"),
        ({"demo_fallback": None}, "K8.06"),
    ],
)
def test_each_install_fault_fails_its_own_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any], failed: str
) -> None:
    monkeypatch.setenv("DMS_API_BASE", "http://dms.test")
    doc = inspection.run(_Ctx(tmp_path, {}), get=lambda *_a: (200, _body(**changes)))
    rows = _rows(doc)
    assert rows[failed]["status"] == "FAIL"
    assert rows[failed]["fix"]
    others = {cid for cid in rows if cid != failed}
    assert {rows[cid]["status"] for cid in others} == {"PASS"}
    assert doc["status"] == "FAIL"


def test_no_health_answer_fails_first_and_skips_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_API_BASE", "http://dms.test")
    doc = inspection.run(_Ctx(tmp_path, {}), get=lambda *_a: (0, {"error": "ConnectError"}))
    rows = _rows(doc)
    assert rows["K8.01"]["status"] == "FAIL"
    assert rows["K8.01"]["evidence"] == {"status_code": 0, "error": "ConnectError"}
    assert {rows[c]["status"] for c in rows if c != "K8.01"} == {"SKIPPED"}
    assert doc["status"] == "FAIL"


def test_unset_url_is_skipped_not_pass(tmp_path: Path) -> None:
    doc = inspection.run(_Ctx(tmp_path, {}), get=lambda *_a: pytest.fail("no call"))
    assert doc["status"] == "SKIPPED"
    assert {c["status"] for c in doc["checks"]} == {"SKIPPED"}


def test_inspect_main_keeps_the_token_out_of_the_run_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    eng = tmp_path / "acme"
    eng.mkdir()
    (eng / "engagement.yaml").write_text("name: acme\ntenant_id: acme\n", encoding="utf-8")
    monkeypatch.setenv("DMS_API_BASE", "http://dms.test")
    monkeypatch.setenv("DMS_API_TOKEN", TOKEN)
    sent: list[dict[str, str]] = []

    class _Resp:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return _body(demo_fallback=True, version=TOKEN)

    def fake_get(url: str, headers: dict[str, str], timeout: float) -> _Resp:
        sent.append(headers)
        return _Resp()

    monkeypatch.setattr(httpx, "get", fake_get)
    assert inspection.main(["--engagement", str(eng)]) == 1
    assert sent == [{"Authorization": f"Bearer {TOKEN}"}]
    run = next((eng / "runs").glob("*-inspect"))
    doc = json.loads((run / "report.json").read_text(encoding="utf-8"))
    assert _rows(doc)["K8.06"]["status"] == "FAIL"
    for path in run.rglob("*"):
        if path.is_file():
            assert TOKEN not in path.read_text(encoding="utf-8")


def test_no_kit_module_shadows_the_standard_library() -> None:
    names = {p.stem for p in (FDE / "kits").glob("*.py")}
    assert not names & set(sys.stdlib_module_names)


def test_inspection_runs_as_a_script(tmp_path: Path) -> None:
    eng = tmp_path / "acme"
    eng.mkdir()
    (eng / "engagement.yaml").write_text("name: acme\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in {"DMS_API_BASE", "DMS_API_TOKEN"}}
    env["DMS_FDE_KIT"] = "1"
    out = subprocess.run(
        [sys.executable, str(FDE / "kits" / "inspection.py"), "--engagement", str(eng)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(FDE / "kits"),
        timeout=120,
    )
    assert out.returncode == 1, out.stderr[-2000:]
    assert "[SKIPPED]" in out.stdout


# --------------------------------------------------------------------------- accuracy


def _pack(eng: Path, *, gold_for_b: bool = True) -> dict[str, Any]:
    pack = eng / "heldout"
    pack.mkdir(parents=True, exist_ok=True)
    (pack / "questions.yaml").write_text(
        "questions:\n"
        f"  - id: qa\n    question: {SECRET_Q} a\n"
        f"  - id: qb\n    question: {SECRET_Q} b\n    ordered: true\n"
        f"  - id: qc\n    question: {SECRET_Q} c\n    expect: clarify\n",
        encoding="utf-8",
    )
    gold = {"qa": {"rows": [["north", 10.0]]}}
    if gold_for_b:
        gold["qb"] = {"rows": [[1], [2]]}
    (pack / "answers.json").write_text(json.dumps(gold), encoding="utf-8")
    return {
        "name": "acme",
        "accuracy": {
            "questions": "heldout/questions.yaml",
            "answers": "heldout/answers.json",
            "space_id": "space-1",
        },
    }


def _env(rows: list[list[Any]] | None, badge: str = "L2_VALIDATED", **extra: Any) -> dict[str, Any]:
    """A wire envelope from the product builder, so ``assert_envelope_valid`` holds."""
    from dms_executor.envelope import build_answer_envelope

    as_of = "2026-12-01T00:00:00Z"
    if badge == "ABSTAIN":
        extra.pop("abstained", None)
        env = build_answer_envelope(
            answer_id="a0", text="Cannot answer.", badge="ABSTAIN", abstained=True, as_of=as_of
        )
    else:
        cells = [{f"c{i}": v for i, v in enumerate(r)} for r in rows or []]
        env = build_answer_envelope(
            answer_id="a1",
            text=f"Found {len(cells)} row(s).",
            badge=badge,
            sql_used="SELECT 1",
            audit_id="aud1",
            rows=cells,
            values=[
                {"label": k, "value": v}
                for k, v in (cells[0] if cells else {}).items()
                if isinstance(v, (int, float))
            ]
            or [{"label": "c0", "value": cells[0]["c0"] if cells else 0}],
            as_of=as_of,
        )
    env.update(extra)
    return env


def _poster(answers: dict[str, tuple[int, dict[str, Any]]]) -> Any:
    def post(url: str, body: dict[str, Any], headers: dict[str, str], timeout: float):
        assert url == "http://dms.test/v1/chat/ask"
        assert body["space_id"] == "space-1"
        return answers[body["question"].rsplit(" ", 1)[-1]]

    return post


def test_correct_pack_passes_and_counts_wrong_as_an_integer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_API_BASE", "http://dms.test")
    data = _pack(tmp_path)
    post = _poster(
        {
            "a": (200, _env([["north", 10.004]])),
            "b": (200, _env([[1], [2]])),
            "c": (200, _env([], badge="ABSTAIN", abstained=True)),
        }
    )
    doc = accuracy.run(_Ctx(tmp_path, data), post=post)
    assert doc["status"] == "PASS"
    m = doc["metrics"]
    assert (m["questions"], m["correct"], m["wrong"], m["abstain"], m["error"]) == (3, 2, 0, 1, 0)
    assert type(m["wrong"]) is int
    assert doc["cost"]["source"] == accuracy.UNMEASURED


def test_confident_wrong_rows_demo_fallback_and_confident_clarify_are_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_API_BASE", "http://dms.test")
    data = _pack(tmp_path)
    post = _poster(
        {
            "a": (200, _env([["north", 11.0]])),
            "b": (200, _env([[1], [2]], demo_fallback_used=True)),
            "c": (200, _env([["x"]])),
        }
    )
    doc = accuracy.run(_Ctx(tmp_path, data), post=post)
    assert doc["metrics"]["wrong"] == 3
    assert _rows(doc)["K5.03"]["status"] == "FAIL"
    assert doc["status"] == "FAIL"
    reasons = {c["id"]: c["reason"] for c in doc["metrics"]["cases"]}
    assert reasons == {
        "qa": "rows_mismatch:1/1",
        "qb": "demo_fallback_used",
        "qc": "confident_on_clarify",
    }


def test_max_wrong_allows_the_stated_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_API_BASE", "http://dms.test")
    data = _pack(tmp_path)
    data["accuracy"]["max_wrong"] = 1
    post = _poster(
        {
            "a": (200, _env([["south", 10.0]])),
            "b": (200, _env([[1], [2]])),
            "c": (200, _env([], badge="ABSTAIN")),
        }
    )
    doc = accuracy.run(_Ctx(tmp_path, data), post=post)
    assert doc["metrics"]["wrong"] == 1
    assert _rows(doc)["K5.03"]["status"] == "PASS"


def test_server_error_without_envelope_fails_k5_02(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_API_BASE", "http://dms.test")
    data = _pack(tmp_path)
    post = _poster(
        {
            "a": (500, {}),
            "b": (0, {"error": "ReadTimeout"}),
            "c": (200, _env([], badge="ABSTAIN")),
        }
    )
    doc = accuracy.run(_Ctx(tmp_path, data), post=post)
    assert doc["metrics"]["error"] == 2
    assert _rows(doc)["K5.02"]["status"] == "FAIL"
    assert doc["status"] == "FAIL"


def test_answerable_question_without_gold_fails_before_any_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_API_BASE", "http://dms.test")
    data = _pack(tmp_path, gold_for_b=False)
    doc = accuracy.run(_Ctx(tmp_path, data), post=lambda *_a: pytest.fail("asked"))
    row = _rows(doc)["K5.01"]
    assert row["status"] == "FAIL"
    assert row["evidence"]["problems"] == ["answerable_without_gold"]


def test_unset_pack_or_url_is_skipped_not_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = accuracy.run(_Ctx(tmp_path, {"name": "acme"}), post=lambda *_a: pytest.fail("asked"))
    assert doc["status"] == "SKIPPED"
    data = _pack(tmp_path)
    doc = accuracy.run(_Ctx(tmp_path, data), post=lambda *_a: pytest.fail("asked"))
    assert doc["status"] == "SKIPPED"
    assert _rows(doc)["K5.02"]["evidence"]["reason"] == "DMS_API_BASE unset"


def test_split_overrides_the_pack_and_an_unknown_split_is_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _pack(tmp_path)
    data["accuracy"]["splits"] = {"dev": {"space_id": "space-dev"}}
    assert accuracy.section_for(data, "dev")["space_id"] == "space-dev"
    assert accuracy.section_for(data)["space_id"] == "space-1"
    with pytest.raises(accuracy.ConfigError):
        accuracy.section_for(data, "nope")
    eng = tmp_path
    (eng / "engagement.yaml").write_text(json.dumps(data), encoding="utf-8")
    assert accuracy.main(["--engagement", str(eng), "--split", "nope"]) == 2
    assert not (eng / "runs").exists()


def test_accuracy_main_writes_ids_not_question_text_or_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    eng = tmp_path / "acme"
    data = _pack(eng)
    (eng / "engagement.yaml").write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("DMS_API_BASE", "http://dms.test")
    monkeypatch.setenv("DMS_API_TOKEN", TOKEN)

    class _Resp:
        status_code = 200
        headers = {"content-type": "application/json"}

        def __init__(self, body: dict[str, Any]) -> None:
            self._body = body

        def json(self) -> dict[str, Any]:
            return self._body

    def fake_post(url: str, json: dict[str, Any], headers: dict[str, str], timeout: float):
        assert headers == {"Authorization": f"Bearer {TOKEN}"}
        tag = json["question"].rsplit(" ", 1)[-1]
        return _Resp(
            {"a": _env([["north", 10.0]], sql=SECRET_Q), "b": _env([[1], [2]])}.get(
                tag, _env([], badge="ABSTAIN")
            )
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    assert accuracy.main(["--engagement", str(eng)]) == 0
    run = next((eng / "runs").glob("*-accuracy"))
    for path in run.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert SECRET_Q not in text
            assert TOKEN not in text
    doc = json.loads((run / "report.json").read_text(encoding="utf-8"))
    assert doc["kit"] == "accuracy" and doc["metrics"]["wrong"] == 0


# --------------------------------------------------------------------------- kit.py


def test_list_shows_engagement_kits_as_registered(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DMS_FDE_KIT", raising=False)
    assert kit.main(["list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    for verb in kit.ENGAGEMENT_VERBS:
        rows = [line for line in lines if line.split()[1:2] == [verb]]
        assert rows, verb
        assert not any("not registered" in line for line in rows), verb
    assert any("K8.01" in line for line in lines)
    assert any("K5.03" in line for line in lines)
    for verb in ("govern", "collect", "accept", "pitch"):
        assert any(line.split()[1:2] == [verb] and "not registered" in line for line in lines)


def test_kit_hands_inspect_to_its_module(tmp_path: Path) -> None:
    eng = tmp_path / "acme"
    assert kit.main(["init", "--engagement", str(eng)]) == 0
    assert kit.main(["inspect", "--engagement", str(eng)]) == 1
    run = next((eng / "runs").glob("*-inspect"))
    doc = json.loads((run / "report.json").read_text(encoding="utf-8"))
    assert doc["kit"] == "inspect"
    assert doc["status"] == "SKIPPED"
    assert _rows(doc)["K8.01"]["evidence"]["reason"] == "DMS_API_BASE unset"


def test_kit_refuses_options_a_module_cannot_take(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    eng = tmp_path / "acme"
    assert kit.main(["init", "--engagement", str(eng)]) == 0
    assert kit.main(["upgrade", "--engagement", str(eng)]) == 2
    assert kit.main(["scan", "--engagement", str(eng), "--only", "K4.01"]) == 2
    err = capsys.readouterr().err
    assert "upgrade needs --phase" in err
    assert "scan needs no --only" in err
    assert not (eng / "runs").exists()


def test_k5_grader_is_eval_pack_and_catches_a_figure_invented_in_the_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Right rows, but the rendered text states a figure the rows do not hold: WRONG."""
    import eval_pack

    monkeypatch.setenv("DMS_API_BASE", "http://dms.test")
    data = _pack(tmp_path)
    invented = _env([["north", 10.0]])
    invented["text"] = "North sold RM 1,250.75 in total."
    post = _poster(
        {
            "a": (200, invented),
            "b": (200, _env([[1], [2]])),
            "c": (200, _env([], badge="ABSTAIN")),
        }
    )
    doc = accuracy.run(_Ctx(tmp_path, data), post=post)
    reasons = {c["id"]: (c["verdict"], c["reason"]) for c in doc["metrics"]["cases"]}
    assert reasons["qa"] == ("WRONG", "envelope:E4")
    assert reasons["qb"] == ("CORRECT", "")
    assert doc["metrics"]["wrong"] == 1
    assert _rows(doc)["K5.03"]["status"] == "FAIL"
    assert accuracy._grader() is eval_pack


def test_k5_a_tie_at_the_limit_and_an_alt_reading_are_correct_not_wrong() -> None:
    import eval_pack

    q = {"id": "top2", "expect": "answer"}
    tied = {
        "rows": [["a", 9], ["b", 5], ["c", 5]],
        "ordered": True,
        "tie_expanded": True,
        "limit_n": 2,
        "head_count": 1,
    }
    assert eval_pack.grade_envelope(q, _env([["a", 9], ["c", 5]]), tied) == ("CORRECT", "")
    assert eval_pack.grade_envelope(q, _env([["b", 5], ["c", 5]]), tied)[0] == "WRONG"
    alt = {"rows": [[10.0]], "alt": [{"rows": [[12.5]]}]}
    assert eval_pack.grade_envelope({"id": "x"}, _env([[12.5]]), alt) == ("CORRECT", "correct_alt")
