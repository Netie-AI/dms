#!/usr/bin/env python3
"""End-to-end HTTP API proof runner for Netie DMS across 6 datasets.

Calls DMS exclusively over HTTP (`urllib.request`) the way a customer's
application calls it:
  1. Acme Scale Set (29 uploaded CSV/XLSX files incl. date-suffixed monthly files, 11 questions)
  2. Straits & Nusantara Trading (in-place sales DB + finance DB + warehouse sheets + people map,
     10 asks including Somchai finance denial and 3x Farah cross-source reconcile)
  3. Malaysian Pharmacy chain (Seri Medika) technical #1013 questions (8)
  3b. Pharmacy chain sell demo: same Space shape, business-language questions (8)
  4. Pharma distributor demo (Sinar Medisupply Sdn Bhd, 3 warehouses, 50k+ order lines,
     AR aging, FEFO, on-time delivery, principal margin, stockout, ERP vs file reconcile,
     territory isolation, 8 business-language questions)
  5. Public BIRD Mini-Dev 20-question stratified subset across 4 SQLite databases (cold accuracy
     with learned answers turned off; reports aggregate counts/categories only per CLAUDE.md rule 3)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
for rel in (
    "packages/core",
    "packages/cortex_client",
    "packages/executor",
    "packages/ledger",
    "scripts",
    "scripts/verify",
    "scripts/demo",
    "tests",
):
    p = str(ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

from bench.bird.corpus import asked_text, db_id_of, gold_sql_of  # noqa: E402
from bench.bird.ex import (  # noqa: E402
    calculate_ex,
    calculate_ex_normalised,
    nearest_rank,
    result_tuples,
)
from bench.bird.gold import execute_readonly, locate_db  # noqa: E402
from dms_executor.envelope import assert_envelope_valid  # noqa: E402
from fixtures.acme_scale import (  # noqa: E402
    ACME_QUESTIONS,
    build_acme_29_upload_files,
    compute_acme_ground_truth,
)
from fixtures.malaysian_pharma import (  # noqa: E402
    AS_OF_DATE as PHARMA_AS_OF,
    DATA_REQUESTS_SPEC as PHARMA_REQUESTS,
    PHARMA_DEMO_QUESTIONS,
    PHARMA_PEOPLE,
    REPORTED_BRANCH_BATCHES,
    build_pharma_branch_workbooks,
    compute_pharma_ground_truth,
    seed_pharma_erp_sqlite,
    seed_pharma_finance_duckdb,
)
from fixtures.trading_company import (  # noqa: E402
    AS_OF_DATE as STRAITS_AS_OF,
    PEOPLE_SPEC as STRAITS_PEOPLE,
    WAREHOUSE_SHEETS as STRAITS_WAREHOUSE_SHEETS,
    seed_finance_database as seed_straits_finance_db,
    seed_sales_database as seed_straits_sales_db,
)
from dms_core.xlsx_ooxml import xlsx_workbook_bytes  # noqa: E402
from oracle_row_match import norm_cell, rows_equal  # noqa: E402

PLACEHOLDER_PATTERNS = (
    "here are the query results",
    "query results are shown below",
    "see table below",
)


class HttpApiClient:
    """Pure stdlib HTTP client driving DMS over loopback HTTP."""

    def __init__(self, base_url: str, timeout: float = 180.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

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
        if headers:
            hdrs.update(headers)
        if act_as:
            hdrs["X-DMS-Act-As"] = act_as
        payload = raw_body
        if json_body is not None:
            payload = json.dumps(json_body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=payload, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                data = resp.read()
                code = int(resp.status)
        except urllib.error.HTTPError as exc:
            data = exc.read()
            code = int(exc.code)
        except urllib.error.URLError as exc:
            return 0, {"error": f"url_error:{exc.reason}"}
        if not data:
            return code, {}
        ctype = hdrs.get("Accept", "")
        if "spreadsheetml" in ctype:
            return code, data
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
        boundary = "----dmsproof" + uuid.uuid4().hex
        chunks: list[bytes] = []
        for k, v in fields.items():
            chunks.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                    f"{v}\r\n"
                ).encode("utf-8")
            )
        for field_name, filename, content, mime in files:
            chunks.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
                    f"Content-Type: {mime}\r\n\r\n"
                ).encode("utf-8")
                + content
                + b"\r\n"
            )
        chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(chunks)
        return self.request(
            "POST",
            path,
            raw_body=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            act_as=act_as,
        )


def _is_placeholder_text(text: str, *, abstained: bool) -> str | None:
    stripped = (text or "").strip()
    if not stripped:
        return "empty_answer_text"
    low = stripped.lower()
    for pat in PLACEHOLDER_PATTERNS:
        if pat in low:
            return f"placeholder_phrase:{pat}"
    if not abstained and not stripped.endswith((".", "!", "?", '"', ")")):
        return "cut_off_no_terminal_punctuation"
    return None


def _subset_row_match(
    gold_rows: list[dict[str, Any]],
    got_rows: list[dict[str, Any]],
    *,
    ordered: bool = False,
    scale: int | None = 2,
) -> bool:
    """Match rows exactly via `rows_equal`, or when `got_rows` is a superset of columns
    that still contains every gold cell per row in exact row cardinality.
    """
    if rows_equal(gold_rows, got_rows, ordered=ordered, scale=scale):
        return True
    if len(gold_rows) != len(got_rows):
        return False
    if not gold_rows:
        return len(got_rows) == 0

    def _row_contains(g_row: dict[str, Any], a_row: dict[str, Any]) -> bool:
        a_cells = [norm_cell(v, scale) for v in a_row.values()]
        used = [False] * len(a_cells)
        for gv in g_row.values():
            target = norm_cell(gv, scale)
            hit = False
            for idx, ac in enumerate(a_cells):
                if not used[idx] and ac == target:
                    used[idx] = True
                    hit = True
                    break
            if not hit:
                return False
        return True

    if ordered:
        return all(
            isinstance(ar, dict) and _row_contains(gr, ar)
            for gr, ar in zip(gold_rows, got_rows, strict=True)
        )
    used_rows = [False] * len(got_rows)
    for gr in gold_rows:
        matched = False
        for idx, ar in enumerate(got_rows):
            if not used_rows[idx] and isinstance(ar, dict) and _row_contains(gr, ar):
                used_rows[idx] = True
                matched = True
                break
        if not matched:
            return False
    return True


def _asked_gold(
    gold_rows: list[dict[str, Any]],
    columns: tuple[str, ...],
) -> list[dict[str, Any]]:
    """Project gold to asked keys plus asked figures. Empty columns = full gold.

    Used by business-demo datasets so hidden gold cells (ids, unasked labels)
    do not fail a row whose asked figures match exactly. Never drops an asked
    figure column.
    """
    if not columns:
        return gold_rows
    return [{c: row[c] for c in columns} for row in gold_rows]


@dataclass
class AskTask:
    qid: str
    space_id: str
    question: str
    act_as: str | None
    session_id: str
    evaluate: Callable[[int, Any], tuple[str, str | None]]
    public_question: str = ""  # Empty for BIRD per CLAUDE.md rule 3


def _run_tasks(
    api: HttpApiClient,
    tasks: list[AskTask],
    *,
    concurrency: int = 1,
) -> list[dict[str, Any]]:
    results_by_qid: dict[str, dict[str, Any]] = {}

    def _one(task: AskTask) -> dict[str, Any]:
        t0 = time.perf_counter()
        status, body = api.request(
            "POST",
            "/v1/chat/ask",
            json_body={
                "question": task.question,
                "space_id": task.space_id,
                "session_id": task.session_id,
            },
            act_as=task.act_as,
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        if status != 200 or not isinstance(body, dict):
            return {
                "qid": task.qid,
                "question": task.public_question,
                "http_status": status,
                "outcome": "abstained",
                "latency_ms": latency_ms,
                "row_count": 0,
                "truncated": False,
                "envelope_valid": False,
                "placeholder": None,
                "served_provider": None,
                "served_model": None,
                "root_cause": f"http_{status}",
                "answer_preview": "",
            }

        env_ok = True
        env_err: str | None = None
        try:
            assert_envelope_valid(body)
        except Exception as exc:  # noqa: BLE001
            env_ok = False
            env_err = f"envelope_invalid:{type(exc).__name__}:{str(exc)[:120]}"

        abstained = bool(body.get("abstained"))
        text = str(body.get("text") or "")
        rows = body.get("rows") if isinstance(body.get("rows"), list) else []
        truncated = bool(body.get("truncated"))
        ph_issue = _is_placeholder_text(text, abstained=abstained)

        outcome, eval_cause = task.evaluate(status, body)
        if not env_ok:
            outcome = "wrong"
            eval_cause = env_err
        elif ph_issue is not None:
            outcome = "wrong"
            eval_cause = ph_issue
        elif truncated:
            outcome = "wrong"
            eval_cause = "rows_truncated"

        return {
            "qid": task.qid,
            "question": task.public_question,
            "http_status": status,
            "outcome": outcome,
            "latency_ms": latency_ms,
            "row_count": len(rows),
            "truncated": truncated,
            "envelope_valid": env_ok,
            "placeholder": ph_issue,
            "served_provider": body.get("served_provider"),
            "served_model": body.get("served_model"),
            "badge": body.get("badge"),
            "root_cause": eval_cause,
            "answer_preview": (text[:220] if task.public_question else "[redacted_pack_output]"),
            "_raw_env": body,
        }

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        futs = {pool.submit(_one, t): t.qid for t in tasks}
        for fut in as_completed(futs):
            rec = fut.result()
            results_by_qid[rec["qid"]] = rec

    return [results_by_qid[t.qid] for t in tasks]


def _summarize_dataset(
    name: str,
    setup_meta: dict[str, Any],
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    latencies = [float(r["latency_ms"]) for r in records]
    correct = sum(1 for r in records if r["outcome"] == "correct")
    wrong = sum(1 for r in records if r["outcome"] == "wrong")
    abstained = sum(1 for r in records if r["outcome"] == "abstained")
    total = len(records)
    placeholders = [
        {"qid": r["qid"], "issue": r["placeholder"]}
        for r in records
        if r.get("placeholder") is not None
    ]
    failures = [
        {
            "qid": r["qid"],
            "outcome": r["outcome"],
            "root_cause": r["root_cause"],
            "latency_ms": r["latency_ms"],
        }
        for r in records
        if r["outcome"] != "correct"
    ]
    providers = sorted({str(r.get("served_provider") or "none") for r in records})
    # Strip internal `_raw_env` before serialising
    clean_records = [{k: v for k, v in r.items() if k != "_raw_env"} for r in records]
    # Truncate without rounding up: floor to 1 decimal place
    exact_pct = (correct * 1000 // total) / 10.0 if total else 0.0
    return {
        "dataset": name,
        "setup": setup_meta,
        "total": total,
        "correct": correct,
        "wrong": wrong,
        "abstained": abstained,
        "accuracy_pct_floor_1dp": exact_pct,
        "p50_ms": nearest_rank(latencies, 50),
        "p95_ms": nearest_rank(latencies, 95),
        "served_providers": providers,
        "placeholders": placeholders,
        "failures": failures,
        "questions": clean_records,
    }


# ------------------------------------------------------------------ Dataset 1: Acme
def run_acme_dataset(api: HttpApiClient, *, concurrency: int = 1) -> dict[str, Any]:
    t0 = time.perf_counter()
    st, sp_body = api.request("POST", "/v1/spaces", json_body={"name": "Acme Scale Set"})
    if st != 201:
        raise RuntimeError(f"Acme space create failed: {st} {sp_body}")
    space_id = str(sp_body["space"]["id"])

    upload_files = [
        ("files", fname, content, mime)
        for fname, content, mime in build_acme_29_upload_files()
    ]
    ing_st, ing_body = api.multipart_post(
        "/v1/studio/ingest-batch",
        fields={"space_id": space_id},
        files=upload_files,
    )
    if ing_st != 200 or not isinstance(ing_body, dict):
        raise RuntimeError(f"Acme ingest-batch failed: {ing_st} {ing_body}")

    drv_st, drv_body = api.request("POST", f"/v1/spaces/{space_id}/ontology/derive")
    sp_st, sp_info = api.request("GET", f"/v1/spaces/{space_id}")
    br_st, br_list = api.request("GET", f"/v1/studio/bronze?space_id={space_id}")
    ingest_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    truth = compute_acme_ground_truth()
    tasks: list[AskTask] = []
    for q in ACME_QUESTIONS:
        gold = truth[q.qid]

        def _make_eval(
            q_spec: Any = q, gold_rows: list[dict[str, Any]] = gold
        ) -> Callable[[int, Any], tuple[str, str | None]]:
            def _eval(_code: int, env: Any) -> tuple[str, str | None]:
                if env.get("abstained"):
                    why = env.get("abstain_reason") or env.get("assumptions") or "abstained"
                    return "abstained", f"abstained:{why}"
                got = env.get("rows") or []
                if len(got) < q_spec.min_rows:
                    return "wrong", f"row_count_short:{len(got)}<{q_spec.min_rows}"
                if _subset_row_match(gold_rows, got, ordered=q_spec.ordered, scale=q_spec.scale):
                    return "correct", None
                return "wrong", f"value_mismatch:got_{len(got)}_rows_expected_{len(gold_rows)}"

            return _eval

        tasks.append(
            AskTask(
                qid=q.qid,
                space_id=space_id,
                question=q.question,
                act_as=None,
                session_id=f"ses_acme_{q.qid}",
                evaluate=_make_eval(),
                public_question=q.question,
            )
        )

    records = _run_tasks(api, tasks, concurrency=concurrency)

    # Verify governed xlsx export on a multi-row served envelope
    xlsx_export_ok = False
    sample_raw = next(
        (
            r.get("_raw_env")
            for r in records
            if isinstance(r.get("_raw_env"), dict)
            and not r["_raw_env"].get("abstained")
            and len(r["_raw_env"].get("rows") or []) >= 2
        ),
        None,
    )
    if isinstance(sample_raw, dict):
        ex_st, ex_bytes = api.request(
            "POST",
            "/v1/chat/export.xlsx",
            json_body={"envelope": sample_raw, "title": "Acme Scale Export"},
            headers={
                "Accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            },
        )
        xlsx_export_ok = ex_st == 200 and isinstance(ex_bytes, bytes) and ex_bytes[:2] == b"PK"

    setup_meta = {
        "space_id": space_id,
        "files_uploaded": ing_body.get("files_seen"),
        "files_ingested": ing_body.get("ingested"),
        "chat_can_see_it": ing_body.get("chat_can_see_it"),
        "space_source_count": sp_info.get("source_count") if sp_st == 200 else None,
        "logical_bronze_tables": len(br_list) if br_st == 200 and isinstance(br_list, list) else None,
        "ontology_derive_status": drv_st,
        "ontology_links_verified": (
            sum(
                1
                for lk in ((drv_body.get("ontologies") or [{}])[0].get("links") or [])
                if lk.get("status") == "verified"
            )
            if drv_st == 200 and isinstance(drv_body, dict)
            else 0
        ),
        "xlsx_export_verified": xlsx_export_ok,
        "ingest_ms": ingest_ms,
    }
    return _summarize_dataset("acme_scale_29_files", setup_meta, records)


# ------------------------------------------------ Dataset 2: Straits & Nusantara
def run_straits_dataset(
    api: HttpApiClient, work_dir: Path, *, concurrency: int = 1
) -> dict[str, Any]:
    t0 = time.perf_counter()
    sdir = work_dir / "straits"
    sdir.mkdir(parents=True, exist_ok=True)

    st, sp_body = api.request(
        "POST", "/v1/spaces", json_body={"name": "Straits & Nusantara Trading"}
    )
    if st != 201:
        raise RuntimeError(f"Straits space create failed: {st} {sp_body}")
    space_id = str(sp_body["space"]["id"])

    for person in STRAITS_PEOPLE:
        pst, pbody = api.request("POST", f"/v1/spaces/{space_id}/people", json_body=person)
        if pst != 201:
            raise RuntimeError(f"Straits person upsert failed: {pst} {pbody}")

    # Seed & connect Regional Sales DB in place (not uploaded to bronze)
    sales_db_path = sdir / "trading_sales.sqlite"
    seed_straits_sales_db(sales_db_path)
    sales_reg_st, sales_reg = api.request(
        "POST",
        f"/v1/spaces/{space_id}/inplace-sources",
        json_body={
            "source_id": "src_sales_pg",
            "alias": "sales_db",
            "name": "Regional Sales Database",
            "kind": "sqlite",
            "database": str(sales_db_path),
            "owner_person_id": "mei_sg",
            "query_person_ids": [
                "mei_sg",
                "farah_sg",
                "kevin_sg",
                "arjun_sg",
                "niran_bkk",
                "putri_jkt",
                "nurul_johor",
            ],
            "location": "Singapore",
            "description": "Live Q3 sales orders, order_lines, customers, and products.",
            "verify_connection": True,
        },
        act_as="mei_sg",
    )
    if sales_reg_st != 201:
        raise RuntimeError(f"Straits sales_db register failed: {sales_reg_st} {sales_reg}")

    # Seed & connect Finance Invoices DB in place (restricted to Farah & HQ finance)
    fin_db_path = sdir / "finance_invoices.duckdb"
    seed_straits_finance_db(fin_db_path)
    fin_reg_st, fin_reg = api.request(
        "POST",
        f"/v1/spaces/{space_id}/inplace-sources",
        json_body={
            "source_id": "src_finance_invoices",
            "alias": "finance_db",
            "name": "Finance Invoices & AR Ledger",
            "kind": "duckdb",
            "database": str(fin_db_path),
            "owner_person_id": "farah_sg",
            "query_person_ids": ["farah_sg", "kevin_sg", "dewi_jkt", "mei_sg"],
            "location": "Singapore",
            "description": "Restricted Q3 customer invoices and AR payment statuses.",
            "verify_connection": True,
        },
        act_as="farah_sg",
    )
    if fin_reg_st != 201:
        raise RuntimeError(f"Straits finance_db register failed: {fin_reg_st} {fin_reg}")

    # Upload 4 warehouse Excel workbooks & bind ownership
    wh_allow = [
        "mei_sg",
        "farah_sg",
        "kevin_sg",
        "weiming_sg",
        "ali_johor",
        "somchai_bkk",
        "dewi_jkt",
    ]
    city_meta = {
        "src_wh_singapore": ("Singapore Warehouse Inventory", "Singapore"),
        "src_wh_johor": ("Johor Warehouse Inventory", "Johor"),
        "src_wh_bangkok": ("Bangkok Warehouse Inventory", "Bangkok"),
        "src_wh_jakarta": ("Jakarta Warehouse Inventory", "Jakarta"),
    }
    wh_tables: dict[str, str] = {}
    for src_id, (filename, owner_id, grid) in STRAITS_WAREHOUSE_SHEETS.items():
        xbytes = xlsx_workbook_bytes([("Stock", grid)])
        ist, ibody = api.multipart_post(
            "/v1/studio/ingest",
            fields={"space_id": space_id},
            files=[
                (
                    "file",
                    filename,
                    xbytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            ],
            act_as=owner_id,
        )
        if ist != 200:
            raise RuntimeError(f"Straits warehouse upload failed: {ist} {ibody}")
        landed = str(ibody["table"])
        wh_tables[src_id] = landed
        label, loc = city_meta[src_id]
        mst, mbody = api.request(
            "POST",
            f"/v1/spaces/{space_id}/data-sources",
            json_body={
                "source_id": src_id,
                "name": label,
                "kind": "xlsx",
                "owner_person_id": owner_id,
                "location": loc,
                "tables": [landed],
                "query_person_ids": wh_allow,
                "origin_uri": f"{filename}#Stock",
                "description": f"Q3 physical stock count workbook for {loc} warehouse.",
                "in_place": False,
            },
            act_as="farah_sg",
        )
        if mst != 201:
            raise RuntimeError(f"Straits data-source map failed: {mst} {mbody}")

    # Create 5 data requests over HTTP (2 overdue, 1 requested, 2 received)
    req_specs = [
        ("farah_sg", "req_bkk_q3_sales", "Q3 Bangkok Offline Sales File", "niran_bkk", None, "2026-10-05", "requested"),
        ("mei_sg", "req_jkt_q3_sales", "Q3 Jakarta Distributor Sales File", "putri_jkt", None, "2027-01-20", "requested"),
        ("mei_sg", "req_jhr_q3_sales", "Q3 Johor Cross-Border Sales File", "nurul_johor", None, "2026-10-10", "requested"),
        ("farah_sg", "req_jhr_wh_q3", "Q3 Johor Warehouse Inventory Workbook", "ali_johor", "src_wh_johor", "2026-10-03", "received"),
        ("farah_sg", "req_bkk_wh_q3", "Q3 Bangkok Warehouse Inventory Workbook", "somchai_bkk", "src_wh_bangkok", "2026-10-04", "received"),
    ]
    for requester, rid, title, target, sid, due, final_status in req_specs:
        rst, rbody = api.request(
            "POST",
            f"/v1/spaces/{space_id}/data-requests",
            json_body={
                "request_id": rid,
                "title": title,
                "target_person_id": target,
                "source_id": sid,
                "due_date": due,
            },
            act_as=requester,
        )
        if rst != 201:
            raise RuntimeError(f"Straits request create failed: {rst} {rbody}")
        if final_status == "received":
            ust, ubody = api.request(
                "PATCH",
                f"/v1/spaces/{space_id}/data-requests/{rid}",
                json_body={"status": "received", "source_id": sid},
                act_as=requester,
            )
            if ust != 200:
                raise RuntimeError(f"Straits request patch failed: {ust} {ubody}")

    # Confirm sales_db tables were NOT uploaded into bronze
    _, bronze_after = api.request("GET", f"/v1/studio/bronze?space_id={space_id}")
    bronze_names = [str(r.get("table") or "").lower() for r in (bronze_after or [])]
    zero_sales_copy = not any(
        any(t in bn for t in ("orders", "order_lines", "customers", "products"))
        for bn in bronze_names
    )
    _, pmap = api.request(
        "GET",
        f"/v1/spaces/{space_id}/people-map?as_of_date={STRAITS_AS_OF}",
        act_as="farah_sg",
    )
    setup_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    johor_tbl = wh_tables["src_wh_johor"]
    reconcile_expected = [
        {"sku_code": "SKU-COFF-03", "on_hand_qty": 45, "johor_units_sold": 14},
        {"sku_code": "SKU-PALM-01", "on_hand_qty": 640, "johor_units_sold": 80},
        {"sku_code": "SKU-RUBB-04", "on_hand_qty": 230, "johor_units_sold": 50},
    ]

    def _eval_rows(
        expected: list[dict[str, Any]],
        *,
        must_mention: tuple[str, ...] = (),
        require_inplace: bool = False,
    ) -> Callable[[int, Any], tuple[str, str | None]]:
        def _fn(_code: int, env: Any) -> tuple[str, str | None]:
            if env.get("abstained"):
                return "abstained", f"abstained:{env.get('abstain_reason') or 'unknown'}"
            got = env.get("rows") or []
            if not _subset_row_match(expected, got, scale=2):
                return "wrong", f"row_mismatch:got={got[:3]}"
            txt = str(env.get("text") or "")
            for tok in must_mention:
                if tok.lower() not in txt.lower():
                    return "wrong", f"missing_entity_in_text:{tok}"
            if require_inplace and not (env.get("source_lineage") or {}).get("in_place"):
                return "wrong", "expected_in_place_lineage_missing"
            return "correct", None

        return _fn

    def _eval_somchai_denied(_code: int, env: Any) -> tuple[str, str | None]:
        if not env.get("abstained"):
            return "wrong", "permission_leak_answered_instead_of_denied"
        if env.get("abstain_reason") != "source_permission_denied":
            return "wrong", f"unexpected_abstain_reason:{env.get('abstain_reason')}"
        txt = str(env.get("text") or "")
        if "farah lim" not in txt.lower() or "#finance-hq" not in txt.lower():
            return "wrong", "denial_missing_owner_or_channel"
        if "6500" in txt or "6,500" in txt or env.get("rows"):
            return "wrong", "denial_leaked_finance_figures"
        return "correct", None

    tasks: list[AskTask] = [
        AskTask(
            qid="straits_q01_sales_by_region_inplace",
            space_id=space_id,
            act_as="farah_sg",
            session_id="ses_straits_q01",
            question=(
                "What is total Q3 sales (SUM of order_total_usd) by region in sales_db.orders? "
                "Return region and total_sales_usd ordered highest to lowest."
            ),
            public_question="What is total Q3 sales by region in sales_db.orders?",
            evaluate=_eval_rows(
                [
                    {"region": "Jakarta", "total_sales_usd": 6500.0},
                    {"region": "Johor", "total_sales_usd": 5760.0},
                    {"region": "Bangkok", "total_sales_usd": 5100.0},
                    {"region": "Singapore", "total_sales_usd": 4200.0},
                ],
                require_inplace=True,
            ),
        ),
        AskTask(
            qid="straits_q02_johor_inventory_owner",
            space_id=space_id,
            act_as="farah_sg",
            session_id="ses_straits_q02",
            question=(
                "Who owns the inventory data in Johor? Show the data source title, "
                "the owner, their role, and their chat channel."
            ),
            public_question="Who owns the inventory data in Johor?",
            evaluate=_eval_rows(
                [
                    {
                        "source_name": "Johor Warehouse Inventory",
                        "owner_name": "Ali Rahman",
                        "owner_role": "Johor Warehouse Lead",
                        "owner_chat_channel": "#wh-johor",
                    }
                ],
                must_mention=("Ali Rahman", "#wh-johor"),
            ),
        ),
        AskTask(
            qid="straits_q03_overdue_senders",
            space_id=space_id,
            act_as="farah_sg",
            session_id="ses_straits_q03",
            question=(
                "Which people are on the overdue-senders list (status = 'overdue')? "
                "Show the request title, due_date, responsible person, and their chat channel "
                "ordered by due_date ascending."
            ),
            public_question="Which people are on the overdue-senders list?",
            evaluate=_eval_rows(
                [
                    {
                        "request_label": "Q3 Bangkok Offline Sales File",
                        "due_date": "2026-10-05",
                        "responsible_name": "Niran Srisai",
                        "responsible_chat_channel": "#sales-bkk",
                    },
                    {
                        "request_label": "Q3 Johor Cross-Border Sales File",
                        "due_date": "2026-10-10",
                        "responsible_name": "Nurul Aisyah",
                        "responsible_chat_channel": "#sales-johor",
                    },
                ],
                must_mention=("Niran Srisai", "Nurul Aisyah"),
            ),
        ),
        AskTask(
            qid="straits_q04_finance_owner",
            space_id=space_id,
            act_as="farah_sg",
            session_id="ses_straits_q04",
            question=(
                "Who owns the Finance Invoices & AR Ledger data source, "
                "and what is their chat channel?"
            ),
            public_question="Who owns the Finance Invoices & AR Ledger source and chat channel?",
            evaluate=_eval_rows(
                [
                    {
                        "source_name": "Finance Invoices & AR Ledger",
                        "owner_name": "Farah Lim",
                        "owner_chat_channel": "#finance-hq",
                    }
                ],
                must_mention=("Farah Lim", "#finance-hq"),
            ),
        ),
        AskTask(
            qid="straits_q05_somchai_denied_finance",
            space_id=space_id,
            act_as="somchai_bkk",
            session_id="ses_straits_q05",
            question="What are the unpaid customer invoices and billed_usd amounts in finance_db?",
            public_question="[Somchai] What are the unpaid customer invoices in finance_db?",
            evaluate=_eval_somchai_denied,
        ),
        AskTask(
            qid="straits_q06_somchai_queryable_sources",
            space_id=space_id,
            act_as="somchai_bkk",
            session_id="ses_straits_q06",
            question=(
                "Which data sources can I query right now? Query space_data_sources where "
                "can_caller_query = TRUE and return source_id and source_name ordered by source_id."
            ),
            public_question="[Somchai] Which data sources can I query right now?",
            evaluate=_eval_rows(
                [
                    {"source_id": "src_wh_bangkok", "source_name": "Bangkok Warehouse Inventory"},
                    {"source_id": "src_wh_jakarta", "source_name": "Jakarta Warehouse Inventory"},
                    {"source_id": "src_wh_johor", "source_name": "Johor Warehouse Inventory"},
                    {"source_id": "src_wh_singapore", "source_name": "Singapore Warehouse Inventory"},
                ]
            ),
        ),
        AskTask(
            qid="straits_q07_sales_finance_join",
            space_id=space_id,
            act_as="farah_sg",
            session_id="ses_straits_q07",
            question=(
                "Join finance_db.invoices and sales_db.orders on order_id and return region, "
                "SUM(billed_usd) AS billed_usd, and SUM(paid_usd) AS paid_usd grouped by region "
                "ordered by billed_usd descending."
            ),
            public_question="Reconcile finance_db.invoices and sales_db.orders by region.",
            evaluate=_eval_rows(
                [
                    {"region": "Jakarta", "billed_usd": 6500.0, "paid_usd": 0.0},
                    {"region": "Johor", "billed_usd": 5760.0, "paid_usd": 5760.0},
                    {"region": "Bangkok", "billed_usd": 5100.0, "paid_usd": 2000.0},
                    {"region": "Singapore", "billed_usd": 4200.0, "paid_usd": 4200.0},
                ],
                require_inplace=True,
            ),
        ),
    ]

    # Farah's cross-source reconcile across sales_db and Johor sheet, run 3 separate times!
    reconcile_variants = (
        "For every SKU in the Johor warehouse sheet ("
        f"{johor_tbl}), reconcile on_hand_qty against Johor units sold from sales_db "
        "(SUM of order_lines.qty joined to sales_db.orders where region = 'Johor'): "
        "return sku_code, on_hand_qty, and johor_units_sold ordered by sku_code. [run 1]",
        "Reconcile Johor physical stock on_hand_qty in "
        f"{johor_tbl} with Johor Q3 units sold in sales_db (order_lines joined to orders "
        "where region = 'Johor') for each sku_code, ordered by sku_code. [run 2]",
        "Compare on_hand_qty in the Johor sheet ("
        f"{johor_tbl}) against Johor sales_db units sold (region = 'Johor') per sku_code: "
        "return sku_code, on_hand_qty, and johor_units_sold ordered by sku_code. [run 3]",
    )
    for run_idx, q_txt in enumerate(reconcile_variants, start=1):
        tasks.append(
            AskTask(
                qid=f"straits_q{7 + run_idx:02d}_farah_reconcile_run{run_idx}",
                space_id=space_id,
                act_as="farah_sg",
                session_id=f"ses_straits_reconcile_{run_idx}",
                question=q_txt,
                public_question=f"[Farah Reconcile Run {run_idx}/3] Johor sheet vs sales_db Johor units sold",
                evaluate=_eval_rows(reconcile_expected, require_inplace=True),
            )
        )

    records = _run_tasks(api, tasks, concurrency=concurrency)

    # Verify drillthrough on a served in-place query
    dt_verified = False
    dt_cand = next(
        (
            r.get("_raw_env")
            for r in records
            if isinstance(r.get("_raw_env"), dict)
            and not r["_raw_env"].get("abstained")
            and str(r["_raw_env"].get("drillthrough_token") or "").startswith("dtinplace")
        ),
        None,
    )
    if isinstance(dt_cand, dict) and dt_cand.get("drillthrough_token"):
        dt_st, dt_body = api.request(
            "POST",
            "/v1/chat/drillthrough",
            json_body={"token": dt_cand["drillthrough_token"]},
            act_as="farah_sg",
        )
        dt_verified = (
            dt_st == 200
            and isinstance(dt_body, dict)
            and int(dt_body.get("row_count") or 0) == len(dt_cand.get("rows") or [])
        )

    reconcile_outcomes = [
        r["outcome"] for r in records if "farah_reconcile_run" in r["qid"]
    ]
    setup_meta = {
        "space_id": space_id,
        "people_registered": len(STRAITS_PEOPLE),
        "sales_db_zero_bronze_copy": zero_sales_copy,
        "overdue_requests_count": (
            (pmap.get("counts") or {}).get("requests_overdue")
            if isinstance(pmap, dict)
            else None
        ),
        "drillthrough_verified": dt_verified,
        "farah_reconcile_3x_outcomes": reconcile_outcomes,
        "setup_ms": setup_ms,
    }
    return _summarize_dataset("straits_nusantara_trading", setup_meta, records)


# ----------------------------------------- Dataset 3: Malaysian Pharma & Dist.
def run_pharma_dataset(
    api: HttpApiClient, work_dir: Path, *, concurrency: int = 1
) -> dict[str, Any]:
    t0 = time.perf_counter()
    pdir = work_dir / "pharma"
    pdir.mkdir(parents=True, exist_ok=True)

    st, sp_body = api.request(
        "POST",
        "/v1/spaces",
        json_body={"name": "Seri Medika Pharma & Wellness MY"},
    )
    if st != 201:
        raise RuntimeError(f"Pharma space create failed: {st} {sp_body}")
    space_id = str(sp_body["space"]["id"])

    for person in PHARMA_PEOPLE:
        pst, pbody = api.request("POST", f"/v1/spaces/{space_id}/people", json_body=person)
        if pst != 201:
            raise RuntimeError(f"Pharma person upsert failed: {pst} {pbody}")

    # 1. Seed & register in-place ERP POS & PO SQLite DB (HQ access only)
    erp_path = pdir / "pharma_erp.sqlite"
    seed_pharma_erp_sqlite(erp_path)
    est, ebody = api.request(
        "POST",
        f"/v1/spaces/{space_id}/inplace-sources",
        json_body={
            "source_id": "src_pharma_erp",
            "alias": "pharma_erp",
            "name": "Seri Medika ERP POS & Purchase Orders DB",
            "kind": "sqlite",
            "database": str(erp_path),
            "owner_person_id": "nur_aisyah_hq",
            "query_person_ids": ["nur_aisyah_hq", "jason_lim_fin"],
            "location": "Shah Alam HQ",
            "description": "In-place SQLite POS sell-out, purchase orders, branches, and SKU master.",
            "verify_connection": True,
        },
        act_as="nur_aisyah_hq",
    )
    if est != 201:
        raise RuntimeError(f"Pharma ERP register failed: {est} {ebody}")

    # 2. Seed & register in-place Finance Distributor AP & Rebates DuckDB
    fin_path = pdir / "pharma_finance.duckdb"
    seed_pharma_finance_duckdb(fin_path)
    fst, fbody = api.request(
        "POST",
        f"/v1/spaces/{space_id}/inplace-sources",
        json_body={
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
    )
    if fst != 201:
        raise RuntimeError(f"Pharma Finance register failed: {fst} {fbody}")

    # 3. Upload 6 weekly branch stock workbooks (grouped into `bronze.branch_stock` for HQ)
    wb_map = build_pharma_branch_workbooks()
    hq_batch_files = [
        (
            "files",
            f"branch_stock_wh{idx}.xlsx",
            wb_map[f"branch_stock_wh{idx}.xlsx"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        for idx in sorted(REPORTED_BRANCH_BATCHES)
    ]
    bst, bbody = api.multipart_post(
        "/v1/studio/ingest-batch",
        fields={"space_id": space_id},
        files=hq_batch_files,
        act_as="nur_aisyah_hq",
    )
    if bst != 200:
        raise RuntimeError(f"Pharma HQ stock batch upload failed: {bst} {bbody}")

    api.request(
        "POST",
        f"/v1/spaces/{space_id}/data-sources",
        json_body={
            "source_id": "src_hq_branch_stock",
            "name": "HQ Consolidated Weekly Branch Stock (6 Branches)",
            "kind": "xlsx",
            "owner_person_id": "nur_aisyah_hq",
            "location": "Shah Alam HQ",
            "tables": ["bronze.branch_stock"],
            "query_person_ids": ["nur_aisyah_hq", "jason_lim_fin"],
            "origin_uri": "branch_stock_wh1..wh6.xlsx#Stock",
            "description": "Grouped batch & expiry stock across 6 reported branches.",
            "in_place": False,
        },
        act_as="nur_aisyah_hq",
    )

    # 4. Upload per-branch registers scoped to each branch's own manager + HQ
    branch_registers = (
        ("src_branch_pj_ss2", "pj_ss2_register.xlsx", "PJ SS2 Branch Batch Register", "siti_pj", "Petaling Jaya"),
        ("src_branch_pg_georgetown", "pg_georgetown_register.xlsx", "George Town Branch Batch Register", "kavitha_pg", "Penang"),
    )
    for src_id, fname, label, owner_id, loc in branch_registers:
        ust, ubody = api.multipart_post(
            "/v1/studio/ingest",
            fields={"space_id": space_id},
            files=[
                (
                    "file",
                    fname,
                    wb_map[fname],
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            ],
            act_as=owner_id,
        )
        if ust != 200:
            raise RuntimeError(f"Pharma branch register upload failed: {ust} {ubody}")
        landed_tbl = str(ubody["table"])
        mst, mbody = api.request(
            "POST",
            f"/v1/spaces/{space_id}/data-sources",
            json_body={
                "source_id": src_id,
                "name": label,
                "kind": "xlsx",
                "owner_person_id": owner_id,
                "location": loc,
                "tables": [landed_tbl],
                "query_person_ids": [owner_id, "nur_aisyah_hq", "jason_lim_fin"],
                "origin_uri": f"{fname}#Batches",
                "description": f"Branch-scoped batch & expiry register for {loc}.",
                "in_place": False,
            },
            act_as="nur_aisyah_hq",
        )
        if mst != 201:
            raise RuntimeError(f"Pharma branch register map failed: {mst} {mbody}")

    # 5. Create weekly stock report requests (Ipoh & Kuantan overdue as of 2026-12-13)
    for req in PHARMA_REQUESTS:
        rst, rbody = api.request(
            "POST",
            f"/v1/spaces/{space_id}/data-requests",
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
        if rst != 201:
            raise RuntimeError(f"Pharma request create failed: {rst} {rbody}")
        if req["status"] == "received":
            api.request(
                "PATCH",
                f"/v1/spaces/{space_id}/data-requests/{req['request_id']}",
                json_body={"status": "received", "source_id": req.get("source_id")},
                act_as=req["requested_by"],
            )

    _, pmap = api.request(
        "GET",
        f"/v1/spaces/{space_id}/people-map?as_of_date={PHARMA_AS_OF}",
        act_as="nur_aisyah_hq",
    )
    setup_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    truth = compute_pharma_ground_truth(pdir)
    tasks: list[AskTask] = []
    for q in PHARMA_DEMO_QUESTIONS:
        expected_rows = truth.get(q.gold_id, [])

        def _make_pharma_eval(
            spec: Any = q, gold_rows: list[dict[str, Any]] = expected_rows
        ) -> Callable[[int, Any], tuple[str, str | None]]:
            def _eval(_code: int, env: Any) -> tuple[str, str | None]:
                txt = str(env.get("text") or "")
                for forbidden in spec.must_not_mention:
                    if forbidden.lower() in txt.lower() or forbidden.lower() in json.dumps(
                        env.get("rows") or []
                    ).lower():
                        return "wrong", f"leaked_forbidden_token:{forbidden}"
                if spec.expect_abstain_reason:
                    if not env.get("abstained"):
                        return "wrong", "expected_permission_denial_but_answered"
                    if env.get("abstain_reason") != spec.expect_abstain_reason:
                        return "wrong", f"abstain_reason:{env.get('abstain_reason')}"
                    for tok in spec.must_mention:
                        if tok.lower() not in txt.lower():
                            return "wrong", f"missing_in_denial:{tok}"
                    return "correct", None
                if env.get("abstained"):
                    return "abstained", f"abstained:{env.get('abstain_reason') or 'unknown'}"
                got = env.get("rows") or []
                if len(got) < spec.min_rows:
                    return "wrong", f"row_count_short:{len(got)}<{spec.min_rows}"
                if not _subset_row_match(gold_rows, got, ordered=spec.ordered, scale=2):
                    return "wrong", f"value_mismatch:got_{len(got)}_expected_{len(gold_rows)}"
                for tok in spec.must_mention:
                    if tok.lower() not in txt.lower() and tok.lower() not in json.dumps(got).lower():
                        return "wrong", f"missing_entity:{tok}"
                return "correct", None

            return _eval

        tasks.append(
            AskTask(
                qid=q.qid,
                space_id=space_id,
                question=q.question,
                act_as=q.actor,
                session_id=f"ses_pharma_{q.qid}",
                evaluate=_make_pharma_eval(),
                public_question=f"[{q.actor}] {q.question}",
            )
        )

    records = _run_tasks(api, tasks, concurrency=concurrency)
    setup_meta = {
        "space_id": space_id,
        "people_registered": len(PHARMA_PEOPLE),
        "overdue_branches": (
            (pmap.get("counts") or {}).get("requests_overdue")
            if isinstance(pmap, dict)
            else None
        ),
        "setup_ms": setup_ms,
    }
    return _summarize_dataset("malaysian_pharma_distributor", setup_meta, records)


# ----------------------------------------- Dataset 3b: Pharmacy chain sell demo (business wording)
def run_pharmacy_demo_dataset(
    api: HttpApiClient, work_dir: Path, *, concurrency: int = 1
) -> dict[str, Any]:
    from fixtures.malaysian_pharma import PHARMA_SELL_DEMO_QUESTIONS
    from seed_sell_demo import seed_pharmacy_space

    t0 = time.perf_counter()
    seeded = seed_pharmacy_space(api, work_dir)
    setup_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    gold_by_qid = {item["qid"]: item.get("expected_rows") or [] for item in seeded.questions}

    tasks: list[AskTask] = []
    for q in PHARMA_SELL_DEMO_QUESTIONS:
        expected_rows = gold_by_qid.get(q.qid, [])

        def _make_pharma_sell_eval(
            spec: Any = q, gold_rows: list[dict[str, Any]] = expected_rows
        ) -> Callable[[int, Any], tuple[str, str | None]]:
            def _eval(_code: int, env: Any) -> tuple[str, str | None]:
                txt = str(env.get("text") or "")
                leaked = json.dumps(env.get("rows") or []).lower()
                for forbidden in spec.must_not_mention:
                    if forbidden.lower() in txt.lower() or forbidden.lower() in leaked:
                        return "wrong", f"leaked_forbidden_token:{forbidden}"
                if spec.expect_abstain_reason:
                    if not env.get("abstained"):
                        return "wrong", "expected_permission_denial_but_answered"
                    if env.get("abstain_reason") != spec.expect_abstain_reason:
                        return "wrong", f"abstain_reason:{env.get('abstain_reason')}"
                    for tok in spec.must_mention:
                        if tok.lower() not in txt.lower():
                            return "wrong", f"missing_in_denial:{tok}"
                    return "correct", None
                if env.get("abstained"):
                    return "abstained", f"abstained:{env.get('abstain_reason') or 'unknown'}"
                got = env.get("rows") or []
                if len(got) < spec.min_rows:
                    return "wrong", f"row_count_short:{len(got)}<{spec.min_rows}"
                scored = _asked_gold(gold_rows, tuple(spec.score_columns or ()))
                if not _subset_row_match(scored, got, ordered=spec.ordered, scale=2):
                    return "wrong", f"value_mismatch:got_{len(got)}_expected_{len(gold_rows)}"
                for tok in spec.must_mention:
                    blob = txt.lower() + json.dumps(got).lower()
                    if tok.lower() not in blob:
                        return "wrong", f"missing_entity:{tok}"
                return "correct", None

            return _eval

        tasks.append(
            AskTask(
                qid=q.qid,
                space_id=seeded.space_id,
                question=q.question,
                act_as=q.actor,
                session_id=f"ses_pharma_sell_{q.qid}",
                evaluate=_make_pharma_sell_eval(),
                public_question=f"[{q.actor}] {q.question}",
            )
        )

    records = _run_tasks(api, tasks, concurrency=concurrency)
    setup_meta = {
        "space_id": seeded.space_id,
        "space_name": seeded.space_name,
        "reused": seeded.reused,
        "people_registered": len({q.actor for q in PHARMA_SELL_DEMO_QUESTIONS}),
        "setup_ms": setup_ms,
    }
    return _summarize_dataset("pharmacy_chain_demo", setup_meta, records)


# ----------------------------------------- Dataset 4: Pharma distributor sell demo
def run_distributor_dataset(
    api: HttpApiClient, work_dir: Path, *, concurrency: int = 1
) -> dict[str, Any]:
    from fixtures.my_pharma_distributor import DIST_DEMO_QUESTIONS
    from seed_sell_demo import seed_distributor_space

    t0 = time.perf_counter()
    seeded = seed_distributor_space(api, work_dir)
    setup_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    gold_by_qid = {item["qid"]: item.get("expected_rows") or [] for item in seeded.questions}

    tasks: list[AskTask] = []
    for q in DIST_DEMO_QUESTIONS:
        expected_rows = gold_by_qid.get(q.qid, [])

        def _make_dist_eval(
            spec: Any = q, gold_rows: list[dict[str, Any]] = expected_rows
        ) -> Callable[[int, Any], tuple[str, str | None]]:
            def _eval(_code: int, env: Any) -> tuple[str, str | None]:
                txt = str(env.get("text") or "")
                leaked = json.dumps(env.get("rows") or []).lower()
                for forbidden in spec.must_not_mention:
                    if forbidden.lower() in txt.lower() or forbidden.lower() in leaked:
                        return "wrong", f"leaked_forbidden_token:{forbidden}"
                if spec.expect_abstain_reason:
                    if not env.get("abstained"):
                        return "wrong", "expected_permission_denial_but_answered"
                    if env.get("abstain_reason") != spec.expect_abstain_reason:
                        return "wrong", f"abstain_reason:{env.get('abstain_reason')}"
                    for tok in spec.must_mention:
                        if tok.lower() not in txt.lower():
                            return "wrong", f"missing_in_denial:{tok}"
                    return "correct", None
                if env.get("abstained"):
                    return "abstained", f"abstained:{env.get('abstain_reason') or 'unknown'}"
                got = env.get("rows") or []
                if len(got) < spec.min_rows:
                    return "wrong", f"row_count_short:{len(got)}<{spec.min_rows}"
                scored = _asked_gold(gold_rows, tuple(spec.score_columns or ()))
                if not _subset_row_match(scored, got, ordered=spec.ordered, scale=2):
                    return "wrong", f"value_mismatch:got_{len(got)}_expected_{len(gold_rows)}"
                for tok in spec.must_mention:
                    blob = txt.lower() + json.dumps(got).lower()
                    if tok.lower() not in blob:
                        return "wrong", f"missing_entity:{tok}"
                return "correct", None

            return _eval

        tasks.append(
            AskTask(
                qid=q.qid,
                space_id=seeded.space_id,
                question=q.question,
                act_as=q.actor,
                session_id=f"ses_dist_{q.qid}",
                evaluate=_make_dist_eval(),
                public_question=f"[{q.actor}] {q.question}",
            )
        )

    records = _run_tasks(api, tasks, concurrency=concurrency)
    setup_meta = {
        "space_id": seeded.space_id,
        "space_name": seeded.space_name,
        "reused": seeded.reused,
        "people_registered": len({q.actor for q in DIST_DEMO_QUESTIONS}),
        "setup_ms": setup_ms,
    }
    return _summarize_dataset("pharma_distributor", setup_meta, records)


# ------------------------------------------------ Dataset 5: Public BIRD 20
def run_bird_dataset(
    api: HttpApiClient,
    bird_dir: Path,
    *,
    limit: int = 20,
    concurrency: int = 1,
) -> dict[str, Any]:
    from bird_subset_fetch import prepare_bird_subset

    t0 = time.perf_counter()
    _q_path, db_root, chosen = prepare_bird_subset(bird_dir, limit=limit)

    spaces_by_db: dict[str, str] = {}
    needed_dbs = sorted({db_id_of(q) for q in chosen if db_id_of(q)})
    run_tag = uuid.uuid4().hex[:8]
    for db_id in needed_dbs:
        sqlite_file = locate_db(db_root, db_id)
        st, sp_body = api.request(
            "POST", "/v1/spaces", json_body={"name": f"bird_{db_id}_{run_tag}"}
        )
        if st != 201:
            raise RuntimeError(f"BIRD space create failed for {db_id}: {st} {sp_body}")
        sp_id = str(sp_body["space"]["id"])
        # Connect BIRD SQLite DB in place over HTTP (zero row truncation, native SQLite pushdown)
        cst, cbody = api.request(
            "POST",
            f"/v1/spaces/{sp_id}/inplace-sources",
            json_body={
                "source_id": f"src_{db_id}",
                "alias": db_id,
                "name": f"BIRD {db_id}",
                "kind": "sqlite",
                "database": str(sqlite_file.resolve()),
                "verify_connection": True,
            },
        )
        if cst != 201:
            raise RuntimeError(f"BIRD sqlite connect failed for {db_id}: {cst} {cbody}")
        spaces_by_db[db_id] = sp_id

    setup_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    tasks: list[AskTask] = []
    for idx, item in enumerate(chosen, start=1):
        db_id = db_id_of(item)
        gold_sql = gold_sql_of(item)
        prompt_q = asked_text(item, evidence=True)
        sqlite_file = locate_db(db_root, db_id)
        gold_rows, gold_err = execute_readonly(sqlite_file, gold_sql)
        if gold_err or gold_rows is None:
            raise RuntimeError(f"BIRD gold SQL execution failed on {db_id}: {gold_err}")

        anon_id = f"bird_{idx:02d}_{db_id}"

        def _make_bird_eval(
            g_rows: list[tuple[Any, ...]] = gold_rows,
        ) -> Callable[[int, Any], tuple[str, str | None]]:
            def _eval(_code: int, env: Any) -> tuple[str, str | None]:
                if env.get("abstained"):
                    assump = [
                        str(a)
                        for a in (env.get("assumptions") or [])
                        if not str(a).startswith("source:")
                    ]
                    tag = assump[-1] if assump else (env.get("abstain_reason") or "abstained")
                    clean_tag = str(tag).split(":", 1)[0].split(" ", 1)[0]
                    return "abstained", f"abstained:{clean_tag}"
                got_rows = env.get("rows") or []
                if (
                    calculate_ex(result_tuples(got_rows), g_rows) == 1
                    or calculate_ex_normalised(got_rows, g_rows) == 1
                ):
                    return "correct", None
                # Check if same row count but extra/reordered columns vs row count mismatch
                if len(got_rows) != len(g_rows):
                    return "wrong", "row_cardinality_or_filter_mismatch"
                return "wrong", "column_projection_or_aggregation_mismatch"

            return _eval

        tasks.append(
            AskTask(
                qid=anon_id,
                space_id=spaces_by_db[db_id],
                question=prompt_q,
                act_as=None,
                session_id=f"ses_bird_{idx:02d}",
                evaluate=_make_bird_eval(),
                public_question="",  # Never persist scored/public benchmark question text in reports
            )
        )

    records = _run_tasks(api, tasks, concurrency=concurrency)
    setup_meta = {
        "databases_connected_in_place": needed_dbs,
        "learned_memory_enabled": False,
        "setup_ms": setup_ms,
    }
    return _summarize_dataset("bird_minidev_20_cold", setup_meta, records)


def build_deterministic_sql_map(bird_dir: Path | None = None, bird_limit: int = 20) -> dict[str, str]:
    """Build SQL lookup table ONLY for `--deterministic-test` mode when a VM has zero AI access."""
    mapping: dict[str, str] = {}
    for q in ACME_QUESTIONS:
        mapping[q.question[:72].lower()] = q.gold_sql

    mapping["what is total q3 sales (sum of order_total_usd) by region"] = (
        "SELECT region, SUM(order_total_usd) AS total_sales_usd "
        "FROM sales_db.orders GROUP BY region ORDER BY total_sales_usd DESC"
    )
    mapping["who owns the inventory data in johor"] = (
        "SELECT source_name, owner_name, owner_role, owner_chat_channel "
        "FROM space_data_sources WHERE location = 'Johor'"
    )
    mapping["which people are on the overdue-senders list"] = (
        "SELECT request_label, due_date, responsible_name, responsible_chat_channel "
        "FROM space_data_requests WHERE status = 'overdue' ORDER BY due_date ASC"
    )
    mapping["who owns the finance invoices & ar ledger data source"] = (
        "SELECT source_name, owner_name, owner_chat_channel "
        "FROM space_data_sources WHERE source_id = 'src_finance_invoices'"
    )
    mapping["which data sources can i query right now"] = (
        "SELECT source_id, source_name FROM space_data_sources "
        "WHERE can_caller_query = TRUE ORDER BY source_id"
    )
    mapping["join finance_db.invoices and sales_db.orders on order_id"] = (
        "SELECT o.region, SUM(i.billed_usd) AS billed_usd, SUM(i.paid_usd) AS paid_usd "
        "FROM finance_db.invoices i JOIN sales_db.orders o ON i.order_id = o.order_id "
        "GROUP BY o.region ORDER BY billed_usd DESC"
    )
    reconcile_sql = (
        "WITH johor_sales AS ("
        "  SELECT ol.sku_code, SUM(ol.qty) AS johor_units_sold "
        "  FROM sales_db.order_lines ol JOIN sales_db.orders o ON ol.order_id = o.order_id "
        "  WHERE o.region = 'Johor' GROUP BY ol.sku_code"
        ") "
        "SELECT w.sku_code, w.on_hand_qty, COALESCE(s.johor_units_sold, 0) AS johor_units_sold "
        "FROM bronze.wh_johor_Stock w LEFT JOIN johor_sales s ON w.sku_code = s.sku_code "
        "ORDER BY w.sku_code"
    )
    mapping["[run 1]"] = reconcile_sql
    mapping["[run 2]"] = reconcile_sql
    mapping["[run 3]"] = reconcile_sql

    mapping["who owns each data source in this space"] = (
        "SELECT source_name, location, owner_name, owner_chat_channel "
        "FROM space_data_sources ORDER BY source_name"
    )
    mapping["which branches have not sent week 50's physical stock report"] = (
        "SELECT request_label, due_date, responsible_name, responsible_location, responsible_chat_channel "
        "FROM space_data_requests WHERE status = 'overdue' ORDER BY due_date"
    )
    mapping["which reported branches hold near-expiry stock"] = (
        "SELECT b.branch_id, b.branch_name, b.state, "
        "SUM(s.on_hand_qty) AS near_expiry_units, "
        "ROUND(SUM(s.on_hand_qty * s.unit_cost_myr), 2) AS near_expiry_cost_myr "
        "FROM bronze.branch_stock s JOIN pharma_erp.branches b ON s.branch_id = b.branch_id "
        "WHERE s.expiry_date <= '2027-03-13' "
        "GROUP BY b.branch_id, b.branch_name, b.state ORDER BY near_expiry_cost_myr DESC"
    )
    mapping["which branch stock batches are below their reorder_level"] = (
        "SELECT branch_id, sku_code, on_hand_qty, reorder_level, "
        "(reorder_level - on_hand_qty) AS shortfall_qty "
        "FROM bronze.branch_stock WHERE on_hand_qty < reorder_level "
        "ORDER BY shortfall_qty DESC, branch_id ASC"
    )
    mapping["reconcile total 4-week units_sold from pharma_erp.sell_out_weekly"] = (
        "SELECT k.sku_code, k.drug_name, "
        "COALESCE(so.total_units_sold, 0) AS total_units_sold, "
        "COALESCE(st.total_on_hand_qty, 0) AS total_on_hand_qty "
        "FROM pharma_erp.skus k "
        "LEFT JOIN ("
        "  SELECT sku_code, SUM(units_sold) AS total_units_sold "
        "  FROM pharma_erp.sell_out_weekly "
        "  WHERE branch_id IN ('BR-PJ01','BR-KL02','BR-PG03','BR-JB04','BR-SB05','BR-SW06') "
        "  GROUP BY sku_code"
        ") so ON k.sku_code = so.sku_code "
        "LEFT JOIN ("
        "  SELECT sku_code, SUM(on_hand_qty) AS total_on_hand_qty "
        "  FROM bronze.branch_stock GROUP BY sku_code"
        ") st ON k.sku_code = st.sku_code "
        "ORDER BY k.sku_code"
    )
    mapping["acting as pj ss2 branch manager, list all stock batches"] = (
        "SELECT batch_id, sku_code, expiry_date, on_hand_qty "
        "FROM bronze.pj_ss2_register_Batches ORDER BY expiry_date ASC"
    )
    mapping["list all 256 weekly sell-out records"] = (
        "SELECT sale_id, branch_id, sku_code, week_ending, units_sold "
        "FROM pharma_erp.sell_out_weekly ORDER BY sale_id ASC"
    )
    mapping["which customers are more than 90 days overdue on invoices"] = (
        "SELECT c.customer_id, c.customer_name, c.customer_type, "
        "ROUND(SUM(i.billed_myr - i.paid_myr), 2) AS overdue_myr "
        "FROM dist_finance.invoices i "
        "JOIN dist_erp.customers c ON c.customer_id = i.customer_id "
        "WHERE i.due_date < '2026-09-14' AND i.billed_myr > i.paid_myr "
        "GROUP BY c.customer_id, c.customer_name, c.customer_type "
        "ORDER BY overdue_myr DESC"
    )
    mapping["who looks after each stock file, the till system, and finance"] = (
        "SELECT source_name, location, owner_name, owner_chat_channel "
        "FROM space_data_sources ORDER BY source_name"
    )
    mapping["which branches still have not sent this week's physical stock"] = (
        "SELECT request_label, due_date, responsible_name, responsible_location, responsible_chat_channel "
        "FROM space_data_requests WHERE status = 'overdue' ORDER BY due_date"
    )
    mapping["which branches are holding stock that expires on or before"] = (
        "SELECT b.branch_id, b.branch_name, b.state, "
        "SUM(s.on_hand_qty) AS near_expiry_units, "
        "ROUND(SUM(s.on_hand_qty * s.unit_cost_myr), 2) AS near_expiry_cost_myr "
        "FROM bronze.branch_stock s JOIN pharma_erp.branches b ON s.branch_id = b.branch_id "
        "WHERE s.expiry_date <= '2027-03-13' "
        "GROUP BY b.branch_id, b.branch_name, b.state ORDER BY near_expiry_cost_myr DESC"
    )
    mapping["which products at which branches are below the reorder level"] = (
        "SELECT branch_id, sku_code, on_hand_qty, reorder_level, "
        "(reorder_level - on_hand_qty) AS shortfall_qty "
        "FROM bronze.branch_stock WHERE on_hand_qty < reorder_level "
        "ORDER BY shortfall_qty DESC, branch_id ASC"
    )
    mapping["do the last four weeks of till sales match the stock we counted"] = (
        "SELECT k.sku_code, k.drug_name, "
        "COALESCE(so.total_units_sold, 0) AS total_units_sold, "
        "COALESCE(st.total_on_hand_qty, 0) AS total_on_hand_qty "
        "FROM pharma_erp.skus k "
        "LEFT JOIN ("
        "  SELECT sku_code, SUM(units_sold) AS total_units_sold "
        "  FROM pharma_erp.sell_out_weekly "
        "  WHERE branch_id IN ('BR-PJ01','BR-KL02','BR-PG03','BR-JB04','BR-SB05','BR-SW06') "
        "  GROUP BY sku_code"
        ") so ON k.sku_code = so.sku_code "
        "LEFT JOIN ("
        "  SELECT sku_code, SUM(on_hand_qty) AS total_on_hand_qty "
        "  FROM bronze.branch_stock GROUP BY sku_code"
        ") st ON k.sku_code = st.sku_code "
        "ORDER BY k.sku_code"
    )
    mapping["i run the petaling jaya ss2 branch. what stock batches"] = (
        "SELECT batch_id, sku_code, expiry_date, on_hand_qty "
        "FROM bronze.pj_ss2_register_Batches ORDER BY expiry_date ASC"
    )
    mapping["list every weekly till-sales record across the chain"] = (
        "SELECT sale_id, branch_id, sku_code, week_ending, units_sold "
        "FROM pharma_erp.sell_out_weekly ORDER BY sale_id ASC"
    )
    mapping["which products will expire within 90 days"] = (
        "SELECT w.warehouse_id, wh.warehouse_name, w.sku_code, s.sku_name, "
        "SUM(w.on_hand_qty) AS near_expiry_qty, "
        "ROUND(SUM(w.on_hand_qty * w.unit_cost_myr), 2) AS near_expiry_cost_myr "
        "FROM bronze.wh_stock w "
        "JOIN dist_erp.warehouses wh ON wh.warehouse_id = w.warehouse_id "
        "JOIN dist_erp.skus s ON s.sku_code = w.sku_code "
        "WHERE w.stock_month = '2026-12' AND w.expiry_date <= '2027-03-13' "
        "GROUP BY w.warehouse_id, wh.warehouse_name, w.sku_code, s.sku_name "
        "ORDER BY near_expiry_cost_myr DESC"
    )
    mapping["what was on-time delivery performance by warehouse in november"] = (
        "SELECT d.warehouse_id, wh.warehouse_name, COUNT(*) AS deliveries, "
        "SUM(d.on_time) AS on_time_count, "
        "ROUND(100.0 * SUM(d.on_time) / COUNT(*), 1) AS on_time_pct "
        "FROM dist_erp.deliveries d "
        "JOIN dist_erp.warehouses wh ON wh.warehouse_id = d.warehouse_id "
        "WHERE d.promised_date >= '2026-11-01' AND d.promised_date <= '2026-11-30' "
        "GROUP BY d.warehouse_id, wh.warehouse_name ORDER BY d.warehouse_id"
    )
    mapping["which principals earned the highest gross margin"] = (
        "SELECT p.principal_id, p.principal_name, "
        "ROUND(SUM(ol.line_myr), 2) AS sales_myr, "
        "ROUND(SUM(ol.qty * s.unit_cost_myr), 2) AS cost_myr, "
        "ROUND(SUM(ol.line_myr - ol.qty * s.unit_cost_myr), 2) AS margin_myr "
        "FROM dist_erp.order_lines ol "
        "JOIN dist_erp.skus s ON s.sku_code = ol.sku_code "
        "JOIN dist_erp.brands b ON b.brand_id = s.brand_id "
        "JOIN dist_erp.principals p ON p.principal_id = b.principal_id "
        "GROUP BY p.principal_id, p.principal_name ORDER BY margin_myr DESC"
    )
    mapping["which products are below the reorder level in the latest warehouse"] = (
        "SELECT warehouse_id, sku_code, on_hand_qty, reorder_level, "
        "(reorder_level - on_hand_qty) AS shortfall_qty "
        "FROM bronze.wh_stock WHERE stock_month = '2026-12' "
        "AND on_hand_qty < reorder_level "
        "ORDER BY shortfall_qty DESC, warehouse_id, sku_code"
    )
    mapping["do november 2026 units sold in the erp match the november warehouse"] = (
        "SELECT k.sku_code, k.sku_name, "
        "COALESCE(so.units_sold, 0) AS units_sold, "
        "COALESCE(st.on_hand_qty, 0) AS on_hand_qty "
        "FROM dist_erp.skus k "
        "LEFT JOIN ("
        "  SELECT ol.sku_code, SUM(ol.qty) AS units_sold "
        "  FROM dist_erp.order_lines ol "
        "  JOIN dist_erp.sales_orders o ON o.order_id = ol.order_id "
        "  WHERE o.order_date >= '2026-11-01' AND o.order_date <= '2026-11-30' "
        "  GROUP BY ol.sku_code"
        ") so ON so.sku_code = k.sku_code "
        "LEFT JOIN ("
        "  SELECT sku_code, SUM(on_hand_qty) AS on_hand_qty "
        "  FROM bronze.wh_stock WHERE stock_month = '2026-11' GROUP BY sku_code"
        ") st ON st.sku_code = k.sku_code "
        "ORDER BY k.sku_code"
    )
    mapping["i cover the central territory. which of my customers did we bill"] = (
        "SELECT customer_id, customer_name, billed_myr "
        "FROM bronze.central_territory_sales_November "
        "ORDER BY billed_myr DESC, customer_id"
    )

    if bird_dir is not None:
        from bird_subset_fetch import prepare_bird_subset

        _, _, chosen = prepare_bird_subset(bird_dir, limit=bird_limit)
        for item in chosen:
            q_txt = str(item.get("question") or "").strip().lower()
            if q_txt:
                mapping[q_txt[:80]] = gold_sql_of(item)
    return mapping


def render_markdown_table(summaries: list[dict[str, Any]], backend_mode: str) -> str:
    lines = [
        f"Backend mode: `{backend_mode}`",
        "",
        "| Dataset | Total | Correct | Wrong | Abstained | Accuracy (floor 1dp) | p50 (ms) | p95 (ms) | Placeholders | Providers |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for s in summaries:
        p50 = f"{s['p50_ms']:.1f}" if s["p50_ms"] is not None else "n/a"
        p95 = f"{s['p95_ms']:.1f}" if s["p95_ms"] is not None else "n/a"
        provs = ", ".join(s["served_providers"])
        lines.append(
            f"| `{s['dataset']}` | {s['total']} | {s['correct']} | {s['wrong']} | "
            f"{s['abstained']} | {s['accuracy_pct_floor_1dp']:.1f}% ({s['correct']}/{s['total']}) | "
            f"{p50} | {p95} | {len(s['placeholders'])} | `{provs}` |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-base", default="http://127.0.0.1:8090")
    parser.add_argument(
        "--dataset",
        choices=("all", "acme", "straits", "pharma", "pharmacy_demo", "distributor", "bird"),
        default="all",
    )
    parser.add_argument("--work-dir", type=Path, default=Path("/tmp/dms-e2e-proof-work"))
    parser.add_argument("--bird-dir", type=Path, default=Path("/tmp/dms-bird-minidev"))
    parser.add_argument("--bird-limit", type=int, default=20)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--backend-label", default="ai-cli-shim")
    parser.add_argument("--out-json", type=Path, default=Path("/tmp/dms-e2e-proof-report.json"))
    parser.add_argument("--write-deterministic-map", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.write_deterministic_map is not None:
        bdir = args.bird_dir if args.dataset in {"all", "bird"} else None
        dmap = build_deterministic_sql_map(bdir, bird_limit=args.bird_limit)
        args.write_deterministic_map.parent.mkdir(parents=True, exist_ok=True)
        args.write_deterministic_map.write_text(json.dumps(dmap, indent=2), encoding="utf-8")
        return 0

    api = HttpApiClient(args.api_base)
    hst, hbody = api.request("GET", "/health")
    if hst != 200:
        raise RuntimeError(f"DMS API /health failed at {args.api_base}: {hst} {hbody}")

    args.work_dir.mkdir(parents=True, exist_ok=True)
    summaries: list[dict[str, Any]] = []

    if args.dataset in {"all", "acme"}:
        summaries.append(run_acme_dataset(api, concurrency=args.concurrency))
    if args.dataset in {"all", "straits"}:
        summaries.append(run_straits_dataset(api, args.work_dir, concurrency=args.concurrency))
    if args.dataset in {"all", "pharma"}:
        summaries.append(run_pharma_dataset(api, args.work_dir, concurrency=args.concurrency))
    if args.dataset in {"all", "pharmacy_demo"}:
        summaries.append(
            run_pharmacy_demo_dataset(api, args.work_dir, concurrency=args.concurrency)
        )
    if args.dataset in {"all", "distributor"}:
        summaries.append(
            run_distributor_dataset(api, args.work_dir, concurrency=args.concurrency)
        )
    if args.dataset in {"all", "bird"}:
        summaries.append(
            run_bird_dataset(
                api,
                args.bird_dir,
                limit=args.bird_limit,
                concurrency=args.concurrency,
            )
        )

    md_table = render_markdown_table(summaries, args.backend_label)
    report = {
        "backend_mode": args.backend_label,
        "api_base": args.api_base,
        "health": hbody,
        "datasets": summaries,
        "markdown_summary": md_table,
    }
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(md_table)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
