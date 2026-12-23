"""ONTO-AUTODRAFT-01: a landing drafts the Space's ontology, proposed only.

``DMS_AUTO_ONTO=1``: a Studio upload into a Space queues one draft job. The
job drafts through the same checks as ``/v1/ontology/data/propose`` and stores
the survivors ``proposed``. Nothing is served until a steward confirms: the
two-table ask abstains before the confirm and answers after it, asserted on the
rendered text and the returned rows (CLAUDE.md rule 10 / 10a).

The job runs inline here (``set_runner``) and the durable-store check is
stubbed; the refusal without a durable store has its own test.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor import auto_onto
from dms_executor.envelope import assert_envelope_valid
from test_onto_propose_e2e_01 import DRAFT, _app, _ask


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    reset_ontology_data_store()
    auto_onto.clear_jobs()
    auto_onto.set_runner(lambda work: work())
    auto_onto.set_durable_check(lambda: True)
    yield
    auto_onto.set_runner(None)
    auto_onto.set_durable_check(None)
    auto_onto.clear_jobs()
    reset_ontology_data_store()


def _model(monkeypatch: pytest.MonkeyPatch, reply: Any = DRAFT) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    def fake_ov(url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
        sent.append(body)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", fake_ov)
    return sent


def test_upload_drafts_proposed_only_and_the_confirm_is_what_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_AUTO_ONTO", "1")
    sent = _model(monkeypatch)
    seen: list[str] = []
    path = tmp_path / "auto.duckdb"
    app, space_id = _app(path, monkeypatch, seen)  # the upload is the trigger
    client = TestClient(app)

    # One model call per Space that landed data, each with its own tables only.
    assert len(sent) == 2
    assert all(body["role"] == "ontology" for body in sent)
    mine = [str(b) for b in sent if "bronze.orders" in str(b)]
    theirs = [str(b) for b in sent if "bronze.secrets" in str(b)]
    assert len(mine) == 1 and len(theirs) == 1
    assert "bronze.secrets" not in mine[0]
    assert "bronze.orders" not in theirs[0]

    res = client.get("/v1/ontology/data/jobs", params={"space_id": space_id})
    assert res.status_code == 200, res.text
    job = res.json()
    assert job["status"] == "proposed", job
    assert job["trigger"] == "upload"
    assert job["served"] is False
    # 5 checked items, 4 grain aliases (F-TBD-79: orders/order, customers/customer)
    # and 2 personal columns (ONTO-BUILD)
    assert job["proposed"] == 11 and job["dropped"] == 4
    assert "ontology.draft_job" in seen

    # Proposed only: nothing approved, and the two-table ask is not served.
    store = ontology_data_store()
    assert store.approved_items(space_id) == []
    pending = store.diff(job["version_id"], space_id=space_id)
    assert len(pending["proposed_only"]) == 11  # 5 items, 4 grain aliases, 2 personal columns
    before, _ = _ask(app, path, space_id, monkeypatch)
    assert_envelope_valid(before)
    assert before.get("abstained") is True
    assert not before.get("rows")
    code = str((before.get("reconfirm") or {}).get("reason_code") or "")
    assert code.startswith("unverified_join:"), code

    # The steward confirms; the same ask now answers from the data.
    ok = client.post(f"/v1/ontology/data/versions/{job['version_id']}/approve")
    assert ok.status_code == 200, ok.text
    assert ok.json()["approved"] == 11  # 5 items, 4 grain aliases, 2 personal columns
    env, posts = _ask(app, path, space_id, monkeypatch)
    assert_envelope_valid(env)
    assert env.get("abstained") is not True, env.get("text")
    got = {str(r["region"]): int(r["revenue"]) for r in env.get("rows") or []}
    assert got == {"North": 150, "South": 100}
    text = str(env.get("text") or "")
    assert "150" in text and "100" in text, text
    assert "SUM(amount)" in str(posts)


def test_without_a_durable_store_the_job_refuses_and_calls_no_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    auto_onto.set_durable_check(None)  # the real check: the in-memory store
    monkeypatch.setenv("DMS_AUTO_ONTO", "1")
    sent = _model(monkeypatch)
    app, space_id = _app(tmp_path / "mem.duckdb", monkeypatch, [])
    assert sent == []
    job = TestClient(app).get("/v1/ontology/data/jobs", params={"space_id": space_id}).json()
    assert (job["status"], job["reason"]) == ("refused", "durable_store_required")
    assert job["version_id"] is None
    assert ontology_data_store().diff(None, space_id=space_id)["proposed_only"] == []


def test_a_model_failure_is_recorded_on_the_job_and_the_upload_still_lands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ao_vendor.llm.ov_client import AoLlmError
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_AUTO_ONTO", "1")
    _model(monkeypatch, AoLlmError("ao_ov_unreachable"))
    app, space_id = _app(tmp_path / "down.duckdb", monkeypatch, [])  # asserts ingested == 2
    job = TestClient(app).get("/v1/ontology/data/jobs", params={"space_id": space_id}).json()
    assert (job["status"], job["reason"]) == ("refused", "ao_ov_unreachable")
    assert ontology_data_store().approved_items(space_id) == []


def test_flag_off_queues_nothing_and_the_route_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    monkeypatch.delenv("DMS_AUTO_ONTO", raising=False)

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("no model call when DMS_AUTO_ONTO is off")

    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", boom)
    app, space_id = _app(tmp_path / "off.duckdb", monkeypatch, [])
    assert auto_onto.latest_job(space_id) is None
    res = TestClient(app).get("/v1/ontology/data/jobs", params={"space_id": space_id})
    assert res.status_code == 404
    assert res.json()["detail"] == "auto_onto_off"


def test_another_spaces_job_id_is_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_AUTO_ONTO", "1")
    _model(monkeypatch)
    app, space_id = _app(tmp_path / "two.duckdb", monkeypatch, [])
    client = TestClient(app)
    job = client.get("/v1/ontology/data/jobs", params={"space_id": space_id}).json()
    mine = client.get(
        "/v1/ontology/data/jobs", params={"space_id": space_id, "job_id": job["job_id"]}
    )
    assert mine.status_code == 200 and mine.json()["job_id"] == job["job_id"]
    other = client.get(
        "/v1/ontology/data/jobs", params={"space_id": "not-this-space", "job_id": job["job_id"]}
    )
    assert other.status_code == 404


def test_a_landing_while_a_job_is_queued_joins_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_AUTO_ONTO", "1")
    held: list[Any] = []
    auto_onto.set_runner(held.append)  # queue, do not run
    calls: list[int] = []

    def tables() -> list[str]:
        calls.append(1)
        return []

    first = auto_onto.after_landing(
        space_id="s1", warehouse="w.duckdb", tables=tables, trigger="upload"
    )
    second = auto_onto.after_landing(
        space_id="s1", warehouse="w.duckdb", tables=tables, trigger="upload"
    )
    assert first is not None and second is not None
    assert second["job_id"] == first["job_id"]
    assert second["coalesced"] == 1
    assert len(held) == 1
    held[0]()  # the one job reads the grants once, when it runs
    assert calls == [1]
    done = auto_onto.job(first["job_id"])
    assert done is not None and done["status"] == "refused"
    # Running or finished: a new landing queues a new job.
    third = auto_onto.after_landing(
        space_id="s1", warehouse="w.duckdb", tables=tables, trigger="sql_source"
    )
    assert third is not None and third["job_id"] != first["job_id"]
    with pytest.raises(ValueError):
        auto_onto.after_landing(space_id="s1", warehouse="w", tables=tables, trigger="cron")
    assert (
        auto_onto.after_landing(space_id="", warehouse="w", tables=tables, trigger="upload") is None
    )
