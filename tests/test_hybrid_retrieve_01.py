"""DMS-HYBRID-RETRIEVE-01. Library only. Flag default off. Digit 1 only.

No ask-path wiring. Offline: no downloads, no INSTALL, no model weights.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from dms_executor.hybrid_retrieve import (
    FLAG,
    IndexDoc,
    build_index,
    enabled,
    picked_tables,
    reciprocal_rank_fusion,
    reset_probe,
    retrieve,
    rung_name,
)
from dms_executor.schema_context import build_schema_context

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "hybrid_retrieve" / "synthetic.json"
MODULE = ROOT / "packages" / "executor" / "dms_executor" / "hybrid_retrieve.py"
ASK_PATH_FILES = (
    ROOT / "packages" / "executor" / "dms_executor" / "ai_floor.py",
    ROOT / "packages" / "executor" / "dms_executor" / "plain_path.py",
    ROOT / "packages" / "executor" / "dms_executor" / "ask_payload.py",
    ROOT / "packages" / "executor" / "dms_executor" / "__init__.py",
)
API_ROOT = ROOT / "apps" / "api" / "dms_api"
EVAL_PATH = ROOT / "scripts" / "bench" / "hybrid_retrieve_eval.py"


def _fixture() -> dict[str, Any]:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def _catalog() -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    payload = _fixture()
    catalog = payload["catalog"]
    grantable = [str(item) for item in payload["grantable"]]
    questions = [row for row in payload["questions"] if isinstance(row, dict)]
    return catalog, grantable, questions


def _tok_embed(texts: list[str]) -> list[list[float]]:
    dim = 32
    out: list[list[float]] = []
    for text in texts:
        vec = [0.0] * dim
        for tok in re.findall(r"[a-z0-9]+", (text or "").lower()):
            digest = hashlib.md5(tok.encode("utf-8"), usedforsecurity=False).hexdigest()
            vec[int(digest, 16) % dim] += 1.0
        norm = sum(x * x for x in vec) ** 0.5
        if norm:
            vec = [x / norm for x in vec]
        out.append(vec)
    return out


def _overlap_rerank(question: str, docs: list[str]) -> list[float]:
    q_toks = set(re.findall(r"[a-z0-9]+", (question or "").lower()))
    scores: list[float] = []
    for doc in docs:
        d_toks = set(re.findall(r"[a-z0-9]+", (doc or "").lower()))
        scores.append(float(len(q_toks & d_toks)))
    return scores


def _imports_hybrid(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if "hybrid_retrieve" in alias.name:
                    return True
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if "hybrid_retrieve" in mod:
                return True
            if any("hybrid_retrieve" in (alias.name or "") for alias in node.names):
                return True
    return False


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    reset_probe()
    yield
    reset_probe()


def test_flag_is_digit_one_only(monkeypatch: pytest.MonkeyPatch) -> None:
    assert enabled() is False
    assert enabled({}) is False
    for token in ("", "0", "true", "yes", "on", "2"):
        monkeypatch.setenv(FLAG, token)
        assert enabled() is False
    monkeypatch.setenv(FLAG, "1")
    assert enabled() is True


def test_source_never_installs_extensions() -> None:
    text = MODULE.read_text(encoding="utf-8")
    assert "INSTALL " not in text
    assert "LOAD " in text
    assert "FlagEmbedding" in text
    assert "sentence_transformers" in text


def test_ask_path_does_not_import_hybrid_retrieve() -> None:
    for path in ASK_PATH_FILES:
        assert path.is_file(), path
        assert _imports_hybrid(path) is False, path
    for path in API_ROOT.rglob("*.py"):
        assert _imports_hybrid(path) is False, path


def test_flag_off_and_on_schema_context_bytes_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog, grantable, _questions = _catalog()
    schema = {"dialect": "duckdb", "datasets": catalog["datasets"][:1]}
    grants = set(grantable[:1])
    question = "total order amount"

    monkeypatch.delenv(FLAG, raising=False)
    unset = build_schema_context(question, schema, grantable=grants).prompt
    monkeypatch.setenv(FLAG, "0")
    off = build_schema_context(question, schema, grantable=grants).prompt
    monkeypatch.setenv(FLAG, "1")
    on = build_schema_context(question, schema, grantable=grants).prompt
    assert unset == off == on


def test_rrf_prefers_consensus_and_is_deterministic() -> None:
    fused = reciprocal_rank_fusion(
        [["gold", "noise"], ["gold", "other"]],
        k=60,
    )
    assert [doc_id for doc_id, _score in fused] == ["gold", "noise", "other"]
    again = reciprocal_rank_fusion(
        [["gold", "noise"], ["gold", "other"]],
        k=60,
    )
    assert fused == again
    tied = reciprocal_rank_fusion([["t1", "t2"], ["t2", "t1"]], k=60)
    assert [doc_id for doc_id, _score in tied] == ["t1", "t2"]
    gold = next(score for doc_id, score in fused if doc_id == "gold")
    assert gold == pytest.approx(2.0 / 61.0)


def test_rung_name_ladder() -> None:
    assert rung_name(used_fts=True, used_vector=True, used_rerank=True) == "fts_vector_rerank"
    assert rung_name(used_fts=True, used_vector=True, used_rerank=False) == "fts_vector"
    assert rung_name(used_fts=True, used_vector=False, used_rerank=False) == "fts"
    assert rung_name(used_fts=False, used_vector=True, used_rerank=True) == "token_bm25"
    assert rung_name(used_fts=False, used_vector=False, used_rerank=False) == "token_bm25"


def test_pii_values_are_not_indexed() -> None:
    catalog, grantable, _questions = _catalog()
    docs = build_index(catalog, grantable)
    values = [doc for doc in docs if doc.kind == "value"]
    texts = " ".join(doc.text for doc in values)
    assert "Alice Tan" not in texts
    assert "Sam Lee" not in texts
    assert "alice@example.com" not in texts
    assert not any(doc.column == "customer_name" for doc in values)
    assert not any(doc.column == "email" for doc in values)
    assert not any(doc.column == "employee_name" for doc in docs)
    assert any(doc.value == "Kuala Lumpur" for doc in values)
    assert any(doc.value == "SKU-BETA" for doc in values)


def test_ungranted_tables_never_returned() -> None:
    catalog, grantable, _questions = _catalog()
    docs = build_index(catalog, grantable)
    assert all(doc.table != "secret_payroll" for doc in docs)
    result = retrieve(
        "salaries and billed payroll amount for Alice Tan",
        catalog,
        grantable=grantable,
        k=20,
        allow_fts=False,
        allow_vector=False,
        allow_rerank=False,
    )
    assert "secret_payroll" not in picked_tables(result)
    assert all(hit.table != "secret_payroll" for hit in result.hits)
    empty = retrieve(
        "total order amount",
        catalog,
        grantable=[],
        allow_fts=False,
        allow_vector=False,
        allow_rerank=False,
    )
    assert empty.hits == ()


def test_fallback_ladder_without_extensions_is_token_bm25() -> None:
    catalog, grantable, questions = _catalog()
    asked = str(questions[0]["question"])
    result = retrieve(
        asked,
        catalog,
        grantable=grantable,
        allow_fts=False,
        allow_vector=False,
        allow_rerank=False,
    )
    assert result.rung == "token_bm25"
    assert result.used_fts is False
    assert result.used_vector is False
    assert result.used_rerank is False
    assert result.keyword_backend == "bm25"
    assert "orders" in picked_tables(result)


def test_vector_fusion_records_vector_without_claiming_fts() -> None:
    catalog, grantable, questions = _catalog()
    asked = str(questions[0]["question"])
    result = retrieve(
        asked,
        catalog,
        grantable=grantable,
        embedder=_tok_embed,
        allow_fts=False,
        allow_vector=True,
        allow_rerank=False,
        allow_vss=False,
    )
    assert result.used_vector is True
    assert result.used_fts is False
    assert result.rung == "token_bm25"
    assert result.vector_backend == "cosine"
    assert "orders" in picked_tables(result)


def test_rerank_stub_sets_used_rerank() -> None:
    catalog, grantable, questions = _catalog()
    asked = str(questions[0]["question"])
    result = retrieve(
        asked,
        catalog,
        grantable=grantable,
        embedder=_tok_embed,
        reranker=_overlap_rerank,
        allow_fts=False,
        allow_vector=True,
        allow_rerank=True,
        allow_vss=False,
    )
    assert result.used_rerank is True
    assert result.used_fts is False
    assert result.rung == "token_bm25"


def test_results_are_deterministic() -> None:
    catalog, grantable, questions = _catalog()
    asked = str(questions[0]["question"])
    first = retrieve(
        asked,
        catalog,
        grantable=grantable,
        allow_fts=False,
        allow_vector=False,
        allow_rerank=False,
    )
    second = retrieve(
        asked,
        catalog,
        grantable=grantable,
        allow_fts=False,
        allow_vector=False,
        allow_rerank=False,
    )
    assert [(hit.doc_id, hit.rank, hit.score) for hit in first.hits] == [
        (hit.doc_id, hit.rank, hit.score) for hit in second.hits
    ]


def _load_eval() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hybrid_retrieve_eval", EVAL_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_fts_rung_when_keyword_backend_is_duckdb_fts(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog, grantable, questions = _catalog()
    asked = str(questions[0]["question"])

    def _fake_fts(docs: list[IndexDoc], question: str) -> list[str]:
        del question
        return [doc.doc_id for doc in docs if doc.table == "orders"] + [
            doc.doc_id for doc in docs if doc.table != "orders"
        ]

    monkeypatch.setattr("dms_executor.hybrid_retrieve.probe_extensions", lambda: (True, False))
    monkeypatch.setattr("dms_executor.hybrid_retrieve._fts_rank", _fake_fts)
    result = retrieve(
        asked,
        catalog,
        grantable=grantable,
        allow_fts=True,
        allow_vector=False,
        allow_rerank=False,
    )
    assert result.used_fts is True
    assert result.rung == "fts"
    assert result.keyword_backend == "duckdb_fts"
    assert picked_tables(result)[0] == "orders"


def test_eval_harness_offline_on_synthetic_fixture() -> None:
    report = _load_eval().evaluate_fixture(FIXTURE, k=10)
    assert report["n"] == 3
    token = report["rungs"]["token_bm25"]
    assert token["available"] is True
    assert token["table_recall"] >= 2 / 3
    assert token["table_mrr"] > 0
    assert report["baseline"] == "token_bm25"
    assert report["index_docs"] > 0
    for rung in ("fts", "fts_vector", "fts_vector_rerank"):
        row = report["rungs"][rung]
        if not row["available"]:
            assert row["reason"] in {
                "extension_absent",
                "embedder_absent",
                "reranker_absent",
            }


def test_eval_self_check_main() -> None:
    assert _load_eval().main(["--self-check"]) == 0
