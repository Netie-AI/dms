"""Mock-HTTP checks for the sell-demo seeder request plan. No live DMS."""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _load_seeder() -> ModuleType:
    demo = str(ROOT / "scripts" / "demo")
    if demo not in sys.path:
        sys.path.insert(0, demo)
    import seed_sell_demo as mod  # noqa: E402

    return mod


class FakeApi:
    """Records HTTP calls. Returns enough JSON for the seeder to finish."""

    def __init__(self, existing: dict[str, str] | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.spaces = [
            {"id": sid, "name": name} for name, sid in (existing or {}).items()
        ]
        self.known_sources: set[str] = set()
        if existing:
            self.known_sources.update(
                {
                    "src_pharma_erp",
                    "src_pharma_finance",
                    "src_hq_branch_stock",
                    "src_branch_pj_ss2",
                    "src_branch_pg_georgetown",
                    "src_dist_erp",
                    "src_dist_finance",
                    "src_dist_wh_stock",
                    "src_dist_central_sales",
                }
            )

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        raw_body: bytes | None = None,
        headers: dict[str, str] | None = None,
        act_as: str | None = None,
    ) -> tuple[int, Any]:
        self.calls.append((method, path.split("?", 1)[0]))
        if method == "GET" and path == "/health":
            return 200, {"ok": True}
        if method == "GET" and path == "/v1/spaces":
            return 200, {"spaces": list(self.spaces)}
        if method == "POST" and path == "/v1/spaces":
            name = str((json_body or {}).get("name") or "space")
            sid = f"sp_{len(self.spaces) + 1}"
            self.spaces.append({"id": sid, "name": name})
            return 201, {"space": {"id": sid, "name": name}}
        if path.endswith("/people"):
            return 201, {"person": json_body or {}}
        if path.endswith("/inplace-sources"):
            return 201, {"source": json_body or {}, "exposed_tables": []}
        if path.endswith("/data-sources"):
            src = str((json_body or {}).get("source_id") or "")
            if src:
                self.known_sources.add(src)
            return 201, {"source": json_body or {}}
        if path.endswith("/ontology/derive"):
            return 200, {"ok": True}
        if "/people-map" in path:
            return 200, {
                "sources": [{"source_id": s} for s in sorted(self.known_sources)]
            }
        if path.endswith("/data-requests"):
            return 201, {"data_request": json_body or {}}
        if "/data-requests/" in path and method == "PATCH":
            return 200, {"data_request": json_body or {}}
        return 200, {}

    def multipart_post(
        self,
        path: str,
        *,
        fields: dict[str, str],
        files: list[tuple[str, str, bytes, str]],
        act_as: str | None = None,
    ) -> tuple[int, Any]:
        self.calls.append(("POST", path))
        names = [item[1] for item in files]
        fname = names[0] if names else "file.xlsx"
        if any("warehouse_stock" in n or "wh_stock" in n for n in names):
            return 200, {
                "ingested": len(files),
                "logical_tables": [{"table": "bronze.warehouse_stock"}],
                "files": [
                    {"file": n, "ingested": True, "table": "bronze.warehouse_stock"}
                    for n in names
                ],
            }
        table = "bronze." + Path(fname).stem.replace("-", "_")
        if "central" in fname:
            table = "bronze.central_territory_sales"
        return 200, {"ingested": len(files), "table": table}


def test_studio_deep_link_and_bearer_strip() -> None:
    seed = _load_seeder()
    url = seed.studio_deep_link("https://studio.netie.ai/", "sp_abc")
    assert url == "https://studio.netie.ai/studio?space=sp_abc"
    with_persona = seed.studio_deep_link("https://studio.netie.ai/", "sp_abc", "nur_aisyah_hq")
    assert with_persona == "https://studio.netie.ai/studio?space=sp_abc&persona=nur_aisyah_hq"
    tmp = Path("/tmp/dms-sell-demo-bearer-test.txt")
    tmp.write_text("Bearer tok-123\n", encoding="utf-8")
    try:
        assert seed.load_bearer(tmp) == "Bearer tok-123"
        client = seed.HttpApiClient("http://127.0.0.1:9", bearer=seed.load_bearer(tmp))
        assert client.bearer == "tok-123"
    finally:
        tmp.unlink(missing_ok=True)


def _stub_heavy_io(seed: ModuleType, monkeypatch: Any) -> None:
    """Request-plan tests must not write 50k-row databases."""

    def _touch(path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")

    monkeypatch.setattr(seed, "seed_pharma_erp_sqlite", _touch)
    monkeypatch.setattr(seed, "seed_pharma_finance_duckdb", _touch)
    monkeypatch.setattr(seed, "seed_distributor_erp_sqlite", _touch)
    monkeypatch.setattr(seed, "seed_distributor_finance_duckdb", _touch)
    monkeypatch.setattr(
        seed,
        "build_pharma_branch_workbooks",
        lambda: {
            "branch_stock_wh1.xlsx": b"xlsx",
            "branch_stock_wh2.xlsx": b"xlsx",
            "branch_stock_wh3.xlsx": b"xlsx",
            "branch_stock_wh4.xlsx": b"xlsx",
            "branch_stock_wh5.xlsx": b"xlsx",
            "branch_stock_wh6.xlsx": b"xlsx",
            "pj_ss2_register.xlsx": b"xlsx",
            "pg_georgetown_register.xlsx": b"xlsx",
        },
    )
    monkeypatch.setattr(
        seed,
        "build_distributor_workbooks",
        lambda: {
            "warehouse_stock_october_2026.xlsx": b"xlsx",
            "warehouse_stock_november_2026.xlsx": b"xlsx",
            "warehouse_stock_december_2026.xlsx": b"xlsx",
            "central_territory_sales_november_2026.xlsx": b"xlsx",
        },
    )
    monkeypatch.setattr(seed, "compute_pharma_ground_truth", lambda _p: {})
    monkeypatch.setattr(seed, "compute_distributor_ground_truth", lambda _p: {})
    monkeypatch.setattr(seed, "REPORTED_BRANCH_BATCHES", dict.fromkeys(range(1, 7), ()))
    monkeypatch.setattr(seed, "STOCK_MONTHS", ("2026-10", "2026-11", "2026-12"))
    monkeypatch.setattr(
        seed,
        "PHARMA_SELL_DEMO_QUESTIONS",
        (
            SimpleNamespace(
                qid="pharma_q01",
                actor="nur_aisyah_hq",
                question="q",
                description="d",
                expect_abstain_reason=None,
                gold_id="q01",
            ),
        ),
    )
    monkeypatch.setattr(
        seed,
        "DIST_DEMO_QUESTIONS",
        (
            SimpleNamespace(
                qid="dist_q08",
                actor="amirul_central",
                question="q",
                description="d",
                expect_abstain_reason="source_permission_denied",
                gold_id="",
            ),
        ),
    )


def test_pharmacy_seed_reuses_named_space_and_never_deletes(
    tmp_path: Path, monkeypatch: Any
) -> None:
    seed = _load_seeder()
    _stub_heavy_io(seed, monkeypatch)
    api = FakeApi()
    first = seed.seed_pharmacy_space(api, tmp_path, studio_base="https://studio.netie.ai")
    assert first.reused is False
    assert first.space_name == "Pharmacy chain demo"
    assert f"/studio?space={first.space_id}" in first.studio_url
    assert "persona=nur_aisyah_hq" in first.studio_url
    assert any(m == "POST" and p == "/v1/spaces" for m, p in api.calls)
    assert any(p.endswith("/ontology/derive") for _m, p in api.calls)
    assert any(p == "/v1/studio/ingest-batch" for _m, p in api.calls)
    assert not any(m == "DELETE" for m, _p in api.calls)
    create_count = sum(1 for m, p in api.calls if m == "POST" and p == "/v1/spaces")

    api2 = FakeApi(existing={first.space_name: first.space_id})
    second = seed.seed_pharmacy_space(api2, tmp_path)
    assert second.reused is True
    assert second.space_id == first.space_id
    assert not any(m == "POST" and p == "/v1/spaces" for m, p in api2.calls)
    assert not any(m == "DELETE" for m, _p in api2.calls)
    assert not any(p in {"/v1/studio/ingest", "/v1/studio/ingest-batch"} for _m, p in api2.calls)
    assert create_count == 1
    assert len(first.questions) == 1
    assert len(second.questions) == 1


def test_distributor_seed_plan_creates_then_reuses(
    tmp_path: Path, monkeypatch: Any
) -> None:
    seed = _load_seeder()
    _stub_heavy_io(seed, monkeypatch)
    api = FakeApi()
    first = seed.seed_distributor_space(api, tmp_path)
    assert first.space_name == "Pharma distributor demo"
    assert first.reused is False
    assert f"/studio?space={first.space_id}" in first.studio_url
    assert "persona=aina_hq" in first.studio_url
    methods_paths = api.calls
    assert ("GET", "/health") in methods_paths
    assert ("GET", "/v1/spaces") in methods_paths
    assert ("POST", "/v1/spaces") in methods_paths
    assert any(p.endswith("/people") for _m, p in methods_paths)
    assert any(p.endswith("/inplace-sources") for _m, p in methods_paths)
    assert any(p == "/v1/studio/ingest-batch" for _m, p in methods_paths)
    assert any(p.endswith("/ontology/derive") for _m, p in methods_paths)
    assert not any(m == "DELETE" for m, _p in methods_paths)
    assert len(first.questions) == 1
    denied = [q for q in first.questions if q.get("expect_abstain_reason")]
    assert len(denied) == 1

    api2 = FakeApi(existing={first.space_name: first.space_id})
    second = seed.seed_distributor_space(api2, tmp_path)
    assert second.reused is True
    assert second.space_id == first.space_id
    assert not any(m == "POST" and p == "/v1/spaces" for m, p in api2.calls)
    assert not any(m == "DELETE" for m, _p in api2.calls)


def test_write_demo_questions_md_lists_both_scenarios(
    tmp_path: Path, monkeypatch: Any
) -> None:
    seed = _load_seeder()
    _stub_heavy_io(seed, monkeypatch)
    api = FakeApi()
    results = seed.seed_scenarios(
        api, scenario="both", work_dir=tmp_path, studio_base="https://studio.netie.ai"
    )
    assert [r.space_name for r in results] == [
        "Pharmacy chain demo",
        "Pharma distributor demo",
    ]
    out = tmp_path / "demo_questions.md"
    seed.write_demo_questions_md(out, results)
    text = out.read_text(encoding="utf-8")
    assert "Pharmacy chain demo" in text
    assert "Pharma distributor demo" in text
    assert "ABSTAIN" in text
    assert "em dash" not in text.lower()


def test_cli_help_mentions_one_command_flags() -> None:
    seed = _load_seeder()
    doc = seed.__doc__ or ""
    assert "--api-base" in doc
    assert "--scenario" in doc
    assert "--bearer-file" in doc
    assert "pharmacy|distributor|both" in doc
