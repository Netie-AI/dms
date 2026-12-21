"""GOLD-LEAK-01: answer serving never reads the scoring fixture.

``tests/fixtures/curated_ceo`` holds the graded questions and their oracle
SQL: the answer key. Until this fix the ask path loaded the oracle SQL of
five graded ids as pack metrics. Flags off, ``maybe_pack_ask`` executed it
and served it as L1. With ``DMS_AI_FIRST=1`` it went to the model as a
worked example. ``is_curated_l0_without_pack_metric`` also changed the
envelope exactly for graded questions.

Every assertion here is on the envelope from ``POST /v1/chat/ask`` (CLAUDE.md
rules 10 and 10a): ``assert_envelope_valid``, the rendered ``text``, the
returned ``rows``, ``sql_used``, and what reached the model stub.
"""

from __future__ import annotations

import builtins
import io
from pathlib import Path
from typing import Any

import pytest
import yaml
from cortex_client.models import AskRequest, AskResponse, LedgerAppendRequest, LedgerAppendResponse
from cortex_contract.execution import QueryResult
from dms_executor.demo_pack import SPEND_BY_COUNTRY_Q
from dms_executor.demo_warehouse import ensure_demo_warehouse, execute_sql
from dms_executor.envelope import assert_envelope_valid
from test_boot_crash_386 import _client, _flags_off

ROOT = Path(__file__).resolve().parents[1]
_PACK = ROOT / "tests" / "fixtures" / "curated_ceo"
_FINANCE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
# The five ids the runtime used to serve from the fixture's oracle SQL.
_IDS = (
    "cq_sku_count",
    "cq_sales_top3_volume",
    "cq_sku_count_by_category",
    "cq_supplier_ranking",
    "trap_categoty",
)
_MARKER = "goldleak_planted_7f3a"
_PLANTED_SQL = f"SELECT COUNT(*) AS {_MARKER} FROM inventory"
_MODES = ("flags_off", "ai_first")


def _questions() -> dict[str, dict[str, str]]:
    doc = yaml.safe_load((_PACK / "questions.yaml").read_text(encoding="utf-8")) or {}
    spaces = doc.get("spaces") or {}
    out: dict[str, dict[str, str]] = {}
    for row in doc.get("questions") or []:
        qid = str(row.get("id") or "")
        if qid in _IDS:
            out[qid] = {
                "question": str(row["question"]),
                "space_id": str(spaces[str(row["space"])]),
            }
    assert set(out) == set(_IDS)
    return out


class _Cortex:
    """Submit runs the SQL on the seeded demo warehouse. Records model traffic."""

    def __init__(self, db: Path) -> None:
        self.db = db
        self.model_requests: list[str] = []
        self.submits: list[str] = []

    def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any]:
        self.model_requests.append(repr((question, kwargs)))
        return {"unsure": True}

    def submit(self, req: Any) -> QueryResult:
        plan = getattr(req, "plan", None)
        kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
        if kind != "sql":
            return QueryResult(ok=True, status="bound", run_id="run_bind")
        body = getattr(req, "body", None)
        sql = body.get("sql") if isinstance(body, dict) else None
        if not isinstance(sql, str) or not sql.strip():
            return QueryResult(ok=False, status="err", run_id="run_err")
        self.submits.append(sql)
        try:
            rows = execute_sql(sql, path=self.db, product=True)
        except Exception:  # noqa: BLE001 - a bad submit is not an answer
            return QueryResult(ok=False, status="err", run_id="run_err")
        return QueryResult(ok=True, status="ok", run_id="run_sql", output={"rows": rows})

    def ledger_append(self, req: LedgerAppendRequest) -> LedgerAppendResponse:
        _ = req
        return LedgerAppendResponse(entry_id="led_gold", hash="hash_gold_not_entry")

    def ask(self, req: AskRequest) -> AskResponse:
        self.model_requests.append(repr(req))
        return AskResponse(
            answer="No certified rows.",
            badge="abstain",
            sql_used=None,
            rows=[],
            assumptions="gold leak stub",
            audit_id="aud_gold",
            route="abstain",
        )


def _set_mode(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    _flags_off(monkeypatch)
    for name in ("DMS_AI_FIRST", "DMS_RULES_LEGACY", "DMS_AI_FLOOR", "DMS_CLOOP_B"):
        monkeypatch.delenv(name, raising=False)
    if mode == "ai_first":
        monkeypatch.setenv("DMS_AI_FIRST", "1")


def _serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, asks: dict[str, dict[str, str]]
) -> tuple[dict[str, dict[str, Any]], _Cortex]:
    _set_mode(monkeypatch, mode)
    db = tmp_path / f"{mode}.duckdb"
    ensure_demo_warehouse(db)
    cortex = _Cortex(db)
    client, exe = _client(cortex, db)  # type: ignore[arg-type]
    out: dict[str, dict[str, Any]] = {}
    try:
        for qid, ask in asks.items():
            res = client.post(
                "/v1/chat/ask",
                json={**ask, "session_id": f"ses_{mode}_{qid}"},
            )
            assert res.status_code == 200, (qid, res.text)
            body = res.json()
            assert isinstance(body, dict)
            assert_envelope_valid(body)
            out[qid] = body
    finally:
        exe.close()
    return out, cortex


def _assert_honest(qid: str, env: dict[str, Any], db: Path) -> None:
    """The rendered text and rows are what the envelope's own SQL returns."""
    text = str(env.get("text") or "")
    rows = list(env.get("rows") or [])
    assert text.strip(), qid
    assert env.get("badge") != "L1_GOVERNED_METRIC", (qid, env.get("badge"))
    if env.get("abstained") is True:
        assert rows == [], qid
        return
    sql = env.get("sql_used")
    assert isinstance(sql, str) and sql.strip(), qid
    assert rows == execute_sql(sql, path=db, product=True), qid


def _plant(dst: Path) -> Path:
    """A copy of the scoring fixture whose five oracle SQLs carry the marker."""
    dst.mkdir(parents=True)
    (dst / "questions.yaml").write_text(
        (_PACK / "questions.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    doc = yaml.safe_load((_PACK / "oracles.yaml").read_text(encoding="utf-8")) or {}
    for qid in _IDS:
        assert qid in doc["oracles"], qid
        doc["oracles"][qid]["sql"] = _PLANTED_SQL
    (dst / "oracles.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    return dst


def _drop_pack_caches() -> None:
    """Clear any fixture cache the module may hold, so the plant is seen."""
    from dms_executor import demo_pack

    for value in list(vars(demo_pack).values()):
        clear = getattr(value, "cache_clear", None)
        if callable(clear) and not isinstance(value, type):
            clear()


@pytest.mark.parametrize("mode", _MODES)
def test_planted_oracle_never_reaches_an_answer_or_the_model(
    mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import demo_pack

    planted = _plant(tmp_path / "plant" / "curated_ceo")
    monkeypatch.setattr(demo_pack, "_score_fixture_dir", lambda: planted)
    _drop_pack_caches()
    try:
        served, cortex = _serve(tmp_path, monkeypatch, mode, _questions())
    finally:
        _drop_pack_caches()
    for qid in _IDS:
        env = served[qid]
        print(
            f"GOLD-LEAK-01 {mode} {qid}: badge={env.get('badge')} "
            f"route={env.get('route')} served_route={env.get('served_route')} "
            f"abstained={env.get('abstained')}"
        )
        assert _MARKER not in str(env.get("sql_used") or ""), qid
        assert _MARKER not in str(env.get("text") or ""), qid
        assert _MARKER not in repr(env.get("rows")), qid
        assert _MARKER not in repr(env), qid
        stamp = env.get("ai_first")
        if isinstance(stamp, dict):
            assert "l1" not in (stamp.get("sources") or []), (qid, stamp)
        _assert_honest(qid, env, tmp_path / f"{mode}.duckdb")
    assert not any(_MARKER in sql for sql in cortex.submits)
    assert not any(_MARKER in req for req in cortex.model_requests)


def test_base_metric_still_serves_with_the_plant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: the harness does see an L1 serve. In-code metrics are untouched."""
    from dms_executor import demo_pack

    planted = _plant(tmp_path / "plant" / "curated_ceo")
    monkeypatch.setattr(demo_pack, "_score_fixture_dir", lambda: planted)
    served, _cortex = _serve(
        tmp_path,
        monkeypatch,
        "flags_off",
        {"base": {"question": SPEND_BY_COUNTRY_Q, "space_id": _FINANCE}},
    )
    env = served["base"]
    assert env["badge"] == "L1_GOVERNED_METRIC"
    assert env["abstained"] is False
    assert env["rows"]
    assert env["rows"] == execute_sql(
        str(env["sql_used"]), path=tmp_path / "flags_off.duckdb", product=True
    )
    assert str(env["text"]).strip()
    assert _MARKER not in repr(env)


def _under_pack(target: Any) -> bool:
    if isinstance(target, int):
        return False
    try:
        return "curated_ceo" in Path(str(target)).parts
    except (TypeError, ValueError):
        return False


class _PackRead(PermissionError):
    """An attempt to read the scoring fixture during an ask."""


@pytest.mark.parametrize("mode", _MODES)
def test_ask_never_reads_the_fixture(
    mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asks = _questions()
    assert all(_under_pack(_PACK / name) for name in ("questions.yaml", "oracles.yaml"))
    _drop_pack_caches()
    attempts: list[str] = []
    real_open = io.open
    real_read_text = Path.read_text
    real_read_bytes = Path.read_bytes

    def _guard(target: Any) -> None:
        if _under_pack(target):
            attempts.append(str(target))
            raise _PackRead(str(target))

    def _open(file: Any, *args: Any, **kwargs: Any) -> Any:
        _guard(file)
        return real_open(file, *args, **kwargs)

    def _read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        _guard(self)
        return real_read_text(self, *args, **kwargs)

    def _read_bytes(self: Path) -> bytes:
        _guard(self)
        return real_read_bytes(self)

    monkeypatch.setattr(io, "open", _open)
    monkeypatch.setattr(builtins, "open", _open)
    monkeypatch.setattr(Path, "read_text", _read_text)
    monkeypatch.setattr(Path, "read_bytes", _read_bytes)
    try:
        served, _cortex = _serve(tmp_path, monkeypatch, mode, asks)
    finally:
        monkeypatch.undo()
        _drop_pack_caches()
    assert attempts == []
    for qid in _IDS:
        _assert_honest(qid, served[qid], tmp_path / f"{mode}.duckdb")


def test_runtime_packages_name_no_scoring_fixture_reader() -> None:
    """Only ``_score_fixture_dir`` (health) may name the fixture under packages/."""
    hits: list[str] = []
    for base in (ROOT / "apps", ROOT / "packages"):
        for path in base.rglob("*.py"):
            if "__pycache__" in path.parts or "node_modules" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            for needle in ("oracles.yaml", "SCORE_PACK_EXACT", "load_score_pack_metrics"):
                if needle in text and not (
                    needle == "oracles.yaml" and path.name == "demo_pack.py"
                ):
                    hits.append(f"{path.relative_to(ROOT).as_posix()}:{needle}")
    assert hits == []

