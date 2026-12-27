"""Composition root — only module allowed to import dms_executor (.importlinter)."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import dms_executor
from cortex_client import CortexClient
from dms_core.ask import AskServicePort
from dms_core.pipelines import GoldMetricDef
from dms_core.request_owner import may_use_space
from dms_ledger import append_event
from fastapi import HTTPException

logger = logging.getLogger(__name__)

# The app maps this to the named busy answer below, never a 500.
IngestWaitTimeout = dms_executor.IngestWaitTimeout

#: What a user reads when an upload could not get the warehouse file in time.
INGEST_BUSY_MESSAGE = "The data file is in use. Send the upload again in a few seconds."
#: Seconds a client should wait before it sends the upload again.
INGEST_BUSY_RETRY_AFTER_S = 5


def ingest_busy_detail(code: str) -> dict[str, str]:
    """The 409 body for a busy lake. ``code`` names who held it, no driver text."""
    return {"status": "busy, retrying", "code": code, "message": INGEST_BUSY_MESSAGE}


def build_ask_service(
    cortex: CortexClient | None,
    *,
    openvault_url: str | None = None,
) -> AskServicePort:
    from dms_api.settings import get_settings

    settings = get_settings()
    ov_url = openvault_url or settings.openvault_url
    exe = dms_executor.Executor(cortex=cortex, openvault_url=ov_url)
    exe.learned_asker = str(settings.dms_actor_user_id or "").strip()
    exe.startup()
    return exe


def bronze_ingest(
    *,
    filename: str,
    data: bytes,
    space_id: str | None = None,
) -> dms_executor.IngestReceipt:
    return dms_executor.ingest_csv_bytes(filename=filename, data=data, space_id=space_id)


def bronze_list(*, space_id: str | None = None):
    if not may_use_space(space_id):
        return []
    return dms_executor.list_bronze_tables(space_id=space_id)


def warehouse_tables(*, space_id: str | None = None):
    if not may_use_space(space_id):
        return []
    return dms_executor.list_warehouse_tables(space_id=space_id)


def sql_tables_read(sql: str | None) -> tuple[str, ...]:
    """BANK-02 - tables an executed statement reads, via the executor's one parser."""
    return dms_executor.tables_read_by_sql(sql)


def sql_tables_read_checked(sql: str | None) -> tuple[tuple[str, ...], bool]:
    """BANK-02 - ``(tables, approximate)``. Never parses an unbounded statement."""
    return dms_executor.tables_read_checked_by_sql(sql)


def reveal_origin_uri(path: str) -> dict[str, Any]:
    """REVEAL-01 — Explorer reveal for an allowlisted filesystem origin_uri."""
    return dms_executor.reveal_path(path)


def search_document_chunks(
    *,
    space_id: str,
    q: str,
    limit: int = 8,
    source_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """RAG-02 — ranked chunk search. Space filter is applied in SQL, not after."""
    from dms_core.control_plane.document_chunks import search_chunks

    from dms_api.settings import get_settings

    settings = get_settings()
    if not settings.database_url:
        return []
    return search_chunks(
        settings.database_url,
        tenant_id=settings.dms_tenant_id,
        space_id=space_id,
        q=q,
        top_k=limit,
        source_ids=source_ids,
    )


def list_document_chunks(*, space_id: str) -> list[dict[str, Any]]:
    """RAG-01 — steward list of one Space's chunks. Never crosses ``space_id``."""
    from dms_core.control_plane.document_chunks import list_chunks

    from dms_api.settings import get_settings

    settings = get_settings()
    if not settings.database_url:
        return []
    return list_chunks(
        settings.database_url,
        tenant_id=settings.dms_tenant_id,
        space_id=space_id,
    )


def warehouse_preview(table: str, *, limit: int = 100, offset: int = 0):
    return dms_executor.preview_warehouse_table(table, limit=limit, offset=offset)


def result_page(result_id: str, *, offset: int = 0, limit: int = 50) -> dict[str, Any]:
    try:
        return dms_executor.page_stored_result(result_id, offset=offset, limit=limit)
    except dms_executor.ResultNotFound as exc:
        raise LookupError(str(exc)) from exc


def result_download(result_id: str, fmt: str) -> tuple[bytes, str, str]:
    try:
        return dms_executor.download_stored_result(result_id, fmt)
    except dms_executor.ResultNotFound as exc:
        raise LookupError(str(exc)) from exc


def bronze_preview(table: str, *, limit: int = 100, offset: int = 0):
    return dms_executor.preview_bronze_table(table, limit=limit, offset=offset)


def library_tree(
    *,
    sources: list[dict[str, Any]],
    bronze: list[dict[str, Any]],
    warehouse: list[dict[str, Any]],
    space_id: str | None = None,
    space_name: str | None = None,
) -> dict[str, Any]:
    return dms_executor.build_library_tree(
        sources=sources,
        bronze_tables=bronze,
        warehouse_tables=warehouse,
        space_id=space_id,
        space_name=space_name,
        promote_targets=[] if space_id else dms_executor.list_promote_targets(),
    )


def build_validated_envelope(**kwargs: Any) -> dict[str, Any]:
    """Composition-root wrapper so routes never import dms_executor.envelope."""
    env = dms_executor.build_answer_envelope(**kwargs)
    dms_executor.assert_envelope_valid(env)
    return env


def scrub_ask_envelope(env: dict[str, Any]) -> dict[str, Any]:
    """Scrub an ask envelope built outside ``live_ask``. Opens no connection.

    Routes stay off ``dms_executor``. No turn resolved a grant set for
    these, so nothing is granted. Loop SQL and ``raw_reply`` are not
    rewritten.
    """
    if not isinstance(env, dict):
        return env
    return dms_executor.hide_echo(env, "")


class IngestBusy(Exception):
    """Lake still has readers. Studio maps this to HTTP 409, never 500.

    ``code`` is the timeout's own: ``ingest_wait_timeout`` for a reader in this
    process, ``warehouse_busy`` for another process (Cortex) holding the file.
    """

    def __init__(self, code: str = "ingest_wait_timeout") -> None:
        super().__init__(code)
        self.code = code


def batch_ingest(
    files: Sequence[tuple[str, bytes | Path]], *, space_id: str | None = None, actor: str = ""
) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        receipt = dms_executor.ingest_batch(files, space_id=space_id).to_dict()
        if receipt.get("ingested"):
            auto_onto = auto_onto_after_landing(space_id=space_id, trigger="upload", actor=actor)
            if auto_onto is not None:
                receipt["auto_onto"] = auto_onto
        return receipt

    try:
        return dms_executor.ingest_after_readers(_run)
    except dms_executor.IngestWaitTimeout as exc:
        raise IngestBusy(exc.code) from exc


def auto_onto_after_landing(
    *, space_id: str | None, trigger: str, actor: str = ""
) -> dict[str, Any] | None:
    """ONTO-AUTODRAFT-01: queue a proposed-only draft for the Space. Flag off: None.

    The job reads the Space's granted tables when it starts. It never approves;
    a refusal or model failure is recorded on the job, never raised here.
    """
    if not space_id:
        return None
    path = dms_executor.warehouse_path()

    def tables() -> list[str]:
        return dms_executor.Executor(cortex=None, warehouse_path=path).grantable_tables(
            space_id=space_id
        )

    try:
        return dms_executor.auto_onto_after_landing(
            space_id=space_id,
            warehouse=path,
            tables=tables,
            trigger=trigger,
            actor=actor or "system:auto-onto",
        )
    except Exception as exc:  # noqa: BLE001 - a landing never fails on the draft
        logger.warning("auto ontology draft not queued for %s: %s", space_id, exc)
        return None


def xlsx_orch_crosscheck(
    pack: dict[str, Any],
    *,
    workbook_path: str = "",
    pack_id: str | None = None,
) -> dict[str, Any]:
    return dms_executor.run_crosscheck(pack, workbook_path=workbook_path, pack_id=pack_id)


def xlsx_orch_extract(
    *,
    pack_id: str,
    space_id: str,
    producer: str,
    result_path: str = "",
    filename: str = "",
    data: bytes | None = None,
) -> dict[str, Any]:
    return dms_executor.run_extract(
        pack_id=pack_id,
        space_id=space_id,
        producer=producer,
        result_path=result_path,
        filename=filename,
        data=data,
    )


def register_verified_query(
    *,
    space_id: str,
    question: str,
    sql: str,
    synonyms: list[str] | None = None,
) -> dict[str, Any]:
    return dms_executor.register_verified_query(
        space_id=space_id,
        question=question,
        sql=sql,
        synonyms=synonyms,
        dialect=dms_executor.SERVING_DIALECT,
    )


def list_verified_queries(*, space_id: str) -> list[dict[str, Any]]:
    return dms_executor.list_verified_queries(space_id=space_id)


def get_space_period(*, space_id: str) -> str | None:
    return dms_executor.period_end(space_id)


def set_space_period(space_id: str, day: str | None, actor: str) -> str | None:
    return dms_executor.set_period_end(space_id=space_id, day=day, actor=actor)


def propose_space_knowledge(
    *,
    space_id: str,
    body: str,
    sql_fragment: str | None,
    actor: str,
) -> dict[str, Any]:
    return dms_executor.propose_space_knowledge_note(
        space_id=space_id,
        body=body,
        sql_fragment=sql_fragment,
        actor=actor,
    )


def approve_space_knowledge(*, note_id: str, actor: str) -> dict[str, Any]:
    return dms_executor.approve_space_knowledge_note(note_id=note_id, actor=actor)


def revise_space_knowledge(
    *,
    note_id: str,
    body: str,
    sql_fragment: str | None,
    actor: str,
) -> dict[str, Any]:
    return dms_executor.revise_space_knowledge_note(
        note_id=note_id,
        body=body,
        sql_fragment=sql_fragment,
        actor=actor,
    )


def list_space_knowledge(*, space_id: str) -> list[dict[str, Any]]:
    return dms_executor.list_space_knowledge_notes(space_id=space_id)


def preview_adjusted_sql(*, space_id: str, sql: str) -> dict[str, Any]:
    return dms_executor.preview_adjusted_sql(
        space_id=space_id,
        sql=sql,
        dialect=dms_executor.SERVING_DIALECT,
    )


def run_gated_sql(*, space_id: str, sql: str) -> dict[str, Any]:
    """Grant-checked read-only run. No feature flag of its own.

    Same gates as steward Adjust preview (``validate_compiled_sql`` then
    ``run_readonly``), plus rule 16 and the other model-SQL checks.
    Does not require ``DMS_STUDIO_ADJUST``.
    """
    return dms_executor.run_gated_sql(
        sql=sql,
        space_id=space_id,
        dialect=dms_executor.SERVING_DIALECT,
        model_checks=True,
    )


def import_semantic_file(
    raw: bytes,
    *,
    space_id: str,
    dry_run: bool,
    actor: str,
) -> dict[str, Any]:
    return dms_executor.import_semantic_file(raw, space_id=space_id, dry_run=dry_run, actor=actor)


def export_semantic_space(*, space_id: str, export_format: str) -> dict[str, Any]:
    return dms_executor.export_semantic_space(space_id=space_id, export_format=export_format)


def approve_semantic_examples(*, space_id: str, actor: str) -> int:
    return dms_executor.approve_semantic_examples(space_id=space_id, actor=actor)


def save_steward_adjusted(
    *,
    space_id: str,
    question: str,
    sql: str,
    actor: str,
) -> dict[str, Any] | None:
    return dms_executor.save_steward_adjusted(
        space_id=space_id,
        question=question,
        sql=sql,
        actor=actor,
        dialect=dms_executor.SERVING_DIALECT,
    )


def _feedback_on() -> bool:
    return os.environ.get("DMS_FEEDBACK_LOOP", "0").strip() == "1"


def feedback_enabled() -> bool:
    return dms_executor.feedback_loop.enabled()


def note_ask_outcome(
    *,
    question: str,
    space_id: str | None,
    envelope: dict[str, Any] | None,
    error: BaseException | None,
    executed: Any = None,
) -> None:
    if not _feedback_on():
        return
    statements = getattr(executed, "statements", None)
    dms_executor.feedback_loop.note_ask_outcome(
        question=question,
        space_id=space_id,
        envelope=envelope,
        error=error,
        executed=statements if isinstance(statements, tuple) else None,
    )


def attach_feedback_runs(body: dict[str, Any]) -> dict[str, Any]:
    if not _feedback_on():
        return body
    return dms_executor.feedback_loop.attach_runs(body)


def feedback_thumb(**kwargs: Any) -> dict[str, Any]:
    return dms_executor.feedback_loop.record_thumb(
        **kwargs, dialect=dms_executor.SERVING_DIALECT
    )


def feedback_fix(**kwargs: Any) -> dict[str, Any]:
    return dms_executor.feedback_loop.run_fix(**kwargs, dialect=dms_executor.SERVING_DIALECT)


def feedback_queue(**kwargs: Any) -> dict[str, Any]:
    return dms_executor.feedback_loop.queue_review(
        **kwargs, dialect=dms_executor.SERVING_DIALECT
    )


def feedback_approve(**kwargs: Any) -> dict[str, Any]:
    return dms_executor.feedback_loop.approve_review(
        **kwargs, dialect=dms_executor.SERVING_DIALECT
    )


def feedback_report(**kwargs: Any) -> dict[str, Any]:
    return dms_executor.feedback_loop.report_problem(**kwargs)


def feedback_audits() -> list[dict[str, Any]]:
    return dms_executor.feedback_loop.audit_rows()


def feedback_reviews() -> list[dict[str, Any]]:
    return dms_executor.feedback_loop.review_rows()


def feedback_review_space(review_id: str) -> str | None:
    return dms_executor.feedback_loop.review_space(review_id)


def create_draft_owner(session_id: str) -> tuple[str, str] | None:
    """(Space, maker) of a Create session file. None when there is no such session."""
    return dms_executor.create_draft_owner(session_id)


def sql_source_describe(
    *,
    kind: str,
    host: str,
    database: str,
    port: int | None = None,
) -> str:
    """Credential-free source label for the gate metadata. Dummy user, empty password."""
    cfg = dms_executor.SourceConfig(
        kind=kind,  # type: ignore[arg-type]
        host=host,
        database=database,
        user="gate",
        password="",
        port=port,
    )
    return cfg.describe()


def load_vault_secret(cred_ref: str) -> str:
    """Reveal one OpenVault secret by reference. The value is not logged."""
    from dms_api.settings import get_settings

    settings = get_settings()
    minter = dms_executor.ManifestMinter(openvault_url=settings.openvault_url)
    try:
        return minter.resolve_credential(cred_ref)
    finally:
        minter.close()


def service_bearer_id(authorization: str | None) -> str | None:
    """Id of the configured OpenVault service bearer, or None.

    Accepts ``Authorization: Bearer <token>`` only. A missing header is None
    (the SQL route keeps its old behaviour). A present header that does not
    match is also None; the route turns that into 401 when the header was sent.
    """
    raw = (authorization or "").strip()
    if not raw.lower().startswith("bearer "):
        return None
    presented = raw[7:].strip()
    if not presented:
        return None
    return dms_executor.match_service_bearer(presented)


def effective_space_source_counts(records: list[Any]) -> dict[str, int]:
    """Combine control-plane source_count with landed bronze sources per Space."""
    if not records:
        return {}
    bronze_counts = dms_executor.bronze_source_counts_by_space()
    out: dict[str, int] = {}
    for rec in records:
        sid = str(rec.id)
        base = int(rec.source_count or 0)
        canon = dms_executor.canonical_space_id(sid)
        file_n, sql_n = bronze_counts.get(canon, (0, 0))
        out[sid] = base + file_n + (sql_n if base == 0 else 0)
    return out


def _space_payload(record: Any) -> dict[str, Any]:
    counts = effective_space_source_counts([record])
    return {
        "id": record.id,
        "name": record.name,
        "source_count": counts.get(str(record.id), record.source_count),
        "member_count": record.member_count,
    }


def bind_connected_space(
    *,
    store: Any,
    space_id: str | None,
    space_name: str | None,
    connector_id: str,
    exposed: list[str],
    grant_tables: list[str] | None,
    actor: str,
    token_id: str,
) -> dict[str, Any]:
    """Register a Space and grant only names the connector already listed.

    ``grant_tables is None`` grants the whole listing. A name that is not in
    the listing is refused. The book is in-memory (Postgres grants stay parked).
    """
    from uuid import uuid4

    from dms_core.control_plane.connect_grants import (
        clean_tables,
        register_source,
    )
    from dms_core.control_plane.connect_grants import grant_tables as grant_book

    listed = clean_tables(exposed)
    if grant_tables is None:
        chosen = listed
    else:
        chosen = clean_tables(grant_tables)
        if any(table not in listed for table in chosen):
            raise ValueError("table_not_exposed")
    if space_id:
        record = store.get(space_id)
        if record is None:
            raise ValueError("space_not_found")
        bound_id = space_id
    else:
        record = store.create((space_name or "").strip() or f"connected-{uuid4().hex[:8]}")
        bound_id = str(record.id)
    source_id = str(uuid4())
    register_source(
        source_id=source_id,
        space_id=bound_id,
        connector_id=connector_id,
        exposed=list(listed),
        actor=actor,
        token_id=token_id,
    )
    granted: tuple[str, ...] = ()
    if chosen:
        granted = grant_book(
            source_id=source_id,
            tables=list(chosen),
            actor=actor,
            token_id=token_id,
        )
    return {
        "space": _space_payload(record),
        "source_id": source_id,
        "connector_id": connector_id,
        "exposed_tables": list(listed),
        "granted_tables": list(granted),
    }


def _resolve_connect_secret(ask: Any, credential_ref: str) -> str:
    """Call the OpenVault client already on the ask service. No logging."""
    from dms_core.control_plane.connect_secrets import ConnectCredentialError

    minter = getattr(ask, "_minter", None)
    resolve = getattr(minter, "resolve_credential", None)
    if not callable(resolve):
        raise ConnectCredentialError()
    try:
        secret = resolve(credential_ref)
    except ConnectCredentialError:
        raise
    except Exception:
        raise ConnectCredentialError() from None
    if not isinstance(secret, str) or secret == "":
        raise ConnectCredentialError()
    return secret


def connect_registered_source(
    *,
    store: Any,
    ask: Any,
    connector_id: str,
    space_name: str,
    grant_tables: list[str] | None,
    credential_ref: str,
    actor: str,
    token_id: str,
) -> dict[str, Any]:
    """Resolve the OpenVault reference, read the listing, grant through the book.

    The resolved secret is an argument to the connector and is then dropped.
    It is not written to the grant book or the audit row.
    """
    secret = _resolve_connect_secret(ask, credential_ref)
    try:
        try:
            exposed = dms_executor.connector_tables(connector_id, secret)
        except KeyError:
            raise ValueError("connector_unknown") from None
    finally:
        secret = ""
    return bind_connected_space(
        store=store,
        space_id=None,
        space_name=space_name,
        connector_id=connector_id,
        exposed=exposed,
        grant_tables=grant_tables,
        actor=actor,
        token_id=token_id,
    )


def grant_connected_tables(
    *,
    source_id: str,
    tables: list[str],
    actor: str,
    token_id: str,
) -> dict[str, Any]:
    from dms_core.control_plane.connect_grants import grant_tables as grant_book
    from dms_core.control_plane.connect_grants import source_for

    src = source_for(source_id)
    if src is None:
        raise KeyError(source_id)
    granted = grant_book(source_id=source_id, tables=tables, actor=actor, token_id=token_id)
    return {
        "source_id": source_id,
        "space_id": src.space_id,
        "granted_tables": list(granted),
    }


def revoke_connected_tables(
    *,
    source_id: str,
    tables: list[str],
    actor: str,
    token_id: str,
) -> dict[str, Any]:
    from dms_core.control_plane.connect_grants import revoke_tables, source_for

    src = source_for(source_id)
    if src is None:
        raise KeyError(source_id)
    revoked = revoke_tables(source_id=source_id, tables=tables, actor=actor, token_id=token_id)
    return {
        "source_id": source_id,
        "space_id": src.space_id,
        "revoked_tables": list(revoked),
    }


def connect_audit_rows() -> list[dict[str, Any]]:
    from dms_core.control_plane.connect_grants import audit_rows

    return audit_rows()


def grant_askback_space(token: str) -> str | None:
    """The Space of a stored access card, or None when this caller has no such card."""
    try:
        held = dms_executor.grant_askback._peek(token)
    except KeyError:
        return None
    return str(held.get("space_id") or "") or None


def apply_grant_askback(
    *,
    token: str,
    action: str,
    allow: bool,
    role: str,
    actor: str,
    rerun: Any,
    warehouse: Any = None,
    dialect: str | None = None,
    formula: str | None = None,
    candidate: str | None = None,
) -> dict[str, Any]:
    """Steward grant, a filed measure, or a pick. The ask service re-runs the question."""
    from dms_core.control_plane.onto_data import ontology_data_store

    return dms_executor.grant_askback_action(
        token=token,
        action=action,
        allow=allow,
        role=role,
        actor=actor,
        token_id=actor,
        store=ontology_data_store(),
        rerun=rerun,
        warehouse=warehouse,
        dialect=dialect,
        formula=formula,
        candidate=candidate,
    )


def sql_source_ingest(
    *,
    kind: str,
    host: str,
    database: str,
    user: str,
    password: str,
    port: int | None = None,
    tables: list[str] | None = None,
    max_rows: int | None = None,
    space_id: str | None = None,
    encrypt: bool = True,
    trust_server_certificate: bool = False,
) -> dict[str, Any]:
    """Pull a SQL source into bronze. Receipt is built field-by-field, never asdict."""
    ceiling = dms_executor.DEFAULT_MAX_ROWS
    cap = ceiling if max_rows is None else min(int(max_rows), ceiling)
    if cap < 1:
        raise HTTPException(
            status_code=400,
            detail={"code": "bad_request", "message": "max_rows must be >= 1"},
        )
    try:
        cfg = dms_executor.SourceConfig(
            kind=kind,  # type: ignore[arg-type]
            host=host,
            database=database,
            user=user,
            password=password,
            port=port,
            encrypt=encrypt,
            trust_server_certificate=trust_server_certificate,
        )
        extract = dms_executor.ingest_after_readers(
            lambda: dms_executor.ingest_source_database(
                cfg, tables=tables, max_rows=cap, space_id=space_id
            )
        )
    except dms_executor.IngestWaitTimeout as exc:
        raise IngestBusy() from exc
    except dms_executor.SourceConnectionError as exc:
        raise HTTPException(
            status_code=502,
            detail={"code": "source_unreachable", "message": str(exc)},
        ) from None
    except dms_executor.UnknownSourceTable as exc:
        raise HTTPException(
            status_code=404,
            detail={"code": "source_table_unknown", "message": str(exc)},
        ) from None
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "bad_request", "message": str(exc)},
        ) from None
    # EPIC-020 clause 2's last two verbs. Before SQLSRC-08 (#156) the manifest
    # the ontology consumes was built, put in this receipt, and dropped, so
    # "measure every link's cardinality against the landed rows, and refuse -
    # naming the link - any link the data violates" ran on no path a customer
    # could reach. It runs here because this is the layer they receive from
    # (R-0001); a refusal derivable only from a bench script is not delivered.
    #
    # It never raises: a link that cannot be measured is reported unverified,
    # the same outcome as one measured and found broken. The rows landed and
    # their provenance is real - only the join is in question.
    links = dms_executor.verify_source_links(extract)
    # F-b: SQL-source bronze reaches Cortex's serving warehouse the same way a
    # Studio upload does; before this only batch ingest synced it.
    sync_state, sync_detail = (
        dms_executor.serving_sync_state() if extract.pulls else ("not_attempted", "nothing landed")
    )
    ontology = _derive_space_ontology(
        extract.manifest_entry, kind=kind, host=host, database=database, space_id=space_id
    )
    receipt = {
        "source": extract.source,
        # CONNECT-TLS-01 (#412): how the login crossed the wire. A landing
        # that did not verify the server says so here, never silently.
        "tls": dms_executor.tls_mode(cfg),
        "tables": [
            {
                "bronze_table": p.bronze_table,
                "source": p.source,
                "row_count": p.row_count,
                "truncated": p.truncated,
                "extracted_at": p.extracted_at,
                # F-e: landed types from the source's declared types; any column
                # left VARCHAR is named with the reason.
                "column_types": dict(p.column_types),
                "untyped_columns": dict(p.untyped_columns),
                "note": p.note,
                **(
                    {
                        "source_name": p.source_name,
                        "column_sources": dict(p.column_sources),
                    }
                    if p.column_sources
                    else {}
                ),
            }
            for p in extract.pulls
        ],
        "serving_sync": {"state": sync_state, "detail": sync_detail},
        "skipped": list(extract.skipped),
        "declared_primary_keys": len(extract.keys.primary_keys),
        "declared_foreign_keys": len(extract.keys.foreign_keys),
        "links": links,
        "ontology": ontology,
    }
    bound = _bind_sql_source(
        extract, kind=kind, host=host, database=database, port=port, space_id=space_id
    )
    if bound is not None:
        receipt["source_id"] = bound["source_id"]
        receipt["exposed_tables"] = bound["exposed_tables"]
        receipt["granted_tables"] = bound["granted_tables"]
    # ONTO-AUTODRAFT-01: after the grants above, which the draft job reads.
    auto_onto = (
        auto_onto_after_landing(space_id=space_id, trigger="sql_source") if extract.pulls else None
    )
    if auto_onto is not None:
        receipt["auto_onto"] = auto_onto
    return receipt


def _bind_sql_source(
    extract: Any,
    *,
    kind: str,
    host: str,
    database: str,
    port: int | None,
    space_id: str | None,
) -> dict[str, Any] | None:
    """Register a landed SQL source on its Space. Tables stay proposed, not granted.

    Off unless ``DMS_SQL_SOURCE_BIND`` is on. No password is stored. The row
    matches ``register_source`` (source, space, connector, exposed). Postgres
    ``dms.data_sources`` gets the same facts when ``DATABASE_URL`` is set.
    """
    from dms_core.control_plane.connect_grants import sql_source_bind_enabled

    if not sql_source_bind_enabled() or not space_id or not extract.pulls:
        return None
    sid = dms_executor.canonical_space_id(space_id)
    names = [p.bronze_table for p in extract.pulls if p.bronze_table]
    if not names:
        return None
    label = sql_source_describe(kind=kind, host=host, database=database, port=port)
    source_id = register_landed_sql_source(space_id=sid, ref=label, names=names)
    if source_id is None:
        return None
    out: dict[str, Any] = {
        "source_id": source_id,
        "exposed_tables": names,
        "granted_tables": [],
    }
    # READY-04. Flag off: the receipt stays source, exposed, and an empty grant.
    from dms_core.control_plane.ready_flow import grant_enabled, grant_proposal, note_connected

    if grant_enabled():
        note_connected(source_id, sid, names)
        out["grant_proposal"] = grant_proposal(names, source_id)
    return out


def register_landed_sql_source(*, space_id: str, ref: str, names: list[str]) -> str | None:
    """Put a landed source in the grant book and, when Postgres is set, on disk."""
    from uuid import uuid4

    from dms_core.control_plane.connect_grants import register_source

    source_id = str(uuid4())
    actor = os.environ.get("DMS_ACTOR_USER_ID", "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
    try:
        register_source(
            source_id=source_id,
            space_id=space_id,
            connector_id=ref,
            exposed=names,
            actor=actor,
            token_id="studio",
        )
    except ValueError:
        logger.warning("sql source bind skipped: source_exists")
        return None
    _persist_sql_data_source(source_id=source_id, space_id=space_id, ref=ref, exposed=names)
    return source_id


def _persist_sql_grants(source_id: str, granted: tuple[str, ...]) -> None:
    """Keep the grants of a landed source on its ``dms.data_sources`` row."""
    import json
    from uuid import UUID

    url = os.environ.get("DATABASE_URL", "").strip()
    tenant = os.environ.get("DMS_TENANT_ID", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    try:
        UUID(source_id)
        UUID(tenant)
    except ValueError:
        return
    if not url:
        return
    meta = json.dumps({"granted_tables": list(granted), "granted": bool(granted)})
    try:
        import psycopg
        from dms_core.control_plane.session import set_tenant_context

        with psycopg.connect(url) as conn:
            set_tenant_context(conn, tenant, role="steward")
            conn.execute(
                "UPDATE dms.data_sources SET meta = meta || %s::jsonb "
                "WHERE id = %s AND kind = 'sql'",
                (meta, source_id),
            )
            conn.commit()
    except Exception as exc:  # noqa: BLE001 - the grant stands for this process
        logger.warning("sql source grants not saved: %s", type(exc).__name__)


def restore_landed_sql_sources(database_url: str, tenant_id: str) -> None:
    """Rebuild the in-process grant book from ``dms.data_sources`` at startup."""
    import psycopg
    from dms_core.control_plane.connect_grants import bind_grant_writer
    from dms_core.control_plane.session import set_tenant_context

    bind_grant_writer(_persist_sql_grants)
    try:
        with psycopg.connect(database_url) as conn:
            set_tenant_context(conn, tenant_id, role="steward")
            found = conn.execute(
                "SELECT id::text, space_id::text, ref, meta FROM dms.data_sources "
                "WHERE kind = 'sql' AND space_id IS NOT NULL AND meta ? 'exposed_tables' "
                "ORDER BY created_at"
            ).fetchall()
    except Exception as exc:  # noqa: BLE001 - tables stay ungranted, which is the safe side
        logger.warning("sql source grants not restored: %s", type(exc).__name__)
        return
    rows = [
        {
            "source_id": source_id,
            "space_id": space_id,
            "connector_id": ref,
            "exposed_tables": meta.get("exposed_tables") or [],
            "granted_tables": meta.get("granted_tables") or [],
        }
        for source_id, space_id, ref, meta in found
    ]
    _rehydrate(rows, actor="restart", token_id="restart")


def _persist_sql_data_source(
    *,
    source_id: str,
    space_id: str,
    ref: str,
    exposed: list[str],
) -> None:
    """Insert ``dms.data_sources`` when Postgres is configured. Never stores a secret."""
    import json
    from uuid import UUID

    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return
    tenant = os.environ.get("DMS_TENANT_ID", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    try:
        UUID(source_id)
        UUID(space_id)
        UUID(tenant)
    except ValueError:
        return
    meta = json.dumps({"connector_id": ref, "exposed_tables": exposed, "granted": False})
    try:
        import psycopg
        from dms_core.control_plane.session import set_tenant_context

        with psycopg.connect(url) as conn:
            set_tenant_context(conn, tenant, role="steward")
            conn.execute(
                """
                INSERT INTO dms.data_sources
                  (id, tenant_id, space_id, kind, ref, scope, meta)
                VALUES (%s, %s, %s, 'sql', %s, 'team', %s::jsonb)
                """,
                (source_id, tenant, space_id, ref, meta),
            )
            conn.commit()
    except Exception as exc:  # noqa: BLE001 - the land stands; the receipt names the miss
        logger.warning("sql source data_sources insert failed: %s", type(exc).__name__)


def _derive_space_ontology(
    entry: dict[str, Any],
    *,
    kind: str,
    host: str,
    database: str,
    space_id: str | None,
) -> dict[str, Any]:
    """ONTO-DERIVE-01: derive, verify, store the Space's ontology from this pull.

    Never fails the ingest (the rows landed and their provenance is real), and
    never hides a failure: the receipt says ``derived: false`` and why.
    """
    if not space_id:
        return {"derived": False, "reason": "no space_id: an ontology belongs to a Space"}
    try:
        catalog = dms_executor.bronze_catalog(entry)
        return dms_executor.derive_and_store(
            catalog,
            space_id=dms_executor.canonical_space_id(space_id),
            identity=dms_executor.source_identity(kind, host, database, catalog),
            warehouse=dms_executor.warehouse_path(),
        )
    except Exception as exc:  # noqa: BLE001 - named on the receipt, never raised
        logger.warning("ontology derive failed for %s: %s", space_id, exc)
        return {"derived": False, "reason": f"{type(exc).__name__}: {str(exc)[:200]}"}


def space_ontology(space_id: str) -> dict[str, Any]:
    """GET view: every source's ontology for the Space, status per object and link."""
    try:
        views = dms_executor.space_ontology_views(dms_executor.canonical_space_id(space_id))
    except Exception as exc:  # noqa: BLE001 - named, never a bare 500
        raise _store_unavailable(exc) from None
    return {
        "space_id": space_id,
        "derived": bool(views),
        "ontologies": views,
        **(
            {}
            if views
            else {
                "reason": "no ontology has been derived for this Space; ingest a SQL "
                "source into it or POST .../ontology/derive"
            }
        ),
    }


def space_ontology_rederive(
    space_id: str,
    *,
    source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Re-derive for an existing Space. Never pulls rows.

    With ``source`` (a SQL connection): read the source catalog (keys only) and
    match it to the tables already landed for this Space from that source.
    Without: re-measure every stored catalog against the bronze rows as they
    are now. A Space with neither is a named 409.
    """
    canon = dms_executor.canonical_space_id(space_id)
    warehouse = dms_executor.warehouse_path()
    try:
        return _rederive(space_id, canon, warehouse, source)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - the store, never a bare 500
        raise _store_unavailable(exc) from None


def activate_space_ontology_version(
    space_id: str, version_id: str, *, actor: str
) -> dict[str, Any]:
    """ONTO-STORE-01: a steward confirms a proposed source version for the Space.

    The caller checks the flag, the steward grant and ``compliance_gate``. A
    refusal is a 409 naming why; an unknown or other Space's version is 404.
    """
    from uuid import UUID

    from dms_core.control_plane.onto_activate import ActivateRefused, activate_version

    canon = dms_executor.canonical_space_id(space_id)
    try:
        space = UUID(str(canon))
        version = UUID(str(version_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="version_not_found") from None
    try:
        return activate_version(
            dms_executor.ontology_store(), space_id=space, version_id=version, actor=actor
        )
    except ActivateRefused as exc:
        code = 404 if exc.code == "version_not_found" else 409
        raise HTTPException(status_code=code, detail=exc.code) from None
    except Exception as exc:  # noqa: BLE001 - the store, never a bare 500
        raise _store_unavailable(exc) from None


def _store_unavailable(exc: Exception) -> HTTPException:
    logger.warning("ontology store unavailable: %s", exc)
    return HTTPException(
        status_code=503,
        detail={
            "code": "ontology_store_unavailable",
            "message": "the Space ontology store could not be read or written just now",
        },
    )


def _rederive(
    space_id: str, canon: str, warehouse: Any, source: dict[str, Any] | None
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    if source is not None:
        try:
            cfg = dms_executor.SourceConfig(**source)
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=422, detail={"code": "bad_request", "message": str(exc)}
            ) from None
        try:
            keys = dms_executor.list_source_keys(cfg)
        except Exception as exc:  # noqa: BLE001 - any driver failure is the source's
            message = (
                str(exc)
                if isinstance(exc, dms_executor.SourceConnectionError)
                else f"could not read keys from {cfg.describe()} ({type(exc).__name__})"
            )
            raise HTTPException(
                status_code=502, detail={"code": "source_unreachable", "message": message}
            ) from None
        prefix = cfg.describe() + "#"
        tables = []
        for pull in dms_executor.list_source_pulls(space_id=canon):
            ref = str(pull.get("ref") or "")
            if not ref.startswith(prefix):
                continue
            schema, _, name = ref[len(prefix) :].partition(".")
            tables.append(
                {
                    "schema": schema,
                    "table": name,
                    "path": pull["bronze_table"],
                    "truncated": bool(pull.get("truncated")),
                }
            )
        if not tables:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "no_landed_tables",
                    "message": f"nothing from {cfg.describe()} has been ingested into this Space",
                },
            )
        catalog = dms_executor.bronze_catalog(
            {
                "source": cfg.describe(),
                "tables": tables,
                "primary_keys": {k: list(v) for k, v in keys.primary_keys.items()},
                "foreign_keys": [
                    {
                        "name": fk.name,
                        "from_table": fk.from_table,
                        "from_column": fk.from_column,
                        "to_table": fk.to_table,
                        "to_column": fk.to_column,
                    }
                    for fk in sorted(keys.foreign_keys, key=lambda f: (f.name, f.ordinal))
                ],
            }
        )
        results.append(
            dms_executor.derive_and_store(
                catalog,
                space_id=canon,
                identity=dms_executor.source_identity(cfg.kind, cfg.host, cfg.database, catalog),
                warehouse=warehouse,
            )
        )
    else:
        for identity, catalog in dms_executor.stored_catalogs_by_source(canon):
            if identity.kind == "upload":
                continue
            results.append(
                dms_executor.derive_and_store(
                    catalog, space_id=canon, identity=identity, warehouse=warehouse
                )
            )
        upload_catalog = dms_executor.derive_upload_catalog(canon, warehouse=warehouse)
        if upload_catalog is not None:
            results.append(
                dms_executor.derive_and_store(
                    upload_catalog,
                    space_id=canon,
                    identity=dms_executor.source_identity(
                        "upload", "local", canon, upload_catalog
                    ),
                    warehouse=warehouse,
                )
            )
        if not results:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "no_catalog",
                    "message": "this Space has no stored source catalog; send the source "
                    "connection to read its keys",
                },
            )
    return {"space_id": space_id, "rederived": len(results), "ontologies": results}


def bind_ontology_store(database_url: str, tenant_id: str) -> None:
    """Durable ontology store for a Postgres-bound API (same tenant as Spaces)."""
    from dms_core.control_plane.onto_store import PostgresOntologyStore

    dms_executor.set_ontology_store(PostgresOntologyStore(database_url, tenant_id=tenant_id))


class _OntologyUnread(Exception):
    """The Space ontology store raised. The page must not invent a spine."""


_ONTOLOGY_REASONS = {
    "space_required": "Select a Space. Ontology is not read from a default Space.",
    "empty_store": "This Space has no approved ontology in the store.",
    "store_unreadable": "The ontology store could not be read.",
}


def tag_refusal_text(table: str, column: str, check: Any) -> str:
    """ONTO-CONFIRM-UX-01: the refusal sentence for a ``non_personal`` tag.

    Names the column and the PII kind found, never a value. No check is an
    unread column.
    """
    if not isinstance(check, dms_executor.TagCheck):
        check = dms_executor.TagCheck(ok=False, code="unreadable")
    return dms_executor.tag_refusal_text(table, column, check)


def tag_sample_digest(check: Any) -> str | None:
    """124c: the digest of a clear check's samples, or None when it holds none."""
    if not isinstance(check, dms_executor.TagCheck) or not check.ok:
        return None
    return dms_executor.tag_sample_digest(check.samples)


def read_live_ontology(section: str, *, space_id: str | None) -> dict[str, Any]:
    """The ontology page body for one Space.

    ``space_ontology`` views plus approved onto_data items for ``space_id``.
    No Space id, an empty store, or an unreadable store is ``ok: false`` with
    ``reason`` set. Never the seeded Finance id, and never ``ontology_spine.yaml``.
    No Cortex call.
    """
    resolved = (space_id or "").strip()
    if not resolved:
        return _honest_ontology(section, "", "space_required")
    try:
        views = _space_views(resolved)
        approved = _approved_for_space(resolved)
    except _OntologyUnread:
        return _honest_ontology(section, resolved, "store_unreadable")
    if not views and not approved:
        return _honest_ontology(section, resolved, "empty_store")
    return _ontology_body(
        section, resolved, _payload_from_store(views, approved), ok=True, source="store", reason=""
    )


def _honest_ontology(section: str, space_id: str, reason: str) -> dict[str, Any]:
    return _ontology_body(
        section,
        space_id,
        {
            "object_types": [],
            "link_types": [],
            "action_types": [],
            "functions": [],
            "metrics": [],
        },
        ok=False,
        source="none",
        reason=reason,
    )


def _ontology_body(
    section: str,
    space_id: str,
    payload: dict[str, Any],
    *,
    ok: bool,
    source: str,
    reason: str,
) -> dict[str, Any]:
    nodes, edges = _graph(payload)
    return {
        "ok": ok,
        "section": section or "summary",
        "space_id": space_id,
        "source": source,
        "reason": reason,
        "hint": _ONTOLOGY_REASONS.get(reason, ""),
        "counts": _ontology_counts(payload),
        "object_types": payload["object_types"],
        "link_types": payload["link_types"],
        "action_types": payload["action_types"],
        "functions": payload["functions"],
        "metrics": payload["metrics"],
        "nodes": nodes,
        "edges": edges,
    }


def _space_views(space_id: str) -> list[dict[str, Any]]:
    try:
        views = dms_executor.space_ontology_views(space_id)
    except Exception as exc:  # noqa: BLE001 - a down store is a named reason, not a 500
        logger.warning("space ontology unreadable (%s)", type(exc).__name__)
        raise _OntologyUnread from exc
    return [view for view in views if isinstance(view, dict)]


def _approved_for_space(space_id: str) -> list[dict[str, Any]]:
    """Approved onto_data items whose version belongs to this Space.

    ``DMS_ONTO_SPACE_SCOPE`` on uses ``approved_items(space_id)``, which also
    keeps a steward-marked tenant-wide version. Off, this stays the Space
    match it had before that flag.
    """
    from dms_core.control_plane.onto_data import (
        _public_item,
        onto_space_scope_enabled,
        ontology_data_store,
    )

    store = ontology_data_store()
    if onto_space_scope_enabled():
        try:
            return list(store.approved_items(space_id))
        except Exception as exc:  # noqa: BLE001 - a down store is a named reason, not a 500
            logger.warning("approved ontology items unreadable (%s)", type(exc).__name__)
            raise _OntologyUnread from exc
    versions = getattr(store, "_versions", None)
    if isinstance(versions, dict):
        try:
            items = store.approved_items()
        except Exception as exc:  # noqa: BLE001 - a down store is a named reason, not a 500
            logger.warning("approved ontology items unreadable (%s)", type(exc).__name__)
            raise _OntologyUnread from exc
        out: list[dict[str, Any]] = []
        for item in items:
            version = versions.get(item.get("version_id"))
            if version is not None and str(getattr(version, "space_id", "") or "") == space_id:
                out.append(item)
        return out
    connect = getattr(store, "_connect", None)
    tenant_of = getattr(store, "_tenant", None)
    if not callable(connect) or not callable(tenant_of):
        return []
    try:
        from dms_core.control_plane.onto_data import _item_from_db
        from dms_core.control_plane.session import set_tenant_context

        conn = connect()
        try:
            set_tenant_context(conn, tenant_of(None), role="steward")
            rows = conn.execute(
                """
                SELECT i.id::text, i.tenant_id::text, i.version_id::text, i.kind,
                       i.payload, i.status, i.source, i.provenance, i.created_by::text,
                       i.approved_by, i.approval_ref, i.ts
                  FROM dms.ontology_items i
                  JOIN dms.ontology_versions v ON v.id = i.version_id
                 WHERE i.status = 'approved' AND v.space_id = %s::uuid
                 ORDER BY i.ts, i.id
                """,
                (space_id,),
            ).fetchall()
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - missing table or a non-uuid id
        logger.warning("approved ontology items unreadable (%s)", type(exc).__name__)
        raise _OntologyUnread from exc
    return [_public_item(_item_from_db(row)) for row in rows]


def _payload_from_store(
    views: list[dict[str, Any]], approved: list[dict[str, Any]]
) -> dict[str, Any]:
    objects: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    metrics: list[dict[str, Any]] = []
    seen_objects: set[str] = set()
    seen_links: set[str] = set()
    seen_metrics: set[str] = set()

    def add_object(row: dict[str, Any] | None) -> None:
        if row is None or row["id"] in seen_objects:
            return
        seen_objects.add(row["id"])
        objects.append(row)

    def add_link(row: dict[str, Any] | None) -> None:
        if row is None or row["id"] in seen_links:
            return
        seen_links.add(row["id"])
        links.append(row)

    def add_metric(row: dict[str, Any] | None) -> None:
        if row is None or row["id"] in seen_metrics:
            return
        seen_metrics.add(row["id"])
        metrics.append(row)

    for view in views:
        for obj in view.get("objects") or []:
            if isinstance(obj, dict):
                add_object(_object_row(obj))
        for link in view.get("links") or []:
            if isinstance(link, dict):
                add_link(_link_row(link))
    for item in approved:
        payload = item.get("payload")
        if not isinstance(payload, dict):
            continue
        kind = item.get("kind")
        if kind == "object":
            add_object(_object_row(payload))
        elif kind == "link":
            add_link(_link_row(payload))
        elif kind == "measure":
            add_metric(_metric_row(payload))
    return {
        "object_types": objects,
        "link_types": links,
        "action_types": [],
        "functions": [],
        "metrics": metrics,
    }


def _object_row(raw: dict[str, Any]) -> dict[str, Any] | None:
    name = str(raw.get("name") or raw.get("id") or "").strip()
    if not name:
        return None
    properties: list[dict[str, Any]] = []
    for attr in raw.get("attributes") or []:
        if not isinstance(attr, dict):
            continue
        prop = ""
        for key in ("name", "display_name", "source_column"):
            value = attr.get(key)
            if isinstance(value, str) and value.strip():
                prop = value.strip()
                break
        if not prop:
            continue
        column = attr.get("source_column")
        properties.append(
            {
                "name": prop,
                "type": str(attr.get("type") or ""),
                "agent_visible": True,
                # 124c: the stored column a steward's non_personal tag names.
                "column": column.strip() if isinstance(column, str) and column.strip() else prop,
            }
        )
    relation = raw.get("relation") or raw.get("table") or raw.get("source_table")
    return {
        "id": name,
        "relation": relation.strip() if isinstance(relation, str) and relation.strip() else None,
        "description": str(raw.get("description") or ""),
        "primary_key": _key_text(raw.get("key")),
        "properties": properties,
        "property_count": len(properties),
        "sensitive_count": 0,
        "metric_ids": [],
    }


def _link_row(raw: dict[str, Any]) -> dict[str, Any] | None:
    ident = str(raw.get("name") or raw.get("id") or "").strip()
    src = str(raw.get("from") or raw.get("from_object") or "").strip()
    dst = str(raw.get("to") or raw.get("to_object") or "").strip()
    if not ident or not src or not dst:
        return None
    cardinality = raw.get("cardinality")
    return {
        "id": ident,
        "from_object": src,
        "from_property": _first_text(raw.get("from_columns")),
        "to_object": dst,
        "to_property": _first_text(raw.get("to_columns")),
        "cardinality": "" if cardinality is None else str(cardinality),
    }


def _metric_row(raw: dict[str, Any]) -> dict[str, Any] | None:
    ident = str(raw.get("name") or raw.get("id") or "").strip()
    if not ident:
        return None
    named = raw.get("object_types")
    if named is None:
        named = raw.get("objects") or []
    if isinstance(named, str):
        objects = [named]
    elif isinstance(named, list):
        objects = [str(item) for item in named if isinstance(item, str) and item]
    else:
        objects = []
    synonyms = raw.get("synonyms") or []
    return {
        "id": ident,
        "kind": "measure",
        "synonyms": [str(item) for item in synonyms if isinstance(item, str)],
        "result_columns": [],
        "params": [],
        "object_types": objects,
        "sql": "",
    }


def _key_text(value: Any) -> str:
    if isinstance(value, list):
        return ",".join(str(item) for item in value if str(item).strip())
    if isinstance(value, str):
        return value
    return ""


def _first_text(value: Any) -> str:
    if isinstance(value, list) and value:
        return str(value[0])
    return ""


def _ontology_counts(payload: dict[str, Any]) -> dict[str, int]:
    objects = payload["object_types"]
    actions = payload["action_types"]
    tools = sum(1 for row in actions if row.get("kind") == "tool")
    return {
        "object_types": len(objects),
        "properties": sum(int(row["property_count"]) for row in objects),
        "sensitive_properties": sum(int(row["sensitive_count"]) for row in objects),
        "link_types": len(payload["link_types"]),
        "action_types": len(actions),
        "action_tools": tools,
        "action_events": len(actions) - tools,
        "functions": len(payload["functions"]),
        "metrics": len(payload["metrics"]),
    }


def _graph(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    degree = {row["id"]: 0 for row in payload["object_types"]}
    metric_count: dict[str, int] = {}
    for metric in payload["metrics"]:
        for obj in metric.get("object_types") or []:
            metric_count[obj] = metric_count.get(obj, 0) + 1
    edges: list[dict[str, Any]] = []
    for link in payload["link_types"]:
        edges.append(
            {
                "id": link["id"],
                "source": link["from_object"],
                "target": link["to_object"],
                "source_property": link["from_property"],
                "target_property": link["to_property"],
                "cardinality": link["cardinality"],
            }
        )
        for end in (link["from_object"], link["to_object"]):
            if end in degree:
                degree[end] += 1
    nodes = [
        {
            "id": row["id"],
            "label": row["id"],
            "description": row["description"],
            "primary_key": row["primary_key"],
            "property_count": row["property_count"],
            "sensitive_count": row["sensitive_count"],
            "metric_count": metric_count.get(row["id"], 0),
            "degree": degree.get(row["id"], 0),
        }
        for row in payload["object_types"]
    ]
    return nodes, edges


def xlsx_orch_golden(
    *,
    pack_id: str = "",
    space_id: str = "",
    path: str = "",
    producer: str | None = None,
) -> dict[str, Any]:
    return dms_executor.run_golden(pack_id=pack_id, space_id=space_id, path=path, producer=producer)


#: Fields that constitute an ATTESTATION rather than a definition. A caller may say
#: what a metric is; it may not say that the metric was certified, because saying so
#: is the certification. Accepting these from a request body is how an unsigned metric
#: passed the promote gate without ever touching the ledger (PRD-001 F70, dms#76).
ATTESTATION_FIELDS = ("signature", "signed_at", "ledger_entry_id", "steward_id")


def _ledger_append(cortex: CortexClient):
    def _append(*, event_type: str, payload: dict[str, Any], actor: str | None = None):
        return append_event(cortex, event_type=event_type, payload=payload, actor=actor)

    return _append


def _ledger_verify(cortex: CortexClient | None):
    """Read the Cortex chain back — the only verify surface, no local hash chain."""

    def _verify():
        if cortex is None:
            raise RuntimeError("cortex_unavailable")
        return cortex.verify_ledger()

    return _verify


def pipeline_run(
    *,
    actor: str,
    pipeline: str | None = None,
    yaml_text: str | None = None,
    gold_metric: dict[str, Any] | None = None,
    cortex: CortexClient | None = None,
) -> dict[str, Any]:
    """Run a promote pipeline. A gold metric is signed HERE, never accepted as signed.

    ``run_promote`` gates on ``GoldMetricDef.is_signed``, which was
    ``bool(signature and steward_id and signed_at)`` - three plain fields this function
    used to copy straight out of the caller's ``gold_metric`` dict. So a request could
    assert its own certification and the gate believed it, with no ledger entry
    anywhere. Distinct from A-0005: that wrote a false name *into* the chain, this
    bypassed the chain entirely.

    The definition still comes from the caller. The attestation is produced here by an
    actual append *and* a chain readback (``verify_ledger``), and a caller that tries to
    supply one is refused rather than having it silently dropped - a request that
    believes it signed something and was ignored is the same class of lie in the other
    direction (R-0011).
    """
    # Checked before the pipeline is even resolved. Two reasons: a forged attestation
    # is not a request worth doing any work for, and answering 404-not-found ahead of
    # it would tell a caller attempting forgery which pipelines exist.
    if gold_metric:
        offered = [f for f in ATTESTATION_FIELDS if gold_metric.get(f)]
        if offered:
            raise ValueError(
                "a caller may not assert a metric is signed: remove "
                + ", ".join(offered)
                + ". The signature is produced server-side by a ledger append."
            )

    if yaml_text:
        pipe = dms_executor.load_pipeline_yaml(yaml_text)
    elif pipeline:
        pipe = dms_executor.load_pipeline_by_name(pipeline)
    else:
        raise ValueError("pipeline name or yaml_text required")

    metric = None
    if gold_metric:
        if cortex is None:
            raise ValueError(
                "Cortex client required to sign a gold metric onto the ledger; "
                "a gold promote cannot proceed unsigned"
            )
        unsigned = GoldMetricDef(
            metric_id=str(gold_metric["metric_id"]),
            name=str(gold_metric["name"]),
            sql=str(gold_metric["sql"]),
            steward_id=actor,
        )
        metric = dms_executor.sign_gold_metric(
            unsigned,
            cortex_append=_ledger_append(cortex),
            cortex_verify=_ledger_verify(cortex),
            actor=actor,
        )
        if not metric.is_signed:
            raise ValueError("gold metric is not signed after ledger append+verify")

    # Gold must verify at the promote GATE, not only inside sign_gold_metric.
    # Silver does not read the chain.
    receipt = dms_executor.run_promote(
        pipe,
        gold_metric=metric,
        cortex_verify=_ledger_verify(cortex) if pipe.is_gold else None,
    )
    return receipt.to_dict()


def pipeline_latest_receipt(*, target: str) -> dict[str, Any]:
    """Read the latest stored promote receipt. Maps a busy lake to 503, never 500."""
    try:
        return dms_executor.latest_promote_receipt(target)
    except dms_executor.LakeBusy as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "lake_busy", "message": str(exc)},
        ) from None


def pipeline_infer_contract(*, source: str) -> dict[str, Any]:
    return dms_executor.infer_contract(source).to_dict()


def gold_sign_metric(
    *,
    metric_id: str,
    name: str,
    sql: str,
    actor: str,
    cortex: CortexClient | None,
) -> dict[str, Any]:
    """Sign a gold metric onto the ledger as ``actor``, which the caller resolves server-side.

    There is deliberately no ``steward_id`` parameter. It used to arrive from the request
    body and become the ledger actor; the steward now *is* the resolved actor, so a caller
    cannot name a third party as the signer of a certified metric.
    """
    if cortex is None:
        raise ValueError("Cortex client required to sign gold metric onto the ledger")

    metric = GoldMetricDef(
        metric_id=metric_id,
        name=name,
        sql=sql,
        steward_id=actor,
    )
    signed = dms_executor.sign_gold_metric(
        metric,
        cortex_append=_ledger_append(cortex),
        cortex_verify=_ledger_verify(cortex),
        actor=actor,
    )
    if not signed.is_signed:
        raise ValueError("gold metric is not signed after ledger append+verify")
    return signed.to_dict()


def health_pack_fields() -> dict[str, str]:
    """Pack identity for /health.

    ``curated_ceo`` when both files load. ``absent`` when a file is not on disk.
    ``unreadable`` when a file is on disk but cannot be used, with ``pack_error``
    set to the exception class. The class only: a parser message quotes the file.
    """
    try:
        status = dms_executor.curated_pack_status()
    except Exception:  # noqa: BLE001 - health must stay up
        return {"pack": "absent"}
    if status.name == "unreadable" and status.error_class:
        return {"pack": "unreadable", "pack_error": status.error_class}
    return {"pack": status.name}


def health_pack_name() -> str:
    """``curated_ceo``, ``absent``, or ``unreadable``. See ``health_pack_fields``."""
    return health_pack_fields()["pack"]


def health_plain_prompts() -> dict[str, Any]:
    """Required plain-path prompt files. Missing or empty is not ok (#996)."""
    try:
        missing = dms_executor.missing_prompts()
    except Exception as exc:  # noqa: BLE001 - health must stay up
        return {"ok": False, "missing": [], "error": type(exc).__name__}
    return {"ok": not missing, "missing": missing}


#: DMS-OV-WAIT-01: the AO compile route always has a total deadline. Unset
#: or unreadable ``DMS_AO_COMPILE_DEADLINE_S`` is this many seconds, so a
#: busy OpenVault can never hold the route open past it.
DEFAULT_AO_COMPILE_DEADLINE_S = 300.0


def _compile_deadline() -> float:
    """Monotonic deadline from ``DMS_AO_COMPILE_DEADLINE_S``, else the default."""
    raw = os.environ.get("DMS_AO_COMPILE_DEADLINE_S", "").strip()
    seconds = DEFAULT_AO_COMPILE_DEADLINE_S
    if raw:
        try:
            seconds = float(raw)
        except ValueError:
            seconds = DEFAULT_AO_COMPILE_DEADLINE_S
    if seconds != seconds or seconds in (float("inf"), float("-inf")):
        seconds = DEFAULT_AO_COMPILE_DEADLINE_S
    if seconds <= 0:
        return time.monotonic()
    return time.monotonic() + seconds


def propose_ontology_ai(*, actor: str, tenant_id: str, space_id: str) -> dict[str, Any]:
    """ONTO-PROPOSE-02 (dms#282). The model drafts; DMS checks and stores ``proposed``.

    Context is the Space's granted tables only. The caller checks the flag,
    the steward grant and ``compliance_gate`` first. Never served.
    """
    path = dms_executor.warehouse_path()
    tables = dms_executor.Executor(cortex=None, warehouse_path=path).grantable_tables(
        space_id=space_id
    )
    return dms_executor.propose_space_ontology(
        path, tables, space_id=space_id, actor=actor, tenant_id=tenant_id
    )


# ---- ontology review and DMS's own objects (dms#284, dms#280). The routes hold the gate.
def onto_ask_enabled() -> bool:
    return dms_executor.onto_view.enabled()


def onto_space_id(space_id: str) -> str:
    return dms_executor.canonical_space_id(space_id.strip())


def onto_demo_space(space_id: str) -> bool:
    return dms_executor.is_demo_space(onto_space_id(space_id) or None)


def _onto_scope(space_id: str) -> tuple[Any, list[str], str]:
    path = dms_executor.warehouse_path()
    space = onto_space_id(space_id)
    tables = dms_executor.Executor(cortex=None, warehouse_path=path).grantable_tables(
        space_id=space
    )
    return path, tables, space


def onto_review_page(space_id: str) -> dict[str, Any]:
    return dms_executor.onto_review.review(*_onto_scope(space_id))


def onto_review_propose(space_id: str, *, actor: str, tenant_id: str) -> dict[str, Any]:
    path, tables, space = _onto_scope(space_id)
    return dms_executor.onto_review.propose(
        path, tables, space_id=space, actor=actor, tenant_id=tenant_id
    )


def onto_review_need(
    space_id: str, need: dict[str, Any], *, actor: str, tenant_id: str
) -> dict[str, Any]:
    path, tables, space = _onto_scope(space_id)
    return dms_executor.onto_review.propose_need(
        path, tables, need, space_id=space, actor=actor, tenant_id=tenant_id
    )


def onto_review_measure(
    space_id: str, body: dict[str, Any], *, actor: str, tenant_id: str
) -> dict[str, Any]:
    path, tables, space = _onto_scope(space_id)
    return dms_executor.onto_review.write_measure(
        path, tables, body, space_id=space, actor=actor, tenant_id=tenant_id
    )


def onto_review_decide(
    space_id: str, item_id: str, decision: str, changes: dict[str, str]
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    return dms_executor.onto_review.decide(*_onto_scope(space_id), item_id, decision, changes)


def onto_things(space_id: str, title: str, find: str) -> dict[str, Any]:
    path, tables, space = _onto_scope(space_id)
    catalog, rows = dms_executor.onto_objects.space_catalog(path, tables, space)
    return dms_executor.onto_objects.things(catalog, rows, space, title, find)


def onto_own_type(
    space_id: str, title: str, key: str, *, actor: str, tenant_id: str
) -> dict[str, Any]:
    item = ("object", dms_executor.onto_objects.own_type(title, key))
    got = dms_executor.onto_review._store([item], onto_space_id(space_id), actor, tenant_id)
    return {"status": "proposed", "item_ids": [i["id"] for i in got["items"]]}


def onto_declare(
    space_id: str, item_id: str, own_properties: list[dict[str, Any]], rules: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any]]:
    path, tables, space = _onto_scope(space_id)
    payload = dms_executor.onto_objects.changed_object(
        path, tables, space, item_id, own_properties, rules
    )
    items = dms_executor.onto_view.scoped_items(space, "approved")
    row = next(r for r in items if r["id"] == item_id)
    return row, payload


def onto_run_propose(space_id: str, request: dict[str, Any], *, actor: str) -> Any:
    from dms_core.control_plane import onto_actions

    path, tables, space = _onto_scope(space_id)
    catalog, rows = dms_executor.onto_objects.space_catalog(path, tables, space)
    return onto_actions.propose(
        request, catalog, onto_actions.things_store(), rows, space=space, actor=actor
    )


def onto_run_apply(
    space_id: str, run_id: str, *, actor: str, approval_ref: str, append: Any
) -> Any:
    from dms_core.control_plane import onto_actions

    path, tables, space = _onto_scope(space_id)
    catalog, rows = dms_executor.onto_objects.space_catalog(path, tables, space)
    return onto_actions.apply(
        run_id, catalog, onto_actions.things_store(), rows,
        space=space, actor=actor, approval_ref=approval_ref, append=append,
    )


def auto_onto_status(*, space_id: str | None, job_id: str | None) -> dict[str, Any] | None:
    """ONTO-AUTODRAFT-01 job status. A job id that belongs to another Space is None."""
    if job_id:
        found = dms_executor.auto_onto_job(job_id)
        if found is None or (space_id and found.get("space_id") != space_id):
            return None
        return found
    return dms_executor.auto_onto_latest_job(space_id) if space_id else None


def fde_advice(*, space_id: str, audit_store: Any) -> dict[str, Any]:
    """FDE-ADVISOR-01 (dms#651). Measured facts, then ranked next steps. No writes.

    The caller checks the flag and ``compliance_gate``. Ask history is read as
    reason codes and counts only; question text never reaches the prompt.
    """
    from dms_core.control_plane.onto_data import ontology_data_store

    path = dms_executor.warehouse_path()
    tables = dms_executor.Executor(cortex=None, warehouse_path=path).grantable_tables(
        space_id=space_id
    )
    store = ontology_data_store()
    approved = store.approved_items(space_id)
    pending = store.diff(None, space_id=space_id)
    proposed = len(pending.get("proposed_only") or []) + len(pending.get("changed") or [])
    from datetime import UTC, datetime, timedelta

    try:
        window = audit_store.list_between(
            since=datetime.now(UTC) - timedelta(days=30), until=None, limit=20000
        )
        recs = [r for r in window if str(r.space_id) == space_id][-500:]
    except Exception:
        recs = []
    facts = dms_executor.fde_measure_facts(
        tables=tables,
        approved=approved,
        proposed=proposed,
        abstain_reasons=[r.abstain_reason for r in recs if r.abstain_reason],
        asks=len(recs),
    )
    return dms_executor.fde_advise(facts)


def compile_ontology_proposal(
    *,
    actor: str,
    tenant_id: str,
    space_id: str | None = None,
    tenant_wide: bool = False,
) -> dict[str, Any]:
    """Run AO-VENDOR-01 ``compile_source`` and store the proposal as proposed.

    Flag off returns status ``off`` and writes nothing. A proposal is never
    stored with ``served`` true. ``DMS_AO_COMPILE_RESILIENT`` off keeps that
    call. On, only the Space's granted tables are compiled, a gap is stored
    with whatever succeeded, and a failure is 200 or a typed 4xx/503.
    """
    import duckdb
    from dms_core.control_plane.onto_data import store_proposal
    from dms_core.ov_chat import bind_deadline, reset_deadline

    resilient = dms_executor.ao_compile_resilient()
    path = dms_executor.warehouse_path()
    conn = dms_executor.connect_serving(path) if path.is_file() else duckdb.connect()
    deadline = _compile_deadline()
    # Every OpenVault call in this compile waits and retries inside it.
    deadline_token = bind_deadline(deadline)
    try:
        if not resilient:
            proposal = dms_executor.compile_source(conn)
        else:
            space = (space_id or "").strip()
            if not space:
                raise HTTPException(status_code=400, detail="space_id_required")
            proposal = dms_executor.compile_source(
                conn,
                tables=dms_executor.space_compile_tables(space),
                deadline=deadline,
            )
    except HTTPException:
        raise
    except Exception as exc:
        if not resilient:
            raise
        code = getattr(exc, "code", None)
        if type(exc).__name__ == "AoCompileRefused" and isinstance(code, str):
            raise HTTPException(status_code=503, detail=code) from None
        logger.error("ontology compile failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="ao_compile_failed") from None
    finally:
        reset_deadline(deadline_token)
        conn.close()
    if proposal.status == "refused":
        return {
            "status": "refused",
            "served": False,
            "version_id": None,
            "items": [],
            "gaps": [dict(row) for row in proposal.gaps],
        }
    return store_proposal(
        proposal.to_json(),
        created_by=actor,
        space_id=space_id,
        tenant_id=tenant_id,
        tenant_wide=tenant_wide,
    )


def engine_clock_fields() -> dict[str, str]:
    """Best-effort engine date for /health. Omitted when the warehouse is down."""
    try:
        return dms_executor.read_health_engine_clock()
    except Exception:  # noqa: BLE001 - health must stay up
        return {}


def resolve_action_key(action_type: str, key: dict[str, str]) -> dict[str, Any]:
    """ACT-02: does a governed action's object key exist in its source, as encoded?

    Hard rule 12. Delegates to ``dms_executor.action_keys``; identifiers come from
    the code registry only. See that module for the result shapes.
    """
    from dms_core.control_plane.action_types import ACTION_TYPES

    at = ACTION_TYPES[action_type]
    return dms_executor.action_keys.resolve_key(
        at.source_kind, at.source_table, at.key_fields, at.field, key
    )


def prove_insights(
    ask: Any,
    cortex: CortexClient,
    *,
    space_id: str | None,
    session_id: str,
    top: int,
    actor: str | None = None,
) -> Any:
    """INS-PROOF-02 - proven insights for a Space, one Cortex ledger pointer each.

    ``ask`` is the Executor; every statement goes through its Cortex submit, and
    the pointer is appended through ``_ledger_append`` (dms_ledger -> Cortex
    ``/v1/contract/ledger/append``). No local chain. ``actor`` is
    settings.dms_actor_user_id (DR-0004 Option A), the identity the gate names.
    """
    return dms_executor.prove_for_space(
        ask,
        space_id=space_id,
        session_id=session_id,
        top=top,
        ledger_append=_ledger_append(cortex),
        actor=actor,
    )


def demote_insight(insight: Any, code: str, *, orphan_ledger_entry: str | None = None) -> Any:
    """INS-PROOF-02 - a proven insight that may not be served, as an ABSTAIN refusal."""
    return dms_executor.demote_insight(insight, code, orphan_ledger_entry=orphan_ledger_entry)


# INS-PROOF-03 - steward pins. Pass-throughs: the route never imports the executor.
# ``actor`` is settings.dms_actor_user_id (DR-0004 Option A, the deployment actor).


def preview_pin(ask: Any, *, space_id: str | None, insight_id: str) -> dict[str, Any]:
    return dms_executor.preview_pin(ask, space_id=space_id, insight_id=insight_id)


def confirm_pin(ask: Any, cortex: CortexClient, *, token: str, actor: str) -> dict[str, Any]:
    return dms_executor.confirm_pin(
        ask, token=token, actor=actor, ledger_append=_ledger_append(cortex)
    )


def replay_pin(ask: Any, cortex: CortexClient, asset_id: str, *, actor: str) -> dict[str, Any]:
    return dms_executor.replay_pin(ask, asset_id, actor=actor, ledger_append=_ledger_append(cortex))


def demote_replay(
    res: dict[str, Any], code: str, *, orphan_ledger_entry: str | None = None
) -> dict[str, Any]:
    """A served replay whose audit row did not land, as an ABSTAIN (INS-PROOF-02 rule g)."""
    return dms_executor.demote_replay(res, code, orphan_ledger_entry=orphan_ledger_entry)


def revoke_pin(ask: Any, cortex: CortexClient, asset_id: str, *, actor: str) -> dict[str, Any]:
    return dms_executor.revoke_pin(ask, asset_id, actor=actor, ledger_append=_ledger_append(cortex))


def list_pinned(ask: Any, *, space_id: str | None) -> list[dict[str, Any]]:
    return dms_executor.list_pinned(ask, space_id=space_id)


def pin_owner_space(ask: Any, *, token: str | None = None, asset_id: str | None = None) -> Any:
    """The Space a token or pin belongs to, for the F5 call's metadata. A read only."""
    if token is not None:
        return dms_executor.token_space(token)
    return dms_executor.pin_space(ask, asset_id or "")


def _connect_v2():
    return dms_executor.connectors


def _note_probe(
    code: str,
    *,
    actor: str,
    token_id: str,
    database_url: str | None,
    tenant_id: str,
) -> None:
    from dms_core.control_plane.connect_store import ConnectStore, note_probe

    note_probe(code, actor=actor, token_id=token_id)
    if not database_url:
        return
    try:
        ConnectStore(database_url, tenant_id).note_durable(
            code, actor=actor, token_id=token_id, source_id=None
        )
    except Exception:
        return


def _group_tables(names: list[str], granted: set[str]) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for qualified in names:
        schema, dot, table = qualified.partition(".")
        if not dot:
            schema, table = "main", qualified
        buckets.setdefault(schema, []).append({"name": table, "granted": qualified in granted})
    return [{"name": schema, "tables": tables} for schema, tables in buckets.items()]


def _rehydrate(rows: list[dict[str, Any]], *, actor: str, token_id: str) -> None:
    from dms_core.control_plane.connect_grants import grant_tables as grant_book
    from dms_core.control_plane.connect_grants import register_source, source_for

    for row in rows:
        if source_for(row["source_id"]) is not None:
            continue
        try:
            register_source(
                source_id=row["source_id"],
                space_id=row["space_id"],
                connector_id=row["connector_id"],
                exposed=list(row["exposed_tables"]),
                actor=actor,
                token_id=token_id,
            )
            if row["granted_tables"]:
                grant_book(
                    source_id=row["source_id"],
                    tables=list(row["granted_tables"]),
                    actor=actor,
                    token_id=token_id,
                )
        except (KeyError, ValueError):
            continue


def connect_v2_probe(
    ask: Any,
    *,
    kind: str,
    host: str,
    port: int,
    database: str,
    cred_ref: str,
    tls: bool,
    actor: str,
    token_id: str,
    database_url: str | None,
    tenant_id: str,
) -> dict[str, Any]:
    """Probe a source. The returned dict has no credential and no row values."""
    secret = _resolve_connect_secret(ask, cred_ref)
    user = ""
    password = ""
    fields: dict[str, str] = {}
    code = "network"
    try:
        fields = _connect_v2().secret_fields(secret)
        user = fields["user"]
        password = fields["password"]
        probed = _connect_v2().probe_source(
            kind=kind,
            host=host,
            port=port,
            database=database,
            user=user,
            password=password,
            tls=tls,
            client_id=fields.get("client_id", ""),
            client_secret=fields.get("client_secret", ""),
            token=fields.get("token", ""),
        )
    except _connect_v2().ConnectProbeError as exc:
        code = exc.code
        _note_probe(
            code, actor=actor, token_id=token_id, database_url=database_url, tenant_id=tenant_id
        )
        body: dict[str, Any] = {"ok": False, "error": code, "latency_ms": 0}
        doc = getattr(exc, "doc", "")
        if doc:
            body["doc"] = doc
        return body
    except Exception:
        _note_probe(
            code, actor=actor, token_id=token_id, database_url=database_url, tenant_id=tenant_id
        )
        return {"ok": False, "error": code, "latency_ms": 0}
    finally:
        secret = ""
        user = ""
        password = ""
        fields.clear()
    _note_probe(
        "probe_ok", actor=actor, token_id=token_id, database_url=database_url, tenant_id=tenant_id
    )
    return {
        "ok": True,
        "latency_ms": int(probed.get("latency_ms") or 0),
        "server_version": str(probed.get("server_version") or ""),
        "tables_visible": int(probed.get("tables_visible") or 0),
        # Named, never dropped: a table this path cannot grant (a space in its name).
        **(
            {"tables_left_out": list(probed["tables_left_out"])}
            if probed.get("tables_left_out")
            else {}
        ),
    }


def connect_v2_register(
    *,
    store: Any,
    ask: Any,
    database_url: str | None,
    tenant_id: str,
    connector_id: str,
    space_name: str,
    credential_ref: str,
    kind: str,
    host: str,
    port: int,
    database: str,
    mode: str,
    grant_tables: list[str] | None,
    tls: bool,
    actor: str,
    token_id: str,
) -> dict[str, Any]:
    """Introspect, persist, grant every listed table (or the steward's subset)."""
    from uuid import uuid4

    from dms_core.control_plane.connect_grants import clean_tables, register_source
    from dms_core.control_plane.connect_grants import grant_tables as grant_book
    from dms_core.control_plane.connect_store import ConnectStore, ConnectStoreError

    if not database_url:
        raise ConnectStoreError("connect_store_unavailable")
    secret = _resolve_connect_secret(ask, credential_ref)
    user = ""
    password = ""
    fields: dict[str, str] = {}
    try:
        fields = _connect_v2().secret_fields(secret)
        user = fields["user"]
        password = fields["password"]
        probed = _connect_v2().probe_source(
            kind=kind,
            host=host,
            port=port,
            database=database,
            user=user,
            password=password,
            tls=tls,
            client_id=fields.get("client_id", ""),
            client_secret=fields.get("client_secret", ""),
            token=fields.get("token", ""),
        )
    except _connect_v2().ConnectProbeError as exc:
        raise ValueError(exc.code) from None
    finally:
        secret = ""
        user = ""
        password = ""
        fields.clear()
    listed = clean_tables(list(probed.get("tables") or []))
    if grant_tables is None:
        chosen = listed
    else:
        chosen = clean_tables(grant_tables)
        if any(table not in listed for table in chosen):
            raise ValueError("table_not_exposed")
    record = store.create(space_name.strip())
    source_id = str(uuid4())
    saved = ConnectStore(database_url, tenant_id).save_source(
        source_id=source_id,
        space_id=str(record.id),
        connector_id=connector_id,
        kind=kind,
        host=host,
        port=port,
        database=database,
        cred_ref=credential_ref,
        mode=mode,
        server_version=str(probed.get("server_version") or ""),
        exposed=list(listed),
        chosen=list(chosen),
        actor=actor,
        token_id=token_id,
        tls=tls,
    )
    register_source(
        source_id=source_id,
        space_id=str(record.id),
        connector_id=connector_id,
        exposed=list(listed),
        actor=actor,
        token_id=token_id,
    )
    granted: tuple[str, ...] = ()
    if chosen:
        granted = grant_book(
            source_id=source_id,
            tables=list(chosen),
            actor=actor,
            token_id=token_id,
        )
    try:
        _connect_v2().fire_auto_onto(source_id, tuple(listed))
    except Exception:
        pass
    return {
        "space": _space_payload(record),
        "source_id": source_id,
        "connector_id": connector_id,
        "exposed_tables": list(listed),
        "granted_tables": list(granted),
        "mode": mode,
        "read_only": True,
        "onto_job_id": saved["onto_job_id"],
        "server_version": str(probed.get("server_version") or ""),
    }


def connect_v2_list(
    *,
    database_url: str,
    tenant_id: str,
    actor: str,
    token_id: str,
) -> dict[str, Any]:
    from dms_core.control_plane.connect_store import ConnectStore

    rows = ConnectStore(database_url, tenant_id).list_sources()
    _rehydrate(rows, actor=actor, token_id=token_id)
    return {"sources": rows}


def connect_v2_schema(
    ask: Any,
    *,
    database_url: str,
    tenant_id: str,
    source_id: str,
) -> dict[str, Any]:
    from dms_core.control_plane.connect_secrets import ConnectCredentialError
    from dms_core.control_plane.connect_store import ConnectStore

    row = ConnectStore(database_url, tenant_id).get_source(source_id)
    if row is None:
        raise KeyError(source_id)
    live = False
    error: str | None = None
    probed: dict[str, Any] | None = None
    secret = ""
    user = ""
    password = ""
    fields: dict[str, str] = {}
    try:
        secret = _resolve_connect_secret(ask, row["cred_ref"])
        fields = _connect_v2().secret_fields(secret)
        user = fields["user"]
        password = fields["password"]
        probed = _connect_v2().probe_source(
            kind=row["kind"],
            host=row["host"],
            port=int(row["port"]),
            database=row["db"],
            user=user,
            password=password,
            tls=bool(row.get("tls")),
            client_id=fields.get("client_id", ""),
            client_secret=fields.get("client_secret", ""),
            token=fields.get("token", ""),
        )
        live = True
    except _connect_v2().ConnectProbeError as exc:
        error = exc.code
    except ConnectCredentialError:
        error = "connect_credential_unresolved"
    except Exception:
        error = "network"
    finally:
        secret = ""
        user = ""
        password = ""
        fields.clear()
    body: dict[str, Any] = {
        "source_id": source_id,
        "live": live,
        "error": error,
        "schemas": _group_tables(list(row["exposed_tables"]), set(row["granted_tables"])),
        "truncated": False,
        "bounded": False,
    }
    if live and row["kind"] in {"gauss", "oracle"} and isinstance(probed, dict):
        body["dialect"] = str(probed.get("dialect") or "")
        body["keys"] = probed.get("keys") or {"primary_keys": {}, "foreign_keys": []}
        body["prompt"] = str(probed.get("prompt") or "")
    if live and isinstance(probed, dict) and isinstance(probed.get("schema_map"), dict):
        body["schema_map"] = probed["schema_map"]
    return body


def _live_row(database_url: str, tenant_id: str, source_id: str) -> dict[str, Any]:
    from dms_core.control_plane.connect_store import ConnectStore, ConnectStoreError

    row = ConnectStore(database_url, tenant_id).get_source(source_id)
    if row is None:
        raise KeyError(source_id)
    if row["mode"] != "live":
        raise ConnectStoreError("source_mode_extract")
    return row


def connect_v2_query(
    ask: Any,
    *,
    database_url: str,
    tenant_id: str,
    source_id: str,
    sql: str,
    offset: int,
    page_size: int,
    confirm_runaway: bool,
) -> dict[str, Any]:
    row = _live_row(database_url, tenant_id, source_id)
    secret = _resolve_connect_secret(ask, row["cred_ref"])
    user = ""
    password = ""
    fields: dict[str, str] = {}
    try:
        fields = _connect_v2().secret_fields(secret)
        user = fields["user"]
        password = fields["password"]
        common = dict(
            kind=row["kind"],
            host=row["host"],
            port=int(row["port"]),
            database=row["db"],
            user=user,
            password=password,
            sql=sql,
            grantable=set(row["granted_tables"]),
            tls=bool(row.get("tls")),
            client_id=fields.get("client_id", ""),
            client_secret=fields.get("client_secret", ""),
            token=fields.get("token", ""),
        )
        if _connect_v2().http_governed(row["kind"]):
            return _connect_v2().governed_ask(**common, offset=offset, page_size=page_size)
        return _connect_v2().run_live_select(
            kind=common["kind"],
            host=common["host"],
            port=common["port"],
            database=common["database"],
            user=user,
            password=password,
            sql=sql,
            grantable=set(row["granted_tables"]),
            tls=bool(row.get("tls")),
            offset=offset,
            page_size=page_size,
            confirm_runaway=confirm_runaway,
        )
    except _connect_v2().ConnectProbeError as exc:
        raise ValueError(exc.code) from None
    except _connect_v2().ConnectQueryError as exc:
        raise ValueError(exc.code) from None
    finally:
        secret = ""
        user = ""
        password = ""
        fields.clear()


def connect_v2_export(
    ask: Any,
    *,
    database_url: str,
    tenant_id: str,
    source_id: str,
    sql: str,
    confirm_runaway: bool,
) -> tuple[str, Any]:
    row = _live_row(database_url, tenant_id, source_id)
    secret = _resolve_connect_secret(ask, row["cred_ref"])
    user = ""
    password = ""
    fields: dict[str, str] = {}
    try:
        fields = _connect_v2().secret_fields(secret)
        user = fields["user"]
        password = fields["password"]
        query_id, event = _connect_v2().open_cancel()
        common = dict(
            kind=row["kind"],
            host=row["host"],
            port=int(row["port"]),
            database=row["db"],
            user=user,
            password=password,
            sql=sql,
            grantable=set(row["granted_tables"]),
            tls=bool(row.get("tls")),
            client_id=fields.get("client_id", ""),
            client_secret=fields.get("client_secret", ""),
            token=fields.get("token", ""),
        )
        if _connect_v2().http_governed(row["kind"]):
            iterator = _connect_v2().iter_governed_export(**common, cancel=event)
        else:
            iterator = _connect_v2().iter_live_export(
                kind=row["kind"],
                host=row["host"],
                port=int(row["port"]),
                database=row["db"],
                user=user,
                password=password,
                sql=sql,
                grantable=set(row["granted_tables"]),
                tls=bool(row.get("tls")),
                confirm_runaway=confirm_runaway,
                cancel=event,
            )
        return query_id, iterator
    finally:
        secret = ""
        user = ""
        password = ""
        fields.clear()


def connect_v2_close(query_id: str) -> None:
    _connect_v2().close_cancel(query_id)


def connect_v2_cancel(query_id: str) -> dict[str, Any]:
    if not _connect_v2().cancel_live(query_id):
        raise ValueError("query_not_found")
    return {"ok": True, "cancelled": True}


def connect_v2_set_granted(
    *,
    database_url: str,
    tenant_id: str,
    source_id: str,
    tables: list[str],
    granted: bool,
    actor: str,
    token_id: str,
) -> dict[str, Any]:
    from dms_core.control_plane.connect_grants import grant_tables as grant_book
    from dms_core.control_plane.connect_grants import revoke_tables
    from dms_core.control_plane.connect_store import ConnectStore

    store = ConnectStore(database_url, tenant_id)
    row = store.get_source(source_id)
    if row is None:
        raise KeyError(source_id)
    _rehydrate([row], actor=actor, token_id=token_id)
    names = store.set_granted(source_id, tables, granted=granted, actor=actor, token_id=token_id)
    try:
        if granted:
            grant_book(source_id=source_id, tables=names, actor=actor, token_id=token_id)
        else:
            revoke_tables(source_id=source_id, tables=names, actor=actor, token_id=token_id)
    except (KeyError, ValueError):
        pass
    body: dict[str, Any] = {"source_id": source_id, "space_id": row["space_id"]}
    if granted:
        body["granted_tables"] = list(names)
    else:
        body["revoked_tables"] = list(names)
    return body


def bench_ask_failed() -> dict[str, Any]:
    """Non-envelope ask result. The builder abstains. The route does not."""
    import dms_executor

    return dms_executor.ask_failed_envelope()


def bench_grantable(space_id: str) -> set[str]:
    """Tables the Space may read. Tests replace this."""
    import dms_executor

    return set(dms_executor.Executor(cortex=None).grantable_tables(space_id=space_id))


def bench_warehouse() -> Any:
    from pathlib import Path

    import dms_executor

    path = dms_executor.warehouse_path()
    return path if isinstance(path, Path) else Path(path)


def bench_example_rows(space_id: str) -> list[dict[str, Any]]:
    """Verified examples only. Benchmarks are a different table.

    A feedback Yes or a steward-approved fix is a writer example, never gold
    (CONFIRM-YES-01, #645), so those rows are not offered to the bench.
    """
    import dms_executor

    return dms_executor.verified_queries.list_gold_candidates(
        space_id=space_id, path=bench_warehouse()
    )


def classify_benchmark_sql(space_id: str, gold_sql: str) -> tuple[str, str]:
    """``(status, reason)``. A write or a scored row raises ``BenchRefused``."""
    import dms_executor
    from dms_core.control_plane.bench_store import BenchRefused

    try:
        dms_executor.guard_benchmark_write(sql=gold_sql)
    except ValueError as exc:
        code = str(exc) or "scored_pack_write_blocked"
        raise BenchRefused(code) from None
    check = dms_executor.check_gold_sql(
        gold_sql,
        grantable=bench_grantable(space_id),
        warehouse=bench_warehouse(),
    )
    if check.refused:
        raise BenchRefused(check.reason or "statement_not_allowed")
    if check.ok:
        return "valid", ""
    return "invalid", check.reason


def save_space_benchmark(
    *,
    space_id: str,
    question: str,
    gold_sql: str,
    source: str = "steward",
) -> dict[str, Any]:
    """Gate the SQL, then store it. A write is refused. A grant miss is invalid."""
    from dms_core.control_plane.bench_store import get_bench_store

    status, reason = classify_benchmark_sql(space_id, gold_sql)
    return get_bench_store().add_item(
        space_id=space_id,
        question=question,
        gold_sql=gold_sql,
        status=status,
        invalid_reason=reason,
        source=source,
    )


def run_benchmark_job(store: Any, run_id: str, items: list[dict[str, Any]], ask_fn: Any) -> None:
    """Grade the snapshot. Progress is one item at a time. No extra deadline."""
    import dms_executor

    warehouse = bench_warehouse()

    def execute(sql: str) -> tuple[list[dict[str, Any]] | None, str | None]:
        return dms_executor.execute_gold(sql, warehouse)

    done = 0

    def on_result(row: dict[str, Any]) -> None:
        nonlocal done
        store.add_result(run_id, row)
        done += 1
        store.set_progress(run_id, done, len(items))

    store.set_status(run_id, "running")
    try:
        status, results = dms_executor.run_items(
            items,
            ask_fn,
            execute,
            cancelled=lambda: bool(store.cancel_requested(run_id)),
            on_result=on_result,
        )
        store.finish_run(run_id, status=status, tally=dms_executor.tally(results))
    except Exception:
        logger.warning("bench_run_failed")
        store.finish_run(run_id, status="failed", tally={})


def load_sign_pems(tenant_id: str) -> tuple[str, str]:
    """OpenVault PEM for one tenant. The error code never includes the secret.

    Refs are ``signkey/{tenant}`` and ``signcert/{tenant}`` on the existing
    ``GET /api/keys/{id}/secret`` path. Swap: another secrets port with the
    same two refs.
    """
    from dms_core.control_plane.connect_secrets import ConnectCredentialError
    from dms_core.signing.errors import SignError

    from dms_api.settings import get_settings

    settings = get_settings()
    mint = dms_executor.ManifestMinter(openvault_url=settings.openvault_url)
    try:
        try:
            key = mint.resolve_credential(f"signkey/{tenant_id}")
            cert = mint.resolve_credential(f"signcert/{tenant_id}")
        except ConnectCredentialError:
            raise SignError("signing_key_unavailable", 503) from None
    finally:
        mint.close()
    if not isinstance(key, str) or not isinstance(cert, str):
        raise SignError("signing_key_rejected", 503)
    return key, cert


def sign_ledger_callback(client: Any) -> Any:
    """Pointer into the Cortex ledger. Off unless DMS_SIGN_LEDGER is the digit 1.

    The payload is the audit hashes and the signer identity. It never carries
    a key, a one-time token, or a signature image.
    """
    if os.environ.get("DMS_SIGN_LEDGER", "").strip() != "1" or client is None:
        return None

    def record(event_type: str, payload: dict[str, Any], actor: str) -> str:
        response = append_event(client, event_type=event_type, payload=payload, actor=actor)
        return response.entry_id

    return record


def create_caller_key(header: str | None) -> str:
    """The customer OpenVault key from the request. No install-key fallback.

    Direct hops (``DMS_LLM_DIRECT=1`` on a demo tenant) accept a missing
    header because ``post_chat`` does not call OpenVault. A customer tenant
    still requires an ``ov_`` key at the route.
    """
    raw = (header or "").strip()
    if raw:
        return raw
    from dms_core.ov_chat import direct_enabled

    if direct_enabled():
        return ""
    return raw


def create_start(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_start_session(**kwargs)


def create_generate(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_generate_artifact(**kwargs)


def create_improve(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_improve_artifact(**kwargs)


def create_read(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_read_artifact(**kwargs)


def create_restore(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_restore_version(**kwargs)


def create_guide_read(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_read_guide(**kwargs)


def create_guide_save(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_save_guide(**kwargs)


def create_events(**kwargs: Any) -> Any:
    import dms_executor

    return dms_executor.create_draft_events(**kwargs)


def create_confirm_final(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_confirm_final(**kwargs)


def create_context_enabled() -> bool:
    import dms_executor

    return bool(dms_executor.create_context_enabled())


def create_context_list(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_context_list(**kwargs)


def create_context_save_chat(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_context_save_chat(**kwargs)


def create_context_save_project(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_context_save_project(**kwargs)


def create_context_share(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_context_share(**kwargs)


def create_app_contract() -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_app_contract_body()


def create_app_generate(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_app_generate_run(**kwargs)


def create_app_read(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_app_read_run(**kwargs)


def create_app_preview(**kwargs: Any) -> str:
    import dms_executor

    return dms_executor.create_app_preview_html(**kwargs)


def create_app_publish(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_app_publish_run(**kwargs)


def create_app_query(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_app_query_run(**kwargs)


def create_app_dry_run(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_app_dry_run_run(**kwargs)


def create_app_confirm(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_app_confirm_run(**kwargs)


def create_app_chain(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_app_chain_run(**kwargs)


def create_app_chain_answer(**kwargs: Any) -> dict[str, Any]:
    import dms_executor

    return dms_executor.create_app_chain_answer_run(**kwargs)


def skills_embedder(client: Any) -> Any:
    """OpenVault embed callable, or None. No model name and no provider key.

    Swap: another embedder with the same ``list[str] -> vectors`` shape.
    """
    import dms_executor

    return dms_executor.openvault_embedder(client)


class MlStudioBusy(RuntimeError):
    """Every modelling slot is working. The route answers 429."""


def ml_start(**kwargs: Any) -> dict[str, Any]:
    """Start a modelling run. The flag, the grant check, and the fit live in the executor."""
    import dms_executor

    try:
        return dms_executor.ml_start_run(**kwargs)
    except dms_executor.MlRunBusy:
        raise MlStudioBusy("ml_studio_busy") from None


def ml_read(run_id: str, *, actor: str | None, space_id: str) -> dict[str, Any] | None:
    """The run, only for the actor and Space that started it."""
    import dms_executor

    return dms_executor.ml_read_run(run_id, actor=actor, space_id=space_id)


def forecast_run(**kwargs: Any) -> dict[str, Any]:
    """DMS_FORECAST_PATH run. The flag, grants, SQL and fit live in the executor."""
    import dms_executor

    return dms_executor.forecast_run(**kwargs)


class QueryJobsBusy(RuntimeError):
    """The job queue is full. The route answers 429."""


class QueryJobRefused(ValueError):
    """The SQL did not pass the gate. ``str`` is the code. The route answers 400."""


def query_jobs_enabled() -> bool:
    """DMS-JOBS-01 flag, ``DMS_QUERY_JOBS`` digit 1 only."""
    return bool(dms_executor.query_jobs_enabled())


def query_job_submit(**kwargs: Any) -> dict[str, Any]:
    """Gate and queue one big read. The run, its child process and the gate live in the executor."""
    try:
        return dms_executor.query_job_submit(**kwargs)
    except dms_executor.QueryJobsBusyError:
        raise QueryJobsBusy("query_jobs_busy") from None
    except dms_executor.QueryJobRefusedError as exc:
        raise QueryJobRefused(str(exc)) from None


def query_job_read(job_id: str, *, actor: str | None, space_id: str) -> dict[str, Any] | None:
    return dms_executor.query_job_read(job_id, actor=actor, space_id=space_id)


def query_job_cancel(job_id: str, *, actor: str | None, space_id: str) -> dict[str, Any] | None:
    return dms_executor.query_job_cancel(job_id, actor=actor, space_id=space_id)


def query_job_wait_events(
    job_id: str, *, actor: str | None, space_id: str, index: int, timeout: float
) -> tuple[list[dict[str, Any]], bool] | None:
    return dms_executor.query_job_wait_events(
        job_id, actor=actor, space_id=space_id, index=index, timeout=timeout
    )


def query_job_rows(
    job_id: str, *, actor: str | None, space_id: str, offset: int, limit: int
) -> dict[str, Any] | None:
    return dms_executor.query_job_rows(
        job_id, actor=actor, space_id=space_id, offset=offset, limit=limit
    )


def confirm_learned(
    *,
    answer_id: str,
    question: str,
    intent: str,
    confirmer: str,
) -> dict[str, Any]:
    """Yes. The library refuses a generic reading and a foreign asker."""
    try:
        return dms_executor.learned_confirm(
            answer_id=answer_id,
            question=question,
            intent=intent,
            confirmer=confirmer,
        )
    except dms_executor.LearnedMemoryDisabled:
        raise HTTPException(status_code=404, detail="learned_memory_off") from None
    except dms_executor.LearnedMemoryRefused as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


def fix_learned(
    *,
    answer_id: str,
    question: str,
    intent: str,
    confirmer: str,
    sql: str,
    space_id: str | None,
    interpretation: str = "",
) -> dict[str, Any]:
    """Fix. Re-gates the edited SQL in the answer's Space and returns masked rows."""
    try:
        return dms_executor.learned_fix(
            answer_id=answer_id,
            question=question,
            intent=intent,
            confirmer=confirmer,
            sql=sql,
            space_id=space_id,
            interpretation=interpretation,
        )
    except dms_executor.LearnedMemoryDisabled:
        raise HTTPException(status_code=404, detail="learned_memory_off") from None
    except dms_executor.LearnedMemoryRefused as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


# --- ESTATE-CATALOG-01 (dms#632): one catalog, model-proposed clusters --------


def estate_catalog_enabled() -> bool:
    enabled = dms_executor.estate_catalog.enabled

    return enabled()


def _estate_store(database_url: str, tenant_id: str) -> Any:
    """The connect store the catalog reads. Tests swap this one function."""
    from dms_core.control_plane.connect_store import ConnectStore

    return ConnectStore(database_url, tenant_id)


def estate_catalog_page(
    *, database_url: str, tenant_id: str, offset: int, limit: int, q: str
) -> dict[str, Any]:
    catalog_page = dms_executor.estate_catalog.catalog_page

    rows = _estate_store(database_url, tenant_id).catalog_rows()
    return catalog_page(rows, offset=offset, limit=limit, q=q)


def estate_cluster_list() -> dict[str, Any]:
    list_proposals = dms_executor.estate_catalog.list_proposals

    return {"proposals": list_proposals()}


def estate_cluster_propose(
    *, database_url: str, tenant_id: str, actor: str, client: Any = None
) -> dict[str, Any]:
    propose = dms_executor.estate_catalog.propose

    rows = _estate_store(database_url, tenant_id).list_sources()
    return propose(rows, actor=actor, client=client)


def estate_cluster_reject(proposal_id: str, *, actor: str) -> dict[str, Any]:
    reject = dms_executor.estate_catalog.reject

    return reject(proposal_id, actor=actor)


def estate_cluster_confirm(
    *,
    store: Any,
    database_url: str,
    tenant_id: str,
    proposal_id: str,
    tables: list[dict[str, str]] | None,
    space_name: str | None,
    actor: str,
) -> dict[str, Any]:
    """Make the Space a steward confirmed. Its grants are exactly the confirmed tables.

    Each source in the cluster gets a new source row in the new Space, on the
    same connection and credential reference. That row exposes only the
    confirmed tables, so no later grant in this Space can reach a table the
    source did not grant.
    """
    from uuid import uuid4

    from dms_core.control_plane.connect_grants import grant_tables as grant_book
    from dms_core.control_plane.connect_grants import register_source
    confirm_plan = dms_executor.estate_catalog.confirm_plan
    mark_confirmed = dms_executor.estate_catalog.mark_confirmed
    release = dms_executor.estate_catalog.release

    connect = _estate_store(database_url, tenant_id)
    rows = connect.list_sources()
    proposal, by_source = confirm_plan(proposal_id, rows, tables=tables)
    try:
        by_id = {str(r["source_id"]): r for r in rows}
        name = (space_name or proposal.name).strip()
        record = store.create(name)
        token_id = "estate_catalog"
        granted: list[tuple[str, str]] = []
        made: list[dict[str, Any]] = []
        for parent_id, chosen in by_source.items():
            parent = by_id[parent_id]
            source_id = str(uuid4())
            connect.save_source(
                source_id=source_id,
                space_id=str(record.id),
                connector_id=str(parent["connector_id"]),
                kind=str(parent["kind"]),
                host=str(parent["host"]),
                port=int(parent["port"]),
                database=str(parent["db"]),
                cred_ref=str(parent["cred_ref"]),
                mode=str(parent["mode"]),
                server_version=str(parent.get("server_version") or ""),
                exposed=list(chosen),
                chosen=list(chosen),
                actor=actor,
                token_id=token_id,
            )
            register_source(
                source_id=source_id,
                space_id=str(record.id),
                connector_id=str(parent["connector_id"]),
                exposed=list(chosen),
                actor=actor,
                token_id=token_id,
            )
            grant_book(source_id=source_id, tables=list(chosen), actor=actor, token_id=token_id)
            try:
                _connect_v2().fire_auto_onto(source_id, tuple(chosen))
            except Exception:  # noqa: BLE001 - the ontology job is best effort, as on connect
                pass
            granted.extend((parent_id, t) for t in chosen)
            made.append({"source_id": source_id, "from_source_id": parent_id, "tables": chosen})
    except BaseException:
        release(proposal_id)
        raise
    done = mark_confirmed(proposal_id, actor=actor, space_id=str(record.id), granted=granted)
    return {"space": _space_payload(record), "sources": made, "proposal": done}


# --- PROFILE-CARD-01 (dms#647): the landed-lake profile card ----------------


def profile_card_enabled() -> bool:
    enabled = dms_executor.profile_card.enabled

    return enabled()


def space_profile_card(space_id: str, *, refresh: bool = False) -> dict[str, Any]:
    """One Space's card over its own grants. Read-only; never the ask context."""
    build_card = dms_executor.profile_card.build_card

    return build_card(
        bench_warehouse(), space_id, bench_grantable(space_id), refresh=refresh
    )


# --- QUERY-IN-PLACE + SPACE PEOPLE MAP --------------------------------------


def inplace_introspect_source(ask: Any, cfg: Any) -> dict[str, Any]:
    iq = dms_executor.inplace_query

    def _resolve_secret(cred_ref: str) -> tuple[str, str]:
        secret = _resolve_connect_secret(ask, cred_ref)
        try:
            fields = _connect_v2().secret_fields(secret)
            return fields["user"], fields["password"]
        finally:
            secret = ""

    resolver = _resolve_secret if ask is not None else None
    return iq.introspect_inplace_source(cfg, secret_resolver=resolver)


def source_book() -> Any:
    return dms_executor.source_book


def source_login(ask: Any) -> Any:
    """How a kept login is fetched from OpenVault, for one connection."""
    return ask.source_login


def lake_path(ask: Any) -> Path | None:
    """The lake a copy goes to: the one asks are answered from."""
    path: Path | None = ask.lake_path()
    return path


def store_source_login(ask: Any, user: str, password: str) -> str:
    """Keep a source login in OpenVault. Returns the reference. No logging."""
    import json as _json
    from uuid import uuid4

    book = source_book()
    keep = getattr(getattr(ask, "_minter", None), "store_credential", None)
    if not callable(keep):
        raise book.SourceProblem("vault")
    try:
        return str(
            keep(
                f"dms-source-{uuid4().hex[:8]}",
                _json.dumps({"user": user, "password": password}),
            )
        )
    except Exception:
        raise book.SourceProblem("vault") from None


def inplace_drillthrough(token: str) -> dict[str, Any] | None:
    return dms_executor.inplace_query.resolve_inplace_drillthrough(token)


def context_lens_enabled() -> bool:
    return bool(dms_executor.context_lens.enabled())


def _lens_scope(ask: Any, space_id: str) -> dict[str, Any]:
    """The file and grants the ask path itself would use for this Space."""
    return {
        "warehouse": dms_executor.ask_lake(getattr(ask, "_warehouse", None)),
        "granted": set(ask.grantable_tables(space_id=space_id)),
        "dialect": getattr(ask, "dialect", None) or dms_executor.SERVING_DIALECT,
    }


def context_map(ask: Any, *, space_id: str) -> dict[str, Any]:
    scope = _lens_scope(ask, space_id)
    return dms_executor.context_lens.context_map(
        scope["warehouse"], scope["granted"], dialect=scope["dialect"], space_id=space_id
    )


def context_bare_ask(ask: Any, *, space_id: str, question: str) -> dict[str, Any]:
    scope = _lens_scope(ask, space_id)
    return dms_executor.context_lens.bare_ask(
        question,
        warehouse=scope["warehouse"],
        grantable=scope["granted"],
        dialect=scope["dialect"],
    )


def business_view_enabled() -> bool:
    return bool(dms_executor.business_view.enabled())


#: Every point the page shows fits the route that takes it up.
BUSINESS_HEADLINE_MAX: int = dms_executor.business_view.MAX_HEADLINE


def business_tile_question(tile_id: str) -> str | None:
    tile = dms_executor.business_view.BY_ID.get(tile_id)
    return tile.question if tile is not None else None


def business_view(ask: Any, *, space_id: str) -> dict[str, Any]:
    return dms_executor.business_view.view(space_id=space_id, **_view_scope(ask, space_id))


def business_template(ask: Any, *, space_id: str, template: str) -> dict[str, Any] | None:
    return dms_executor.business_view.choose_template(
        template, space_id=space_id, warehouse=_view_scope(ask, space_id)["warehouse"]
    )


def business_fit(ask: Any, *, space_id: str, tile_id: str) -> dict[str, Any]:
    return dms_executor.business_view.fit_tile(
        tile_id, space_id=space_id, **_view_scope(ask, space_id)
    )


def business_insights(ask: Any, *, space_id: str) -> dict[str, Any]:
    return dms_executor.business_view.insights(space_id=space_id, **_view_scope(ask, space_id))


def business_follow(ask: Any, *, space_id: str, headline: str) -> dict[str, Any] | None:
    return dms_executor.business_view.follow(
        headline, space_id=space_id, **_view_scope(ask, space_id)
    )


def business_unfollow(ask: Any, *, space_id: str, action_id: str) -> bool:
    return bool(
        dms_executor.business_view.unfollow(
            action_id, space_id=space_id, warehouse=_view_scope(ask, space_id)["warehouse"]
        )
    )


def _view_scope(ask: Any, space_id: str) -> dict[str, Any]:
    scope = _lens_scope(ask, space_id)
    return {
        "warehouse": scope["warehouse"],
        "grantable": scope["granted"],
        "dialect": scope["dialect"],
    }


def source_file_allowed(ask: Any, database: str) -> bool:
    """A file inside ``DMS_SQLITE_SOURCE_ROOT`` that is not DMS's own data file."""
    import os
    from pathlib import Path

    root = os.environ.get("DMS_SQLITE_SOURCE_ROOT", "").strip()
    if not root or not os.path.isabs(database):
        return False
    path, folder = Path(database).resolve(), Path(root).resolve()
    if folder not in path.parents:
        return False
    named = [getattr(ask, "_warehouse", None), dms_executor.ask_lake(None)]
    named += [os.environ.get(k) for k in ("DMS_WAREHOUSE_DB", "CORTEX_WAREHOUSE_DB")]
    own = [Path(p).resolve() for p in named if p]
    # Its people map and other companions sit beside it, under its name.
    return not any(path.parent == p.parent and path.name.startswith(p.name) for p in own)


def inplace_direct_query(
    ask: Any,
    *,
    space_id: str,
    sql: str,
    caller_person_id: str | None,
    served: bool = False,
) -> dict[str, Any]:
    """Execute one read-only pushed-down SQL query in ``space_id`` enforcing caller permissions.

    ``served`` is for the SQL an answer showed (``execute_served_sql``).
    """
    from dms_core.people_map import bind_caller, reset_caller

    iq = dms_executor.inplace_query
    wh = dms_executor.ask_lake(getattr(ask, "_warehouse", None))
    tok = bind_caller(caller_person_id)
    try:
        granted = (
            set(ask.grantable_tables(space_id=space_id))
            if hasattr(ask, "grantable_tables")
            else set()
        )
    finally:
        reset_caller(tok)

    def _resolve_secret(cred_ref: str) -> tuple[str, str]:
        secret = _resolve_connect_secret(ask, cred_ref)
        try:
            fields = _connect_v2().secret_fields(secret)
            return fields["user"], fields["password"]
        finally:
            secret = ""

    catalog = iq.build_space_catalog(
        space_id=space_id,
        warehouse=wh,
        lake_grantable={g.casefold() for g in granted},
        caller_person_id=caller_person_id,
        secret_resolver=_resolve_secret if ask is not None else None,
    )
    run = iq.execute_served_sql if served else iq.execute_space_sql
    try:
        res = run(sql, catalog)
    except iq.InplaceQueryError as exc:
        if exc.code == "source_permission_denied":
            raise PermissionError(exc.detail) from exc
        raise ValueError(f"{exc.code}: {exc.detail}") from exc
    return {
        "space_id": space_id,
        "columns": res.columns,
        "rows": res.rows,
        "row_count": len(res.rows),
        "truncated": False,
        "sql_used": res.sql_used,
        "pushed_queries": [pq.as_dict() for pq in res.pushed_queries],
        "sources": res.sources_touched,
        "drillthrough_token": res.drillthrough_token,
    }


def rows_again(ask: Any, *, space_id: str, sql: str, caller: str | None) -> dict[str, Any]:
    """The rows of an answer, read again where that answer read them.

    A Space with a connected database is asked there, with the caller's rights at the
    source. Any other Space goes through ``run_gated_sql``. Masked either way.
    """
    from dms_core.people_map import space_map_store

    if not space_map_store().has_space_ops(space_id):
        return run_gated_sql(space_id=space_id, sql=sql)
    found = inplace_direct_query(
        ask, space_id=space_id, sql=sql, caller_person_id=caller, served=True
    )
    masked = dms_executor.verified_queries.mask_served_rows(found["sql_used"], found["rows"])
    return {"ok": True, "rows": masked, "row_count": len(masked)}


# --- SPACE-CLEAN-01 (PRD 1b): see, apply and undo fixes on a Space's tables -------


class SpaceCleanRefused(Exception):
    """A clean step that did nothing: ``problem`` is the sentence to show."""

    def __init__(self, problem: dict[str, Any], status: int = 409) -> None:
        super().__init__(str(problem.get("code") or "failed"))
        self.problem = problem
        self.status = status


def space_clean_enabled() -> bool:
    enabled: bool = dms_executor.space_clean.enabled()
    return enabled


def _clean_refused(code: str, status: int) -> SpaceCleanRefused:
    return SpaceCleanRefused(dms_executor.space_clean.CleanProblem(code).to_dict(), status)


def _clean_call(run: Callable[[Any], Any]) -> Any:
    sc = dms_executor.space_clean
    try:
        return run(sc)
    except sc.CleanProblem as exc:
        status = 404 if exc.code in {"table_missing", "scan_unknown"} else 409
        raise SpaceCleanRefused(exc.to_dict(), status) from None
    except dms_executor.promote.LakeBusy:
        raise _clean_refused("lake_busy", 409) from None


def space_clean_tables(space_id: str) -> list[str]:
    """The tables this Space may read: the only ones it may clean."""
    return sorted(bench_grantable(space_id))


def _clean_granted(space_id: str, table: str) -> None:
    if table not in set(bench_grantable(space_id)):
        raise _clean_refused("not_granted", 404)


def _clean_lake() -> Path:
    path: Path = bench_warehouse()
    if not path.is_file():
        raise _clean_refused("no_lake", 404)
    return path


def space_clean_start(space_id: str, tables: list[str]) -> dict[str, Any]:
    chosen = list(dict.fromkeys(tables)) if tables else space_clean_tables(space_id)
    for table in chosen:
        _clean_granted(space_id, table)
    lake = _clean_lake()
    started: dict[str, Any] = _clean_call(
        lambda sc: sc.start_scan(lake, space_id=space_id, tables=chosen)
    )
    return started


def space_clean_status(space_id: str, job_id: str) -> dict[str, Any]:
    got: dict[str, Any] = _clean_call(lambda sc: sc.scan_status(job_id, space_id=space_id))
    return got


def space_clean_view(space_id: str, table: str) -> dict[str, Any]:
    """One table on the page: the latest look, what is applied, the figure, the receipt."""
    _clean_granted(space_id, table)
    lake = _clean_lake()

    def run(sc: Any) -> dict[str, Any]:
        held = sc.read_state(lake, space_id, table)
        applied = None
        if held is not None:
            applied = {
                "state": held.get("state"),
                "run_id": held.get("run_id"),
                "fixes": held.get("fixes") or [],
                "new_findings": held.get("pending") or [],
                "applied_at": held.get("applied_at"),
                "undone_at": held.get("undone_at"),
                "actor": held.get("actor"),
            }
        return {
            "table": table,
            "scan": sc.last_scan(space_id, table),
            "applied": applied,
            "figure": sc.figure(lake, space_id=space_id, grant=table),
            "receipt": sc.receipt(lake, space_id=space_id, grant=table),
        }

    out: dict[str, Any] = _clean_call(run)
    return out


def space_clean_apply(
    space_id: str, table: str, *, chosen: list[str], choices: dict[str, str], actor: str
) -> dict[str, Any]:
    _clean_granted(space_id, table)
    lake = _clean_lake()

    def run(sc: Any) -> dict[str, Any]:
        scan = sc.last_scan(space_id, table)
        if scan is None:
            raise sc.CleanProblem("scan_first")
        before = sc.figure(lake, space_id=space_id, grant=table)
        out: dict[str, Any] = sc.apply_fixes(
            lake,
            space_id=space_id,
            grant=table,
            scan=scan,
            chosen=chosen,
            choices=choices,
            actor=actor,
        )
        out["figure_before"] = before
        out["figure_after"] = sc.figure(lake, space_id=space_id, grant=table)
        out["receipt"] = sc.receipt(lake, space_id=space_id, grant=table)
        return out

    applied: dict[str, Any] = _clean_call(run)
    return applied


def space_clean_undo(space_id: str, table: str, *, actor: str) -> dict[str, Any]:
    _clean_granted(space_id, table)
    lake = _clean_lake()

    def run(sc: Any) -> dict[str, Any]:
        before = sc.figure(lake, space_id=space_id, grant=table)
        out: dict[str, Any] = sc.undo(lake, space_id=space_id, grant=table, actor=actor)
        out["figure_before"] = before
        out["figure_after"] = sc.figure(lake, space_id=space_id, grant=table)
        return out

    undone: dict[str, Any] = _clean_call(run)
    return undone
