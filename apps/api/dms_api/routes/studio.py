"""Studio ingest — triage-first batch receipts; Excel readable, never outbound-written."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Annotated, Any, Literal

from cortex_client import compliance_gate
from fastapi import APIRouter, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from dms_api.connect_auth import connect_actor, require_connect_caller
from dms_api.deps import CortexDep, SettingsDep
from dms_api.gatekeeping import enforce
from dms_api.gov_guard import guard_feature, guard_upload_path
from dms_api.wiring import (
    INGEST_BUSY_RETRY_AFTER_S,
    IngestBusy,
    batch_ingest,
    bronze_list,
    ingest_busy_detail,
    list_document_chunks,
    list_verified_queries,
    register_verified_query,
    sql_source_describe,
    sql_source_ingest,
    xlsx_orch_crosscheck,
    xlsx_orch_extract,
    xlsx_orch_golden,
)

router = APIRouter(prefix="/v1/studio", tags=["studio"])

_UPLOAD_CHUNK_BYTES = 1024 * 1024


def _staged_suffix(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext and len(ext) <= 10 and ext[1:].isalnum():
        return ext
    return ".upload"


def _busy_ingest(exc: IngestBusy) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail=ingest_busy_detail(exc.code),
        headers={"Retry-After": str(INGEST_BUSY_RETRY_AFTER_S)},
    )


async def _stage_upload(upload: UploadFile, dest: Path) -> None:
    """Stream ``upload`` to ``dest`` in 1 MiB chunks and close its spool handle."""
    try:
        with dest.open("wb") as handle:
            while True:
                chunk = await upload.read(_UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                handle.write(chunk)
    finally:
        await upload.close()


class ReceiptOut(BaseModel):
    files_seen: int
    ingested: int
    quarantined: int = 0
    reasons: list[dict[str, str]] = Field(default_factory=list)
    ingest_id: str
    source_ref_id: str | None = None
    table: str | None = None
    need_attention: int | None = None
    per_class: dict[str, int] | None = None
    files: list[dict[str, Any]] | None = None
    summary: str | None = None
    #: "ok" | "not_needed" | "not_attempted" | "failed" - see TriageReceipt.
    #: Without this on the response model the field exists on the receipt and is
    #: dropped on the way out, which is the same silence in a new place.
    serving_sync: str | None = None
    serving_sync_detail: str | None = None
    chat_can_see_it: bool | None = None
    logical_tables: list[dict[str, Any]] | None = None


@router.post("/ingest")
async def ingest_file(
    cortex: CortexDep,
    settings: SettingsDep,
    file: UploadFile = File(...),
    space_id: str | None = Form(None),
) -> ReceiptOut:
    """Single-file ingest (compat). Prefer /ingest-batch for multi-file triage."""
    decision = compliance_gate(
        action="studio.ingest",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "studio.ingest", "filename": file.filename},
        client=cortex,
    )
    enforce(decision)
    guard_feature(settings, "create")

    name = file.filename or "upload.csv"
    with tempfile.TemporaryDirectory(prefix="dms-upload-") as stage_dir:
        staged = Path(stage_dir) / f"0{_staged_suffix(name)}"
        await _stage_upload(file, staged)
        staged = guard_upload_path(settings, filename=name, path=staged)
        try:
            receipt = await run_in_threadpool(batch_ingest, [(name, staged)], space_id=space_id)
        except IngestBusy as exc:
            raise _busy_ingest(exc) from exc
    attention = receipt.get("need_attention", 0)
    return ReceiptOut(
        files_seen=receipt["files_seen"],
        ingested=receipt["ingested"],
        quarantined=attention,
        reasons=[
            {"file": f["file"], "reason": f["reason"], "fix": f.get("fix", "")}
            for f in receipt.get("files", [])
            if f.get("classification") != "TABULAR_CLEAN"
        ],
        ingest_id=receipt["ingest_id"],
        source_ref_id=None,
        table=next(
            (f.get("table") for f in receipt.get("files", []) if f.get("table")),
            None,
        ),
        need_attention=attention,
        per_class=receipt.get("per_class"),
        files=receipt.get("files"),
        summary=receipt.get("summary"),
        serving_sync=receipt.get("serving_sync"),
        serving_sync_detail=receipt.get("serving_sync_detail"),
        chat_can_see_it=receipt.get("chat_can_see_it"),
        logical_tables=receipt.get("logical_tables"),
    )


@router.post("/ingest-batch")
async def ingest_batch_files(
    cortex: CortexDep,
    settings: SettingsDep,
    files: list[UploadFile] = File(...),
    space_id: str | None = Form(None),
) -> ReceiptOut:
    decision = compliance_gate(
        action="studio.ingest",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "studio.ingest", "file_count": len(files)},
        client=cortex,
    )
    enforce(decision)
    guard_feature(settings, "create")

    with tempfile.TemporaryDirectory(prefix="dms-upload-") as stage_dir:
        stage_root = Path(stage_dir)
        payloads: list[tuple[str, Path]] = []
        try:
            for idx, f in enumerate(files):
                name = f.filename or "upload.csv"
                staged = stage_root / f"{idx}{_staged_suffix(name)}"
                await _stage_upload(f, staged)
                staged = guard_upload_path(settings, filename=name, path=staged)
                payloads.append((name, staged))
        finally:
            for remaining in files[len(payloads) :]:
                await remaining.close()
        try:
            receipt = await run_in_threadpool(batch_ingest, payloads, space_id=space_id)
        except IngestBusy as exc:
            raise _busy_ingest(exc) from exc
    attention = receipt.get("need_attention", 0)
    return ReceiptOut(
        files_seen=receipt["files_seen"],
        ingested=receipt["ingested"],
        quarantined=attention,
        reasons=[
            {"file": x["file"], "reason": x["reason"], "fix": x.get("fix", "")}
            for x in receipt.get("files", [])
            if x.get("classification") != "TABULAR_CLEAN"
        ],
        ingest_id=receipt["ingest_id"],
        need_attention=attention,
        per_class=receipt.get("per_class"),
        files=receipt.get("files"),
        summary=receipt.get("summary"),
        serving_sync=receipt.get("serving_sync"),
        serving_sync_detail=receipt.get("serving_sync_detail"),
        chat_can_see_it=receipt.get("chat_can_see_it"),
        logical_tables=receipt.get("logical_tables"),
    )


@router.get("/bronze")
def list_bronze(
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str | None = Query(None),
) -> list[dict[str, Any]]:
    decision = compliance_gate(
        action="studio.list_bronze",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "studio.list_bronze", "space_id": space_id or "company-default"},
        client=cortex,
    )
    enforce(decision, mutation=False)
    return bronze_list(space_id=space_id)


@router.get("/chunks")
def list_chunks(
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str = Query(..., description="Space that owns the document chunks"),
) -> list[dict[str, Any]]:
    """Steward list of space-scoped document chunks (RAG-01)."""
    decision = compliance_gate(
        action="studio.list_chunks",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "studio.list_chunks", "space_id": space_id},
        client=cortex,
    )
    enforce(decision, mutation=False)
    return list_document_chunks(space_id=space_id)


class XlsxOrchCrosscheckIn(BaseModel):
    pack: dict[str, Any]
    workbook_path: str = ""
    pack_id: str | None = None


class XlsxOrchExtractIn(BaseModel):
    pack_id: str
    space_id: str | None = None
    producer: str = "pointer_copilot"
    result_path: str = ""


class XlsxOrchGoldenIn(BaseModel):
    pack_id: str = ""
    space_id: str | None = None
    path: str = ""
    producer: str | None = None


@router.post("/xlsx-orch/crosscheck")
def xlsx_orch_crosscheck_route(
    body: XlsxOrchCrosscheckIn,
    cortex: CortexDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """AirGPT D04 POSTs a candidate pack here. DMS does not paste into Excel."""
    decision = compliance_gate(
        action="studio.xlsx_orch.crosscheck",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "studio.xlsx_orch.crosscheck"},
        client=cortex,
    )
    enforce(decision)
    return xlsx_orch_crosscheck(
        body.pack,
        workbook_path=body.workbook_path,
        pack_id=body.pack_id,
    )


@router.post("/xlsx-orch/extract")
def xlsx_orch_extract_route(
    body: XlsxOrchExtractIn,
    cortex: CortexDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """Store a Pointer-posted result xlsx. DMS does not generate the workbook."""
    decision = compliance_gate(
        action="studio.xlsx_orch.extract",
        actor=settings.dms_actor_user_id,
        metadata={
            "task_id": "studio.xlsx_orch.extract",
            "pack_id": body.pack_id,
            "space_id": body.space_id or "company-default",
        },
        client=cortex,
    )
    enforce(decision)
    return xlsx_orch_extract(
        pack_id=body.pack_id,
        space_id=body.space_id or "company-default",
        producer=body.producer,
        result_path=body.result_path,
    )


@router.post("/xlsx-orch/golden")
def xlsx_orch_golden_route(
    body: XlsxOrchGoldenIn,
    cortex: CortexDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """FRTR golden on a stored Copilot-path artifact. Refuses MCP/openpyxl producer."""
    decision = compliance_gate(
        action="studio.xlsx_orch.golden",
        actor=settings.dms_actor_user_id,
        metadata={"task_id": "studio.xlsx_orch.golden", "pack_id": body.pack_id},
        client=cortex,
    )
    enforce(decision)
    return xlsx_orch_golden(
        pack_id=body.pack_id,
        space_id=body.space_id or "company-default",
        path=body.path,
        producer=body.producer,
    )


class SqlSourceIn(BaseModel):
    kind: Literal["sqlserver", "mysql", "postgresql", "sqlite"]
    host: str
    database: str
    user: str
    password: str = Field(default="", max_length=256)
    port: int | None = None
    tables: list[str] | None = None
    max_rows: int | None = None
    space_id: str | None = None
    encrypt: bool = True
    trust_server_certificate: bool = False


@router.post("/sources/sql")
def sql_source_ingest_route(
    body: SqlSourceIn,
    cortex: CortexDep,
    settings: SettingsDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """Extract a SQL Server, MySQL, or PostgreSQL source into bronze. Credentials are not stored."""
    # STUDIO-CONNECT-AUTH-01: the server connects to the caller's host. Before the
    # gate and before any connection, a switched-on deployment needs a caller.
    require_connect_caller(authorization)
    label = sql_source_describe(
        kind=body.kind, host=body.host, database=body.database, port=body.port
    )
    decision = compliance_gate(
        action="studio.sql_source",
        actor=connect_actor(settings),
        metadata={"task_id": "studio.sql_source", "source": label, "kind": body.kind},
        client=cortex,
    )
    enforce(decision)
    try:
        return sql_source_ingest(
            kind=body.kind,
            host=body.host,
            database=body.database,
            user=body.user,
            password=body.password,
            port=body.port,
            tables=body.tables,
            max_rows=body.max_rows,
            space_id=body.space_id,
            encrypt=body.encrypt,
            trust_server_certificate=body.trust_server_certificate,
        )
    except IngestBusy as exc:
        raise _busy_ingest(exc) from exc


class VerifiedQueryIn(BaseModel):
    space_id: str = Field(min_length=1, max_length=128)
    question: str = Field(min_length=1, max_length=2000)
    sql: str = Field(min_length=1, max_length=8000)
    synonyms: list[str] = Field(default_factory=list, max_length=32)


@router.post("/verified-queries")
def register_verified_query_route(
    body: VerifiedQueryIn,
    cortex: CortexDep,
    settings: SettingsDep,
) -> dict[str, Any]:
    """Steward-register a Space-scoped question→SQL asset (VQ-02)."""
    decision = compliance_gate(
        action="studio.verified_query",
        actor=settings.dms_actor_user_id,
        metadata={
            "task_id": "studio.verified_query",
            "space_id": body.space_id,
        },
        client=cortex,
    )
    enforce(decision)
    try:
        return register_verified_query(
            space_id=body.space_id,
            question=body.question,
            sql=body.sql,
            synonyms=body.synonyms,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/verified-queries")
def list_verified_queries_route(
    cortex: CortexDep,
    settings: SettingsDep,
    space_id: str = Query(..., description="Space that owns the verified assets"),
) -> list[dict[str, Any]]:
    """List verified Q→SQL assets for one Space. Never crosses space_id."""
    decision = compliance_gate(
        action="studio.list_verified_queries",
        actor=settings.dms_actor_user_id,
        metadata={
            "task_id": "studio.list_verified_queries",
            "space_id": space_id,
        },
        client=cortex,
    )
    enforce(decision, mutation=False)
    return list_verified_queries(space_id=space_id)
