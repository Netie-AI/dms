"""FOREIGN-ARMED-01: the armed FDE runner writes grade52's artifacts, offline.

The product app runs in process on its own ``CortexClient`` and OpenVault mint,
against the loopback fakes of ``test_grade52_armed`` (a fake model, a fake Cortex
that executes on the landed warehouse, a fake OpenVault). Nothing leaves the box.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "verify"))

import ablate  # noqa: E402
import fde_scenarios as fs  # noqa: E402
import foreign_armed as fa  # noqa: E402
import gate_cost  # noqa: E402
import grade52  # noqa: E402
from test_grade52_armed import (  # noqa: E402, F401
    _CORTEX_SHA,
    _arm,
    _armed_env,
    _cortex,
    _openvault,
    stack,
)

_SHA = "a" * 40
Q_OK = "How many leave requests are there in total?"
Q_WRONG = "How many employees are there in total?"
Q_REFUSE = "How many people work in the Legal department?"
Q_CLARIFY = "Who are our top performers?"
# What the fake model writes. The wrong one counts departments, not employees.
MODEL = {
    Q_OK: "SELECT COUNT(*) AS n FROM bronze.main_leave_requests",
    Q_WRONG: "SELECT COUNT(*) AS n FROM bronze.main_departments",
}


def _pack() -> dict[str, tuple[list[dict[str, Any]], dict[str, Any]]]:
    ds = fs.scenarios.build("hr")
    leave, emps = len(ds.table("leave_requests").rows), len(ds.table("employees").rows)
    qs = [
        {"id": "t_ok", "question": Q_OK, "expect": "answer"},
        {"id": "t_wrong", "question": Q_WRONG, "expect": "answer"},
        {"id": "t_refuse", "question": Q_REFUSE, "expect": "refuse"},
        {"id": "t_clarify", "question": Q_CLARIFY, "expect": "clarify"},
    ]
    return {"hr": (qs, {"t_ok": {"rows": [[leave]]}, "t_wrong": {"rows": [[emps]]}})}


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_armed_run_writes_grade52_artifacts_the_summarizers_read(
    stack: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    land = tmp_path / "landed"
    real_land = fa.land_fde
    monkeypatch.setattr(fa, "land_fde", lambda companies, _work: real_land(companies, land))
    monkeypatch.setattr(grade52, "product_sha", lambda: _SHA)
    cortex = _cortex(land / "warehouse.duckdb", model=MODEL.get)
    vault = _openvault()
    try:
        _arm(monkeypatch, cortex, vault)
        ns = argparse.Namespace(all_flags=False, timeout=60.0)
        rc = fa.run_fde(["hr"], ns, packs=_pack())
    finally:
        cortex.close()
        vault.close()
    assert rc == fa.EXIT_WRONG  # a wrong figure was served

    art = tmp_path / "runner" / "grade52"
    ds = fs.scenarios.build("hr")
    leave = len(ds.table("leave_requests").rows)

    # The capture: header, then {id, env, served, timings?} per question.
    head, *recs = _lines(art / "grade52.armed.jsonl")
    assert head["mode"] == "armed" and head["pack"] == "fde"
    assert head["dms_sha"] == _SHA and head["cortex_sha"] == _CORTEX_SHA
    assert head["n_captured"] == len(recs) == 4
    by_id = {r["id"]: r for r in recs}
    assert list(by_id) == ["t_ok", "t_wrong", "t_refuse", "t_clarify"]
    assert all({"id", "env", "served"} <= set(r) for r in recs)

    # Rule 10: what the customer reads. The right figure is in the rows and the text.
    ok = by_id["t_ok"]["env"]
    assert ok["rows"] == [{"n": leave}] and ok["abstained"] is False
    assert str(leave) in str(ok["text"])
    wrong = by_id["t_wrong"]["env"]
    assert wrong["rows"] == [{"n": len(ds.table("departments").rows)}]
    assert wrong["rows"] != [{"n": len(ds.table("employees").rows)}]
    refused = by_id["t_refuse"]["env"]
    assert refused["rows"] == [] and "I cannot certify" in str(refused["text"])
    assert isinstance(refused["reconfirm"], dict) and "suggested_question" in refused["reconfirm"]

    # The progress stream holds the same answered cases, written as they finished.
    streamed = _lines(art / fa.PROGRESS)
    assert [x["kind"] for x in streamed] == ["case"] * 4
    assert [x["id"] for x in streamed] == list(by_id)
    assert streamed[0]["record"]["env"]["text"] == ok["text"]
    assert streamed[0]["record"]["env"]["rows"] == [{"n": leave}]

    # The report: grade52's keys, buckets and counts.
    report = json.loads((art / "grade52.json").read_text(encoding="utf-8"))
    for key in (
        "dms_sha",
        "cortex_sha",
        "n",
        "correct",
        "wrong",
        "refusal_wrong",
        "reconfirm",
        "clarify",
        "abstain",
        "split",
        "cases",
        "pack",
    ):
        assert key in report, key
    assert (report["n"], report["correct"], report["wrong"], report["refusal_wrong"]) == (
        4,
        1,
        1,
        0,
    )
    assert (report["reconfirm"], report["clarify"], report["abstain"]) == (2, 0, 0)
    assert report["split"] == {"ai": 2, "rule": 0, "unattributed": 0, "abstain": 2}
    assert sum(report["split"].values()) == report["n"]
    buckets = {c["id"]: c["bucket"] for c in report["cases"]}
    assert buckets == {
        "t_ok": "CORRECT",
        "t_wrong": "WRONG",
        "t_refuse": "RECONFIRM",
        "t_clarify": "RECONFIRM",
    }
    codes = {c["id"]: c["abstain_code"] for c in report["cases"]}
    assert codes["t_ok"] is None
    assert codes["t_refuse"] == ablate._reason_code(refused) == "insights_no_sql_no_ranking"

    # gate_cost.join and ablate.summarize take the artifacts unchanged.
    raw = [{"id": i, "bucket": gate_cost.RAW_CORRECT} for i in ("t_ok", "t_wrong")]
    capture = gate_cost._capture_by_id(art / "grade52.armed.jsonl")
    joined = gate_cost.join(raw, report, capture)
    assert (joined["raw_correct"], joined["dms_correct"], joined["both_correct"]) == (2, 1, 1)
    assert [r["id"] for r in joined["rows"]] == ["t_wrong"]
    row = ablate.summarize(tmp_path / "runner")
    assert row["graded"] is True and row["dms_sha"] == _SHA
    assert (row["n"], row["correct"], row["wrong"], row["reconfirm"]) == (4, 1, 1, 2)
    assert row["split"] == report["split"]
    assert row["by_code"] == {"insights_no_sql_no_ranking": 2}


def test_missing_armed_config_exits_2_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path / "runner"))
    monkeypatch.setattr(fs, "load_dataset", lambda *a, **k: pytest.fail("landed without config"))
    assert fa.main(["--pack", "fde", "--companies", "hr"]) == fa.EXIT_CONFIG == 2
    assert "REFUSED cortex_base_url_unset" in capsys.readouterr().out
    assert not (tmp_path / "runner").exists()


def test_pack_is_an_enum_of_fde_only() -> None:
    with pytest.raises(SystemExit) as exc:
        fa.main(["--pack", "bird"])
    assert exc.value.code == 2


def _env(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"badge": "L2_VALIDATED", "rows": [], "abstained": False}
    base.update(kw)
    return base


@pytest.mark.parametrize(
    ("expect", "verdict", "env", "bucket"),
    [
        # answerable
        ("answer", "CORRECT", _env(rows=[{"n": 5}], text="Found 1 row(s).\nn: 5"), "CORRECT"),
        ("answer", "WRONG", _env(rows=[{"n": 6}], text="Found 1 row(s).\nn: 6"), "WRONG"),
        ("answer", "ABSTAIN", _env(badge="ABSTAIN", abstained=True, text="Not found."), "ABSTAIN"),
        (
            "answer",
            "RECONFIRM",
            _env(badge="ABSTAIN", abstained=True, reconfirm={"suggested_question": "x"}),
            "RECONFIRM",
        ),
        # clarify / refuse
        (
            "refuse",
            "ABSTAIN",
            _env(badge="ABSTAIN", abstained=True, text="Not found."),
            "REFUSAL_OK",
        ),
        (
            "clarify",
            "ABSTAIN",
            _env(badge="ABSTAIN", abstained=True, route="needs_clarification"),
            "CLARIFY",
        ),
        ("refuse", "WRONG", _env(rows=[{"n": 0}], text="Found 1 row(s).\nn: 0"), "REFUSAL_WRONG"),
        ("clarify", "WRONG", _env(rows=[{"n": 3}], text="Found 1 row(s).\nn: 3"), "REFUSAL_WRONG"),
    ],
)
def test_bucket_table(expect: str, verdict: str, env: dict[str, Any], bucket: str) -> None:
    got = fa.bucket_for(expect, verdict, env)
    assert got == bucket
    # Rule 10: the bucket agrees with what the envelope shows the customer.
    served = bool(env["rows"]) and not env["abstained"]
    assert served == (bucket in {"CORRECT", "WRONG", "REFUSAL_WRONG"})
    if served:
        assert str(env["rows"][0]["n"]) in env["text"]


def test_by_company_counts_served_wrong_and_askback_per_company() -> None:
    cases = [
        {"company": "hr", "bucket": "CORRECT"},
        {"company": "hr", "bucket": "WRONG"},
        {"company": "hr", "bucket": "RECONFIRM"},
        {"company": "hr", "bucket": "REFUSAL_OK"},
        {"company": "retail", "bucket": "REFUSAL_WRONG"},
        {"company": "retail", "bucket": "CLARIFY"},
        {"company": "retail", "bucket": "ABSTAIN"},
    ]
    assert fa.by_company(cases) == {
        "hr": {"n": 4, "served": 2, "correct": 1, "wrong": 1, "askback": 1, "abstain": 1},
        "retail": {"n": 3, "served": 1, "correct": 0, "wrong": 1, "askback": 1, "abstain": 1},
    }


class _FakeOnto:
    """POST /v1/ontology/data/propose then /versions/{id}/approve, as the app answers."""

    def __init__(self, drafts: dict[str, dict[str, Any]]) -> None:
        self.drafts = drafts
        self.calls: list[tuple[str, Any]] = []

    def post(self, url: str, params: dict[str, str] | None = None) -> Any:
        self.calls.append((url, params))

        class _R:
            def __init__(self, code: int, body: dict[str, Any]) -> None:
                self.status_code, self._b = code, body

            def json(self) -> dict[str, Any]:
                return self._b

        if url.endswith("/propose"):
            return _R(200, self.drafts[params["space_id"]])
        vid = url.split("/versions/")[1].split("/")[0]
        return _R(200, {"version_id": vid, "approved": 2})


_PROV = {"prompt": "onto-propose-02/v2-hints", "link_hints": 3, "model_calls": 1}
_L2 = "L2_VALIDATED"


def test_onboard_drafts_then_approves_each_space_as_drafted(tmp_path: Path) -> None:
    fake = _FakeOnto(
        {
            "s-hr": {
                "status": "proposed",
                "version_id": "v1",
                "items": [
                    {
                        "kind": "link",
                        "payload": {"name": "emp_dept"},
                        "status": "proposed",
                        "provenance": _PROV,
                    },
                    {
                        "kind": "measure",
                        "payload": {"name": "headcount", "grain": "emp"},
                        "provenance": _PROV,
                    },
                ],
                "dropped": [{"reason": "no_match"}],
            },
            "s-rt": {"status": "refused", "reason": "nothing_survived_checks", "items": []},
        }
    )
    got = fa.onboard_spaces(fake, {"hr": "s-hr", "retail": "s-rt"}, tmp_path / "wh.duckdb")
    assert got["hr"]["kept"] == 2 and got["hr"]["dropped"] == 1 and got["hr"]["approved"] == 2
    assert got["hr"]["kinds"] == {"link": 1, "measure": 1}
    # The approved items survive the in-memory store: kind and payload, nothing else.
    assert got["hr"]["items"] == [
        {"kind": "link", "payload": {"name": "emp_dept"}},
        {"kind": "measure", "payload": {"name": "headcount", "grain": "emp"}},
    ]
    assert got["hr"]["dropped_items"] == [{"reason": "no_match"}]
    assert got["hr"]["provenance"] == _PROV  # link_hints says whether hints were on
    assert got["retail"]["items"] == [] and got["retail"]["dropped_items"] == []
    assert got["retail"]["provenance"] is None
    assert got["retail"]["approved"] == 0 and got["retail"]["reason"] == "nothing_survived_checks"
    # The version is approved whole, never edited item by item.
    assert [u for u, _ in fake.calls] == [
        "/v1/ontology/data/propose",
        "/v1/ontology/data/versions/v1/approve",
        "/v1/ontology/data/propose",
    ]


def test_onboard_needs_both_flags_and_refuses_without_the_read_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (*fa.ONBOARD_FLAGS, fa.ONBOARD_READ_FLAG):
        monkeypatch.delenv(name, raising=False)
    assert not fa.onboard_on()
    monkeypatch.setenv("DMS_ONTO_PROPOSE_AI", "1")
    assert not fa.onboard_on()
    monkeypatch.setenv("DMS_ONTO_CONFIRM", "1")
    assert fa.onboard_on()
    monkeypatch.setattr(fa.grade52, "armed_config", lambda: argparse.Namespace(cortex_sha="c"))
    monkeypatch.setattr(fa.grade52, "product_sha", lambda: _SHA)
    monkeypatch.setattr(fa.grade52, "_artifact_dir", lambda: Path("unused"))
    ns = argparse.Namespace(all_flags=False, timeout=1.0)
    assert fa.run_fde(["hr"], ns, packs={"hr": ([{"id": "q", "question": "x"}], {})}) == (
        fa.EXIT_CONFIG
    )


def test_a_hard_stop_keeps_the_onboard_draft_and_every_finished_case(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A spend guard kills the run after two answers: grade52.json is never written,
    but the draft (links, provenance) and both answers, text and rows, are on disk."""
    for name in (*fa.ONBOARD_FLAGS, fa.ONBOARD_READ_FLAG):
        monkeypatch.setenv(name, "1")
    art = tmp_path / "grade52"
    art.mkdir()
    monkeypatch.setattr(fa.grade52, "armed_config", lambda: argparse.Namespace(cortex_sha="c"))
    monkeypatch.setattr(fa.grade52, "product_sha", lambda: _SHA)
    monkeypatch.setattr(fa.grade52, "_artifact_dir", lambda: art)
    monkeypatch.setattr(fa, "land_fde", lambda companies, work: (work / "wh.duckdb", {"hr": "s"}))
    monkeypatch.setattr(fa.eval_pack, "grade_envelope", lambda q, env, gold: ("CORRECT", ""))
    link = {"name": "item_code->sku", "evidence": {"coverage": 1.0, "matched_parent_keys": 120}}
    onto = _FakeOnto(
        {
            "s": {
                "status": "proposed",
                "version_id": "v1",
                "items": [{"kind": "link", "payload": link, "provenance": _PROV}],
                "dropped": [],
            }
        }
    )
    answers = [
        {"id": "q1", "env": {"badge": _L2, "text": "There are 7 orders.", "rows": [{"n": 7}]}},
        {"id": "q2", "env": {"badge": _L2, "text": "Top SKU: SKU-9.", "rows": [{"sku": "SKU-9"}]}},
    ]

    def killed(companies: Any, ns: Any, **kw: Any) -> int:
        kw["before_asks"](onto, {"hr": "s"})
        for rec in answers:
            kw["on_ask"]("hr", {"id": rec["id"]}, rec, {"expect": "answer"})
        raise KeyboardInterrupt  # what the guard's stop looks like to this process

    monkeypatch.setattr(fa.fs, "armed", killed)
    ns = argparse.Namespace(all_flags=False, timeout=1.0)
    packs = {"hr": ([{"id": "q1", "question": "a"}, {"id": "q2", "question": "b"}], {})}
    with pytest.raises(KeyboardInterrupt):
        fa.run_fde(["hr"], ns, packs=packs)

    assert not (art / "grade52.json").exists()
    onboard, *cases = _lines(art / fa.PROGRESS)
    assert onboard["kind"] == "onboard" and onboard["company"] == "hr"
    assert onboard["items"] == [{"kind": "link", "payload": link}]
    assert onboard["provenance"]["link_hints"] == 3
    assert [c["kind"] for c in cases] == ["case", "case"]
    assert [c["id"] for c in cases] == ["q1", "q2"]
    assert [c["bucket"] for c in cases] == ["CORRECT", "CORRECT"]
    # Rule 10: the customer's text and rows survive the stop, not only a verdict.
    assert cases[0]["record"]["env"]["text"] == "There are 7 orders."
    assert cases[0]["record"]["env"]["rows"] == [{"n": 7}]
    assert cases[1]["record"]["env"]["rows"] == [{"sku": "SKU-9"}]
