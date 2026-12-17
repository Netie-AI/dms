#!/usr/bin/env python3
"""Seed buyer-ready pharmacy-chain and pharma-distributor sell demos over HTTP.

Usage:
  python scripts/demo/seed_sell_demo.py --api-base URL --scenario pharmacy|distributor|both
      [--bearer-file PATH] [--studio-base https://studio.netie.ai]
      [--work-dir /tmp/dms-sell-demo] [--questions-out demo_questions.md]

Creates one Space per scenario named "Pharmacy chain demo" / "Pharma distributor demo".
If a Space with that name already exists, it is reused and never deleted.
Ingests through the same HTTP routes as scripts/verify/e2e_api_proof.py.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
for rel in (
    "packages/core",
    "packages/cortex_client",
    "packages/executor",
    "packages/ledger",
    "scripts",
    "scripts/verify",
    "tests",
):
    p = str(ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

from fixtures.malaysian_pharma import (  # noqa: E402
    AS_OF_DATE as PHARMA_AS_OF,
    DATA_REQUESTS_SPEC as PHARMA_REQUESTS,
    PHARMA_SELL_DEMO_QUESTIONS,
    PHARMA_PEOPLE,
    REPORTED_BRANCH_BATCHES,
    build_pharma_branch_workbooks,
    compute_pharma_ground_truth,
    seed_pharma_erp_sqlite,
    seed_pharma_finance_duckdb,
)
from fixtures.my_pharma_distributor import (  # noqa: E402
    AS_OF_DATE as DIST_AS_OF,
    CENTRAL_SALES_FILENAME,
    CENTRAL_SALES_SHEET,
    DIST_DEMO_QUESTIONS,
    DIST_PEOPLE,
    STOCK_MONTHS,
    build_distributor_workbooks,
    compute_distributor_ground_truth,
    seed_distributor_erp_sqlite,
    seed_distributor_finance_duckdb,
    stock_filename,
)

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PHARMACY_SPACE_NAME = "Pharmacy chain demo"
DISTRIBUTOR_SPACE_NAME = "Pharma distributor demo"
DEFAULT_STUDIO_BASE = "https://studio.netie.ai"
_CENTRAL_TABLE = "bronze.central_sales_november_2026_November"


class HttpApiClient:
    """Stdlib HTTP client. Same shape as scripts/verify/e2e_api_proof.HttpApiClient."""

    def __init__(
        self,
        base_url: str,
        timeout: float = 180.0,
        bearer: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        token = (bearer or "").strip()
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        self.bearer = token or None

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
        url = self.base_url + (path if path.startswith("/") else "/" + path)
        hdrs: dict[str, str] = {"Accept": "application/json"}
        if self.bearer:
            hdrs["Authorization"] = f"Bearer {self.bearer}"
        if headers:
            hdrs.update(headers)
        if act_as:
            hdrs["X-DMS-Act-As"] = act_as
        payload = raw_body
        if json_body is not None:
            payload = json.dumps(json_body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = Request(url, data=payload, headers=hdrs, method=method)
        try:
            with urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                data = resp.read()
                code = int(resp.status)
        except HTTPError as exc:
            data = exc.read()
            code = int(exc.code)
        except URLError as exc:
            return 0, {"error": f"url_error:{exc.reason}"}
        if not data:
            return code, {}
        text = data.decode("utf-8", errors="replace")
        try:
            return code, json.loads(text)
        except json.JSONDecodeError:
            return code, text

    def multipart_post(
        self,
        path: str,
        *,
        fields: dict[str, str],
        files: list[tuple[str, str, bytes, str]],
        act_as: str | None = None,
    ) -> tuple[int, Any]:
        boundary = "----dmssell" + uuid.uuid4().hex
        chunks: list[bytes] = []
        for k, v in fields.items():
            chunks.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                    f"{v}\r\n"
                ).encode()
            )
        for field_name, filename, content, mime in files:
            chunks.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{field_name}"; '
                    f'filename="{filename}"\r\n'
                    f"Content-Type: {mime}\r\n\r\n"
                ).encode()
                + content
                + b"\r\n"
            )
        chunks.append(f"--{boundary}--\r\n".encode())
        return self.request(
            "POST",
            path,
            raw_body=b"".join(chunks),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            act_as=act_as,
        )


@dataclass
class SeedCall:
    method: str
    path: str
    note: str = ""


@dataclass
class SeedResult:
    scenario: str
    space_name: str
    space_id: str
    reused: bool
    studio_url: str
    questions: list[dict[str, Any]]
    calls: list[SeedCall] = field(default_factory=list)


def load_bearer(path: Path | None) -> str | None:
    if path is None:
        return None
    text = path.read_text(encoding="utf-8").strip()
    return text or None


def studio_deep_link(
    studio_base: str, space_id: str, persona: str | None = None
) -> str:
    base = studio_base.rstrip("/")
    url = f"{base}/studio?space={space_id}"
    if persona:
        url += f"&persona={persona}"
    return url


def _space_id_from_list(body: Any, name: str) -> str | None:
    if not isinstance(body, dict):
        return None
    for row in body.get("spaces") or []:
        if isinstance(row, dict) and str(row.get("name") or "") == name:
            return str(row.get("id") or "") or None
    return None


def _source_ids_from_people_map(body: Any) -> set[str]:
    if not isinstance(body, dict):
        return set()
    ids: set[str] = set()
    for src in body.get("data_sources") or body.get("sources") or []:
        if isinstance(src, dict) and src.get("source_id"):
            ids.add(str(src["source_id"]))
    return ids


def _require(st: int, body: Any, ok: set[int], label: str) -> None:
    if st not in ok:
        raise RuntimeError(f"{label} failed: {st} {body}")


def ensure_space(
    api: HttpApiClient,
    name: str,
    calls: list[SeedCall],
) -> tuple[str, bool]:
    st, body = api.request("GET", "/v1/spaces")
    calls.append(SeedCall("GET", "/v1/spaces", "list"))
    _require(st, body, {200}, "list spaces")
    existing = _space_id_from_list(body, name)
    if existing:
        return existing, True
    st, body = api.request("POST", "/v1/spaces", json_body={"name": name})
    calls.append(SeedCall("POST", "/v1/spaces", f"create {name}"))
    _require(st, body, {201}, f"create space {name}")
    return str(body["space"]["id"]), False


def _upsert_people(
    api: HttpApiClient,
    space_id: str,
    people: tuple[dict[str, Any], ...],
    calls: list[SeedCall],
) -> None:
    path = f"/v1/spaces/{space_id}/people"
    for person in people:
        st, body = api.request("POST", path, json_body=person)
        calls.append(SeedCall("POST", path, f"person {person['person_id']}"))
        _require(st, body, {200, 201}, f"person {person['person_id']}")


def _logical_bronze_table(body: Any, fallback: str) -> str:
    """Prefer ingest-batch grouped table names over a hardcoded bronze stem."""
    if not isinstance(body, dict):
        return fallback

    def _qual(name: object) -> str:
        text = str(name)
        return text if text.startswith("bronze.") else f"bronze.{text}"

    logical = body.get("logical_tables") or []
    if logical and isinstance(logical[0], dict) and logical[0].get("table"):
        return _qual(logical[0]["table"])
    for item in body.get("files") or []:
        if not isinstance(item, dict):
            continue
        name = item.get("logical_table") or item.get("table")
        if name:
            return _qual(name)
    if body.get("table"):
        return _qual(body["table"])
    return fallback


def _register_inplace(
    api: HttpApiClient,
    space_id: str,
    payload: dict[str, Any],
    *,
    act_as: str,
    calls: list[SeedCall],
) -> None:
    path = f"/v1/spaces/{space_id}/inplace-sources"
    st, body = api.request("POST", path, json_body=payload, act_as=act_as)
    calls.append(SeedCall("POST", path, payload.get("source_id", "")))
    _require(st, body, {200, 201}, f"inplace {payload.get('source_id')}")


def _map_source(
    api: HttpApiClient,
    space_id: str,
    payload: dict[str, Any],
    *,
    act_as: str,
    calls: list[SeedCall],
) -> None:
    path = f"/v1/spaces/{space_id}/data-sources"
    st, body = api.request("POST", path, json_body=payload, act_as=act_as)
    calls.append(SeedCall("POST", path, payload.get("source_id", "")))
    _require(st, body, {200, 201}, f"map source {payload.get('source_id')}")


def _derive_ontology(
    api: HttpApiClient, space_id: str, calls: list[SeedCall]
) -> None:
    path = f"/v1/spaces/{space_id}/ontology/derive"
    st, body = api.request("POST", path, json_body={})
    calls.append(SeedCall("POST", path, "derive"))
    _require(st, body, {200}, "ontology derive")


def _people_map(
    api: HttpApiClient,
    space_id: str,
    as_of: str,
    *,
    act_as: str,
    calls: list[SeedCall],
) -> Any:
    path = f"/v1/spaces/{space_id}/people-map?as_of_date={as_of}"
    st, body = api.request("GET", path, act_as=act_as)
    calls.append(SeedCall("GET", path, "people-map"))
    return body if st == 200 else {}


def seed_pharmacy_space(
    api: HttpApiClient,
    work_dir: Path,
    *,
    studio_base: str = DEFAULT_STUDIO_BASE,
    space_name: str = PHARMACY_SPACE_NAME,
) -> SeedResult:
    calls: list[SeedCall] = []
    st, hbody = api.request("GET", "/health")
    calls.append(SeedCall("GET", "/health", "health"))
    _require(st, hbody, {200}, "health")
    space_id, reused = ensure_space(api, space_name, calls)
    _upsert_people(api, space_id, PHARMA_PEOPLE, calls)

    pdir = work_dir / "pharmacy"
    pdir.mkdir(parents=True, exist_ok=True)
    erp_path = (pdir / "pharma_erp.sqlite").resolve()
    seed_pharma_erp_sqlite(erp_path)
    _register_inplace(
        api,
        space_id,
        {
            "source_id": "src_pharma_erp",
            "alias": "pharma_erp",
            "name": "Seri Medika ERP POS & Purchase Orders DB",
            "kind": "sqlite",
            "database": str(erp_path),
            "owner_person_id": "nur_aisyah_hq",
            "query_person_ids": ["nur_aisyah_hq", "jason_lim_fin"],
            "location": "Shah Alam HQ",
            "description": "In-place SQLite POS sell-out, purchase orders, branches, SKU.",
            "verify_connection": True,
        },
        act_as="nur_aisyah_hq",
        calls=calls,
    )
    fin_path = (pdir / "pharma_finance.duckdb").resolve()
    seed_pharma_finance_duckdb(fin_path)
    _register_inplace(
        api,
        space_id,
        {
            "source_id": "src_pharma_finance",
            "alias": "pharma_finance",
            "name": "Finance Distributor AP & Rebates",
            "kind": "duckdb",
            "database": str(fin_path),
            "owner_person_id": "jason_lim_fin",
            "query_person_ids": ["jason_lim_fin", "nur_aisyah_hq"],
            "location": "Kuala Lumpur HQ",
            "description": "Restricted wholesale distributor invoices and supplier rebates.",
            "verify_connection": True,
        },
        act_as="jason_lim_fin",
        calls=calls,
    )

    pmap = _people_map(
        api, space_id, PHARMA_AS_OF, act_as="nur_aisyah_hq", calls=calls
    )
    known = _source_ids_from_people_map(pmap)
    wb_map = build_pharma_branch_workbooks()
    if "src_hq_branch_stock" not in known:
        hq_files = [
            (
                "files",
                f"branch_stock_wh{idx}.xlsx",
                wb_map[f"branch_stock_wh{idx}.xlsx"],
                XLSX_MIME,
            )
            for idx in sorted(REPORTED_BRANCH_BATCHES)
        ]
        bst, bbody = api.multipart_post(
            "/v1/studio/ingest-batch",
            fields={"space_id": space_id},
            files=hq_files,
            act_as="nur_aisyah_hq",
        )
        calls.append(SeedCall("POST", "/v1/studio/ingest-batch", "hq stock"))
        _require(bst, bbody, {200}, "pharmacy HQ stock ingest")
    _map_source(
        api,
        space_id,
        {
            "source_id": "src_hq_branch_stock",
            "name": "HQ Consolidated Weekly Branch Stock (6 Branches)",
            "kind": "xlsx",
            "owner_person_id": "nur_aisyah_hq",
            "location": "Shah Alam HQ",
            "tables": ["bronze.branch_stock"],
            "query_person_ids": ["nur_aisyah_hq", "jason_lim_fin"],
            "origin_uri": "branch_stock_wh1..wh6.xlsx#Stock",
            "description": "Grouped batch and expiry stock across 6 reported branches.",
            "in_place": False,
        },
        act_as="nur_aisyah_hq",
        calls=calls,
    )
    branch_registers = (
        (
            "src_branch_pj_ss2",
            "pj_ss2_register.xlsx",
            "PJ SS2 Branch Batch Register",
            "siti_pj",
            "Petaling Jaya",
        ),
        (
            "src_branch_pg_georgetown",
            "pg_georgetown_register.xlsx",
            "George Town Branch Batch Register",
            "kavitha_pg",
            "Penang",
        ),
    )
    for src_id, fname, label, owner_id, loc in branch_registers:
        if src_id not in known:
            ust, ubody = api.multipart_post(
                "/v1/studio/ingest",
                fields={"space_id": space_id},
                files=[("file", fname, wb_map[fname], XLSX_MIME)],
                act_as=owner_id,
            )
            calls.append(SeedCall("POST", "/v1/studio/ingest", fname))
            _require(ust, ubody, {200}, f"pharmacy ingest {fname}")
            landed = str(ubody["table"])
        else:
            landed = (
                "bronze.pj_ss2_register_Batches"
                if "pj" in src_id
                else "bronze.pg_georgetown_register_Batches"
            )
        _map_source(
            api,
            space_id,
            {
                "source_id": src_id,
                "name": label,
                "kind": "xlsx",
                "owner_person_id": owner_id,
                "location": loc,
                "tables": [landed],
                "query_person_ids": [owner_id, "nur_aisyah_hq", "jason_lim_fin"],
                "origin_uri": f"{fname}#Batches",
                "description": f"Branch-scoped batch and expiry register for {loc}.",
                "in_place": False,
            },
            act_as="nur_aisyah_hq",
            calls=calls,
        )

    for req in PHARMA_REQUESTS:
        rpath = f"/v1/spaces/{space_id}/data-requests"
        rst, rbody = api.request(
            "POST",
            rpath,
            json_body={
                "request_id": req["request_id"],
                "title": req["title"],
                "description": req["description"],
                "target_person_id": req["target_person_id"],
                "source_id": req.get("source_id"),
                "due_date": req["due_date"],
            },
            act_as=req["requested_by"],
        )
        calls.append(SeedCall("POST", rpath, req["request_id"]))
        if rst not in {200, 201}:
            # Reuse: request_id may already exist.
            continue
        if req["status"] == "received":
            api.request(
                "PATCH",
                f"/v1/spaces/{space_id}/data-requests/{req['request_id']}",
                json_body={"status": "received", "source_id": req.get("source_id")},
                act_as=req["requested_by"],
            )
            calls.append(
                SeedCall(
                    "PATCH",
                    f"/v1/spaces/{space_id}/data-requests/{req['request_id']}",
                    "received",
                )
            )

    _derive_ontology(api, space_id, calls)
    truth = compute_pharma_ground_truth(pdir)
    questions = [
        {
            "qid": q.qid,
            "actor": q.actor,
            "question": q.question,
            "description": q.description,
            "expect_abstain_reason": q.expect_abstain_reason,
            "expected_rows": truth.get(q.gold_id, []),
        }
        for q in PHARMA_SELL_DEMO_QUESTIONS
    ]
    return SeedResult(
        scenario="pharmacy",
        space_name=space_name,
        space_id=space_id,
        reused=reused,
        studio_url=studio_deep_link(studio_base, space_id, "nur_aisyah_hq"),
        questions=questions,
        calls=calls,
    )


def seed_distributor_space(
    api: HttpApiClient,
    work_dir: Path,
    *,
    studio_base: str = DEFAULT_STUDIO_BASE,
    space_name: str = DISTRIBUTOR_SPACE_NAME,
) -> SeedResult:
    calls: list[SeedCall] = []
    st, hbody = api.request("GET", "/health")
    calls.append(SeedCall("GET", "/health", "health"))
    _require(st, hbody, {200}, "health")
    space_id, reused = ensure_space(api, space_name, calls)
    _upsert_people(api, space_id, DIST_PEOPLE, calls)

    ddir = work_dir / "distributor"
    ddir.mkdir(parents=True, exist_ok=True)
    erp_path = (ddir / "dist_erp.sqlite").resolve()
    seed_distributor_erp_sqlite(erp_path)
    hq_query = ["aina_hq", "marcus_fin", "roslan_sa", "priya_pg", "johan_jb"]
    _register_inplace(
        api,
        space_id,
        {
            "source_id": "src_dist_erp",
            "alias": "dist_erp",
            "name": "Sinar Medisupply ERP Sales and Inventory",
            "kind": "sqlite",
            "database": str(erp_path),
            "owner_person_id": "aina_hq",
            "query_person_ids": hq_query,
            "location": "Shah Alam HQ",
            "description": "In-place SQLite orders, lines, deliveries, SKUs, customers.",
            "verify_connection": True,
        },
        act_as="aina_hq",
        calls=calls,
    )
    fin_path = (ddir / "dist_finance.duckdb").resolve()
    seed_distributor_finance_duckdb(fin_path)
    _register_inplace(
        api,
        space_id,
        {
            "source_id": "src_dist_finance",
            "alias": "dist_finance",
            "name": "Finance AR Ledger and Invoices",
            "kind": "duckdb",
            "database": str(fin_path),
            "owner_person_id": "marcus_fin",
            "query_person_ids": ["marcus_fin", "aina_hq"],
            "location": "Kuala Lumpur HQ",
            "description": "Restricted customer invoices and AR aging.",
            "verify_connection": True,
        },
        act_as="marcus_fin",
        calls=calls,
    )

    pmap = _people_map(api, space_id, DIST_AS_OF, act_as="aina_hq", calls=calls)
    known = _source_ids_from_people_map(pmap)
    wb_map = build_distributor_workbooks()
    if "src_dist_wh_stock" not in known:
        stock_files = [
            (
                "files",
                stock_filename(month),
                wb_map[stock_filename(month)],
                XLSX_MIME,
            )
            for month in STOCK_MONTHS
        ]
        bst, bbody = api.multipart_post(
            "/v1/studio/ingest-batch",
            fields={"space_id": space_id},
            files=stock_files,
            act_as="aina_hq",
        )
        calls.append(SeedCall("POST", "/v1/studio/ingest-batch", "warehouse stock"))
        _require(bst, bbody, {200}, "distributor warehouse stock ingest")
        stock_table = _logical_bronze_table(bbody, "bronze.warehouse_stock")
    else:
        stock_table = "bronze.warehouse_stock"
    _map_source(
        api,
        space_id,
        {
            "source_id": "src_dist_wh_stock",
            "name": "Monthly Warehouse Stock Files",
            "kind": "xlsx",
            "owner_person_id": "aina_hq",
            "location": "Shah Alam HQ",
            "tables": [stock_table],
            "query_person_ids": hq_query,
            "origin_uri": "warehouse_stock_october..december_2026.xlsx#Sheet1",
            "description": "Date-suffixed monthly warehouse stock across three DCs.",
            "in_place": False,
        },
        act_as="aina_hq",
        calls=calls,
    )
    if "src_dist_central_sales" not in known:
        ust, ubody = api.multipart_post(
            "/v1/studio/ingest",
            fields={"space_id": space_id},
            files=[
                (
                    "file",
                    CENTRAL_SALES_FILENAME,
                    wb_map[CENTRAL_SALES_FILENAME],
                    XLSX_MIME,
                )
            ],
            act_as="amirul_central",
        )
        calls.append(SeedCall("POST", "/v1/studio/ingest", "central territory"))
        _require(ust, ubody, {200}, "central territory ingest")
        landed = _logical_bronze_table(ubody, _CENTRAL_TABLE)
    else:
        landed = _CENTRAL_TABLE
    _map_source(
        api,
        space_id,
        {
            "source_id": "src_dist_central_sales",
            "name": "Central Territory November Sales",
            "kind": "xlsx",
            "owner_person_id": "amirul_central",
            "location": "Petaling Jaya",
            "tables": [landed],
            "query_person_ids": ["amirul_central", "aina_hq"],
            "origin_uri": f"{CENTRAL_SALES_FILENAME}#{CENTRAL_SALES_SHEET}",
            "description": "Central-only billed MYR for the Central sales rep.",
            "in_place": False,
        },
        act_as="aina_hq",
        calls=calls,
    )

    _derive_ontology(api, space_id, calls)
    truth = compute_distributor_ground_truth(ddir)
    questions = [
        {
            "qid": q.qid,
            "actor": q.actor,
            "question": q.question,
            "description": q.description,
            "expect_abstain_reason": q.expect_abstain_reason,
            "expected_rows": truth.get(q.gold_id, []),
        }
        for q in DIST_DEMO_QUESTIONS
    ]
    return SeedResult(
        scenario="distributor",
        space_name=space_name,
        space_id=space_id,
        reused=reused,
        studio_url=studio_deep_link(studio_base, space_id, "aina_hq"),
        questions=questions,
        calls=calls,
    )


def _format_expected(item: dict[str, Any]) -> str:
    if item.get("expect_abstain_reason"):
        return f"ABSTAIN ({item['expect_abstain_reason']})"
    rows = item.get("expected_rows") or []
    preview = rows[:3]
    extra = f" ... ({len(rows)} rows)" if len(rows) > 3 else f" ({len(rows)} rows)"
    return json.dumps(preview, default=str) + extra


def write_demo_questions_md(path: Path, results: list[SeedResult]) -> None:
    lines = [
        "# Sell demo questions",
        "",
        "Fictional companies only. Expected answers are seed ground truth, not a live model run.",
        "",
    ]
    for res in results:
        lines.append(f"## {res.space_name}")
        lines.append("")
        lines.append(f"- Space id: `{res.space_id}`")
        lines.append(f"- Reused existing Space: {'yes' if res.reused else 'no'}")
        lines.append(f"- Studio: {res.studio_url}")
        lines.append("")
        for idx, item in enumerate(res.questions, start=1):
            lines.append(f"{idx}. **{item['qid']}** (act as `{item['actor']}`)")
            lines.append(f"   {item['question']}")
            lines.append(f"   Expected: {_format_expected(item)}")
            lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def seed_scenarios(
    api: HttpApiClient,
    *,
    scenario: str,
    work_dir: Path,
    studio_base: str,
) -> list[SeedResult]:
    out: list[SeedResult] = []
    if scenario in {"pharmacy", "both"}:
        out.append(seed_pharmacy_space(api, work_dir, studio_base=studio_base))
    if scenario in {"distributor", "both"}:
        out.append(seed_distributor_space(api, work_dir, studio_base=studio_base))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-base", required=True)
    parser.add_argument(
        "--scenario",
        choices=("pharmacy", "distributor", "both"),
        default="both",
    )
    parser.add_argument("--bearer-file", type=Path, default=None)
    parser.add_argument("--studio-base", default=DEFAULT_STUDIO_BASE)
    parser.add_argument("--work-dir", type=Path, default=Path("/tmp/dms-sell-demo"))
    parser.add_argument(
        "--questions-out",
        type=Path,
        default=None,
        help="Markdown path. Default: <work-dir>/demo_questions.md",
    )
    args = parser.parse_args(argv)

    api = HttpApiClient(args.api_base, bearer=load_bearer(args.bearer_file))
    args.work_dir.mkdir(parents=True, exist_ok=True)
    results = seed_scenarios(
        api,
        scenario=args.scenario,
        work_dir=args.work_dir,
        studio_base=args.studio_base,
    )
    qpath = args.questions_out or (args.work_dir / "demo_questions.md")
    write_demo_questions_md(qpath, results)
    for res in results:
        print(f"{res.space_name}: space_id={res.space_id} reused={res.reused}")
        print(f"  Studio: {res.studio_url}")
    print(f"Questions: {qpath}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
