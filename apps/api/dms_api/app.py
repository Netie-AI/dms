from __future__ import annotations

import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg
from cortex_client import CortexClient
from cortex_client.compute import log_effective_insights_timeout
from cortex_client.runtime_check import log_runtime_selfcheck
from dms_core.control_plane.ask_audit import (
    AskAuditStorePort,
    InMemoryAskAuditStore,
    PostgresAskAuditStore,
)
from dms_core.governance import enabled as gov_enabled
from dms_core.signing.flag import enabled as sign_enabled
from dms_core.skills.flag import enabled as skills_enabled
from dms_core.skills.runner import enabled as skill_runner_enabled
from dms_core.skills.web_insight import enabled as web_insight_enabled
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from dms_api.ask_gate import AskGate, make_room
from dms_api.auth_sso import (
    NO_LOGIN_WARNING,
    AuthRequiredMiddleware,
    load_bootstrap,
    open_to_the_network,
    set_secret_loader,
    set_session_store,
)
from dms_api.auth_sso import enabled as sso_enabled
from dms_api.build_info import build_info
from dms_api.middleware_actor import RejectIdentityHeadersMiddleware
from dms_api.migrate import run_migrations
from dms_api.routes import (
    admin,
    amend,
    audit,
    auth_sso,
    business_view,
    catalog,
    chat,
    connect,
    context_lens,
    features,
    feedback,
    forecast,
    freeroute,
    health,
    insight_proof,
    insights,
    learned_memory,
    library,
    mcp,
    ml_studio,
    onto_review,
    ontology,
    ping,
    pipelines,
    profile,
    query_jobs,
    ready,
    results,
    runs,
    semantic_import,
    skill_runner,
    skills,
    slides,
    sources,
    space_bench,
    space_members,
    space_ops,
    space_period,
    spaces,
    studio,
    studio_adjust,
    studio_apps,
    studio_chat,
    studio_create,
    studio_knowledge,
    studio_sql_bind,
    studio_workflows,
    trust,
    web_insight,
    webhooks,
)
from dms_api.session_store import PgSessionStore
from dms_api.settings import get_settings
from dms_api.space_access import require_space_access
from dms_api.store.binding import StoreBinding
from dms_api.store.memory import DemoSpaceStore
from dms_api.tenant_http import install as install_tenant_errors
from dms_api.wiring import (
    INGEST_BUSY_RETRY_AFTER_S,
    IngestWaitTimeout,
    build_ask_service,
    business_view_enabled,
    context_lens_enabled,
    health_plain_prompts,
    ingest_busy_detail,
)

logger = logging.getLogger(__name__)


def _validation_detail_without_input(exc: RequestValidationError) -> list[dict]:
    """Drop request `input` and `ctx` so a 422 cannot echo a password (R-0004)."""
    return [{k: v for k, v in err.items() if k not in ("input", "ctx")} for err in exc.errors()]


def _rehydrate_saved_demo_spaces(store: object) -> None:
    if not isinstance(store, DemoSpaceStore):
        return
    from dms_core.control_plane.spaces import SpaceRecord
    from dms_core.people_map import space_map_store

    for space_id, space_name in space_map_store().saved_spaces():
        if store.get(space_id) is None:
            store._spaces.append(
                SpaceRecord(id=space_id, name=space_name, source_count=0, member_count=1)
            )


def _build_space_store(settings) -> tuple[object, StoreBinding]:
    """Bind the Spaces catalog and report which backend actually answered.

    The fallback stays — an unreachable Postgres should not stop the API from
    serving reads — but it stops being invisible. The returned binding is what
    ``/health`` and every ``persisted`` field read, so a degraded store can no
    longer present itself as a durable one.
    """
    if settings.database_url:
        try:
            from dms_core.control_plane.pg_spaces import PostgresSpaceStore

            store = PostgresSpaceStore(
                settings.database_url,
                tenant_id=settings.dms_tenant_id,
                role="steward",  # type: ignore[arg-type]
            )
            # Probe
            store.list_spaces()
            return store, StoreBinding.postgres()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Postgres spaces unavailable (%s); memory fallback", exc)
            mem_store = DemoSpaceStore.seeded()
            _rehydrate_saved_demo_spaces(mem_store)
            return mem_store, StoreBinding.memory(
                configured=True, reason=str(exc)[:200]
            )
    mem_store = DemoSpaceStore.seeded()
    _rehydrate_saved_demo_spaces(mem_store)
    return mem_store, StoreBinding.memory(configured=False)


def _build_ask_audit_store(settings, binding: StoreBinding) -> AskAuditStorePort:
    """Bind the ask-audit store to the same backend the Spaces catalog bound to.

    Same swap as the catalog: Postgres when it answered at startup, in-process
    memory when it did not. The export reports which one served it, so a
    memory-backed record cannot pass for a durable one.
    """
    if binding.persistent and settings.database_url:
        return PostgresAskAuditStore(settings.database_url, tenant_id=settings.dms_tenant_id)
    return InMemoryAskAuditStore()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    from cortex_client.harness_budget import install_ov_budget

    install_ov_budget()
    # HEALTH-SHA-01: resolve the running commit once, here, not on a request.
    build_info()
    settings = get_settings()
    if open_to_the_network(sys.argv):
        # dms#268: a local run without login stays as it was; this one is not local.
        logger.warning(NO_LOGIN_WARNING)
    # R1-RUNTIME-01. Always log the effective insights timeout. The self-check
    # warning runs only when DMS_RUNTIME_SELFCHECK is on. Neither prints a key.
    log_effective_insights_timeout()
    log_runtime_selfcheck(settings.cortex_api_key)
    from dms_core.ov_chat import warn_direct_startup

    warn_direct_startup(logger)
    # PLAIN-CHECK-SILENT-01 (#996): a missing plain-path prompt file is named
    # at startup, not first found by a refused answer. /health reads the same
    # check and reports status "degraded" while it fails.
    prompts = health_plain_prompts()
    if not prompts.get("ok"):
        logger.error(
            "plain-path prompt files missing or empty: %s (error=%s); "
            "/health reports degraded and the figure check cannot run",
            ",".join(prompts.get("missing") or []) or "-",
            prompts.get("error") or "-",
        )
    migrate_error: str | None = None
    make_room()
    if os.environ.get("DMS_ML_STUDIO") == "1":
        # A modelling run still open from the last process never finishes: say so now.
        from dms_api.wiring import ml_close_open_runs

        try:
            closed = ml_close_open_runs()
        except OSError as exc:
            logger.warning("ml studio: open runs not closed at start-up: %s", type(exc).__name__)
        else:
            if closed:
                logger.info("ml studio: closed %d run(s) left open by the last process", closed)
    # Before the migration, so an API that starts while the database is down still
    # finds the kept sessions once it is back.
    if settings.database_url and sso_enabled():
        set_session_store(PgSessionStore(settings.database_url))
    if settings.database_url:
        try:
            run_migrations(settings.database_url)
            from dms_core.control_plane.seed import seed_demo_tenant

            seed_demo_tenant(settings.database_url)
        except Exception as exc:  # noqa: BLE001
            # Still non-fatal — a bad DATABASE_URL should not make the product
            # unstartable — but the reason now reaches the binding, so /health
            # reports "Postgres asked for, not in use, here is why" instead of a
            # warning line and a boolean that says everything is fine.
            migrate_error = str(exc)[:200]
            logger.warning("migrate/seed skipped: %s", exc)

    store, binding = _build_space_store(settings)
    if migrate_error and not binding.persistent:
        binding = StoreBinding.memory(
            configured=True, reason=binding.reason or f"migrate/seed failed: {migrate_error}"
        )
    app.state.space_store = store
    app.state.space_store_binding = binding
    if settings.dms_ask_mode == "live" and not settings.cortex_api_key:
        # KEY-01 (dms#273): there is no default key. Say so once at start, by name,
        # and never print a key. Calls refuse individually; startup is not blocked
        # because offline demo mode and the unkeyed routes still work.
        logger.warning(
            "DMS_ASK_MODE=live and CORTEX_API_KEY is not set: keyed Cortex calls refuse "
            "(cortex_key_missing on reads and /v1/insights, insights_bearer_missing on ask)"
        )
    if binding.persistent and settings.database_url:
        # ONTO-DERIVE-01: a Space that survives a restart keeps its ontology.
        from dms_core.people_map import bind_people_map_postgres

        from dms_api.wiring import bind_ontology_store

        bind_ontology_store(settings.database_url, str(settings.dms_tenant_id))
        bind_people_map_postgres(settings.database_url, str(settings.dms_tenant_id))
        from dms_core.control_plane.connect_grants import sql_source_bind_enabled

        if sql_source_bind_enabled():
            from dms_api.wiring import restore_landed_sql_sources

            restore_landed_sql_sources(settings.database_url, str(settings.dms_tenant_id))
    app.state.ask_audit_store = _build_ask_audit_store(settings, binding)
    if sso_enabled():
        from dms_api.tenant_scope import scope_stores

        scope_stores(app, settings.dms_tenant_id)
    if webhooks.enabled():
        # Flag on only. Flag off does not open the webhook tables.
        if binding.persistent and settings.database_url:
            from dms_core.control_plane.webhook_store import PostgresWebhookStore

            app.state.webhook_store = PostgresWebhookStore(
                settings.database_url, tenant_id=settings.dms_tenant_id
            )
        else:
            from dms_core.control_plane.webhook_store import InMemoryWebhookStore

            app.state.webhook_store = InMemoryWebhookStore()
    cortex = CortexClient(
        settings.cortex_url,
        timeout=settings.cortex_timeout_seconds,
        api_key=settings.cortex_api_key,
    )
    app.state.cortex = cortex
    ask = build_ask_service(cortex)
    app.state.ask_service = ask
    mcp_life = getattr(app.state, "mcp_v2_lifespan", None)
    daily = sources.start_daily(app, settings) if sources.enabled() else None
    try:
        if mcp_life is not None:
            async with mcp_life:
                yield
        else:
            yield
    finally:
        if daily is not None:
            daily.set()
        ask.close()
        cortex.close()


def create_app() -> FastAPI:
    from dms_core.harness_sec import install_redaction

    install_redaction()
    settings = get_settings()
    app = FastAPI(
        title="DMS API",
        version="0.1.0",
        description="DMS consumer app — Cortex via HTTP only (cortex-contract major 1)",
        lifespan=lifespan,
        # SPACE-ACCESS-01: one check in front of every route, those mounted by a
        # flag included. Login off adds nothing.
        dependencies=[Depends(require_space_access)] if sso_enabled() else [],
    )
    app.state.space_store = DemoSpaceStore.seeded()
    _rehydrate_saved_demo_spaces(app.state.space_store)
    app.state.ask_audit_store = InMemoryAskAuditStore()
    app.state.cortex = None
    app.state.ask_service = build_ask_service(None)
    # BUSY-LINE-02. Added first, so it is inside sign-in: only real asks count.
    app.add_middleware(AskGate)
    if sso_enabled():
        from dms_api.tenant_scope import scope_stores
        from dms_api.wiring import load_vault_secret

        scope_stores(app, settings.dms_tenant_id)
        set_secret_loader(load_vault_secret)
        load_bootstrap()
        # Added before the identity-header middleware so that middleware stays
        # outermost: a client header is still a 400, not a 401.
        app.add_middleware(AuthRequiredMiddleware)
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RejectIdentityHeadersMiddleware)

    @app.exception_handler(psycopg.OperationalError)
    async def database_down(_request: Request, exc: psycopg.OperationalError) -> JSONResponse:
        logger.error("database_unavailable %s", type(exc).__name__)
        return JSONResponse(status_code=503, content={"detail": "database_unavailable"})

    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422, content={"detail": _validation_detail_without_input(exc)}
        )

    # A route that writes the lake outside Studio's batch wrapper and still meets
    # a held file (another process past the bounded wait, or a reader lease)
    # answers the same named 409 as Studio, never a 500.
    @app.exception_handler(IngestWaitTimeout)
    async def warehouse_busy_handler(_request: Request, exc: IngestWaitTimeout) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            headers={"Retry-After": str(INGEST_BUSY_RETRY_AFTER_S)},
            content={"detail": ingest_busy_detail(exc.code)},
        )

    # A missing dms.tenants row is a 409 on every write route. The body is the
    # code only: the driver error can quote the statement.
    install_tenant_errors(app)

    app.include_router(health.router, tags=["health"])
    app.include_router(features.router)
    if sso_enabled():
        app.include_router(auth_sso.router)
        app.include_router(space_members.router)
    app.include_router(ping.router, tags=["skeleton"])
    app.include_router(spaces.router)
    app.include_router(space_ops.router)
    app.include_router(chat.router)
    app.include_router(results.router)
    app.include_router(connect.router)
    app.include_router(studio.router)
    app.include_router(studio_chat.router)
    app.include_router(studio_chat.events_router())
    app.include_router(pipelines.router)
    app.include_router(amend.router)
    app.include_router(audit.router)
    app.include_router(library.router)
    # Before the ontology router, whose /{section} would take these paths. Off, they do
    # not match, and that router answers as it does today.
    app.include_router(onto_review.review_router)
    app.include_router(onto_review.things_router)
    app.include_router(ontology.router)
    app.include_router(insights.router)
    if context_lens_enabled():
        app.include_router(context_lens.router)
    if business_view_enabled():
        app.include_router(business_view.router)
    app.include_router(freeroute.router)
    app.include_router(trust.router)
    app.include_router(runs.router)
    app.include_router(admin.router)
    if settings.dms_mcp:
        app.include_router(mcp.router)
    app.state.mcp_v2_lifespan = None
    if settings.dms_mcp_v2:
        from dms_api.mcp_server.transport import mount_mcp

        app.state.mcp_v2_lifespan = mount_mcp(app)
    if insight_proof.enabled():
        app.include_router(insight_proof.router)
    app.include_router(studio_adjust.status_router)
    if studio_adjust.enabled():
        app.include_router(studio_adjust.router)
    app.include_router(studio_create.status_router)
    if studio_create.enabled():
        app.include_router(studio_create.router)
    app.include_router(studio_apps.status_router)
    if studio_apps.enabled():
        app.include_router(studio_apps.router)
    if sources.enabled():
        app.include_router(sources.router)
    if studio_sql_bind.enabled():
        app.include_router(studio_sql_bind.router)
    if ready.mount_enabled():
        app.include_router(ready.router)
    if semantic_import.enabled():
        app.include_router(semantic_import.router)
    app.include_router(space_period.router)
    if studio_knowledge.enabled():
        app.include_router(studio_knowledge.router)
    if space_bench.enabled():
        app.include_router(space_bench.router)
    if catalog.enabled():
        app.include_router(catalog.router)
    if profile.enabled():
        app.include_router(profile.router)
    if sign_enabled():
        from dms_api.routes import sign as sign_routes

        app.include_router(sign_routes.router)
    if skills_enabled():
        app.include_router(skills.router)
    if skill_runner_enabled():
        app.include_router(skill_runner.router)
    if web_insight_enabled():
        app.include_router(web_insight.router)
    if ml_studio.enabled():
        app.include_router(ml_studio.router)
    if forecast.enabled():
        app.include_router(forecast.router)
    app.include_router(studio_workflows.status_router)
    if studio_workflows.enabled():
        app.include_router(studio_workflows.router)
        app.include_router(studio_workflows.deck_router)
    if slides.enabled():
        app.include_router(slides.router)
    if query_jobs.enabled():
        app.include_router(query_jobs.router)
    # Doc and slides stay unmounted until the digit 1. Status is mounted when
    # the package imports, so the UI can see enabled:false without Cortex.
    _mount_create_docs(app)
    # Off, this import and the routes stay out of the app. A mounted no-op
    # would still be a new URL.
    if gov_enabled():
        from dms_api.gov_guard import bind_store
        from dms_api.routes import gov

        bind_store(settings)
        app.include_router(gov.router)
    if learned_memory.enabled():
        app.include_router(learned_memory.router)
    if webhooks.enabled():
        app.include_router(webhooks.router)
    if feedback.enabled():
        app.include_router(feedback.router)
    from dms_api.routes.onto_readiness import router as onto_readiness_router

    app.include_router(onto_readiness_router)
    from dms_api.routes.ml_insights import router as ml_insights_router

    app.include_router(ml_insights_router)
    return app


def _mount_create_docs(app: FastAPI) -> None:
    on = os.environ.get("DMS_CREATE_DOCS", "0").strip() == "1"
    try:
        from dms_api.routes import create_docs as create_docs_routes
    except ImportError:
        if on:
            raise
        return
    app.include_router(create_docs_routes.status_router)
    if on:
        app.include_router(create_docs_routes.router)


app = create_app()
