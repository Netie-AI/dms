"""Pytest defaults.

``DMS_CLOOP_B`` and ``DMS_LANE_ONTOLOGY_RANKED`` stay off unless a test sets
them. The suite exercises those defaults.

``DMS_PLAIN_PATH`` is on in the product unless the digit ``0``. Pytest pins
``0``: the suite has no model, so the rule lanes stay the thing under test
unless a case sets the flag.

``DMS_JUDGE_GATES`` is on in the product unless the digit ``0``. Pytest pins
``0``: the suite has no model, so the AST E10/E11/E12 gates stay under test
unless a case sets the flag.

Hermetic OpenVault (F125a, refs #273). ``dms_api.app`` runs ``create_app()`` at
import, which runs ``Executor.startup()``: it probes OpenVault on :5000 and, if
one answers, loads the live intermediate signing key into the pytest process.
Patched here, at conftest import, before any test module imports ``dms_api``:

* discovery never offers a live-stack URL, so with no fake configured
  ``probe_openvault`` reports OpenVault absent and does no network I/O. A test
  that points ``OPENVAULT_URL`` or ``preferred_url`` at a loopback fake on any
  other port still discovers it;
* ``ManifestMinter.fetch_intermediate`` refuses a live-stack URL the way an
  unreachable vault does, so no lazy fetch can reach the live key either;
* every other httpx request to a live-stack port (``/health`` probes Cortex
  :8010 and OpenVault :5000, a default ``CortexClient`` points at :8010) is
  refused with ``httpx.ConnectError`` before a socket opens: the stack reads
  as down, deterministically, whether or not it is running.

A test that must exercise the real discovery, key fetch, or transport requests
the ``real_openvault`` fixture.
"""

from __future__ import annotations

import functools
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import dms_executor.openvault_discovery as _ovd
import httpx
import pytest
from cortex_client.compute import begin_answer_model_calls
from dms_executor.manifest import OV_MINT_FAILED, ManifestMinter, OpenVaultTokenError

# Product default is on. Pytest has no model. Pin 0 before module-scoped
# fixtures ask (redteam harness, pack door, findings). A test of the on
# path sets 1. A test of the default-on reading deletes the flag.
os.environ["DMS_PLAIN_PATH"] = "0"
os.environ["DMS_JUDGE_GATES"] = "0"

# Product default is on since dms#980: a refusal reads as a plain sentence and its
# code stays in ``assumptions``. About 40 files find WHICH check refused by the code in
# the text, so the suite pins 0 and they keep asserting exactly what they did. A test
# of the default deletes the flag: ``test_plain_reasons_01`` (every code, every render
# point), ``test_plain_reasons_default_980`` and ``test_text_money_947`` (the ask route).
os.environ["DMS_PLAIN_REASONS"] = "0"

# The local live stack: OpenVault, Cortex, and the two sidecars beside them.
LIVE_STACK_PORTS = frozenset({5000, 8010, 8011, 8090})


def _targets_live_stack(url: str | None) -> bool:
    try:
        return urlsplit(str(url or "")).port in LIVE_STACK_PORTS
    except ValueError:
        return False


_real_candidate_urls = _ovd._candidate_urls
_real_fetch_intermediate = ManifestMinter.fetch_intermediate


def _hermetic_candidate_urls(preferred: str | None) -> list[str]:
    return [u for u in _real_candidate_urls(preferred) if not _targets_live_stack(u)]


def _hermetic_fetch_intermediate(self: ManifestMinter, *, ttl_s: int | None = None):
    if _targets_live_stack(self.openvault_url):
        raise OpenVaultTokenError(
            OV_MINT_FAILED, "intermediate: ConnectError (hermetic tests: live OpenVault)"
        )
    return _real_fetch_intermediate(self, ttl_s=ttl_s)


_real_handle = httpx.HTTPTransport.handle_request
_real_handle_async = httpx.AsyncHTTPTransport.handle_async_request


def _refuse_live(request: httpx.Request) -> None:
    if request.url.port in LIVE_STACK_PORTS:
        raise httpx.ConnectError(
            f"hermetic tests: live-stack port {request.url.port} refused", request=request
        )


@functools.wraps(_real_handle)
def _hermetic_handle(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
    _refuse_live(request)
    return _real_handle(self, request)


@functools.wraps(_real_handle_async)
async def _hermetic_handle_async(
    self: httpx.AsyncHTTPTransport, request: httpx.Request
) -> httpx.Response:
    _refuse_live(request)
    return await _real_handle_async(self, request)


_ovd._candidate_urls = _hermetic_candidate_urls
ManifestMinter.fetch_intermediate = _hermetic_fetch_intermediate  # type: ignore[method-assign]
httpx.HTTPTransport.handle_request = _hermetic_handle  # type: ignore[method-assign]
httpx.AsyncHTTPTransport.handle_async_request = _hermetic_handle_async  # type: ignore[method-assign]


@pytest.fixture(scope="module", autouse=True)
def _plain_path_off_before_module_asks() -> None:
    """Re-pin before a module fixture asks. Function autouse is too late."""
    os.environ["DMS_PLAIN_PATH"] = "0"
    os.environ["DMS_PLAIN_REASONS"] = "0"
    os.environ["DMS_JUDGE_GATES"] = "0"


@pytest.fixture(autouse=True)
def _plain_path_off_in_pytest() -> Iterator[None]:
    """Product default is on. The suite has no model, so it pins 0.

    Own MonkeyPatch, not the ``monkeypatch`` fixture: requesting that here
    would set it up before the other autouse fixtures, so their teardowns
    would run while a test's own patches are still in place (schema_context
    ``stop_index_builds`` is one). A test of the default-on reading deletes
    the flag. A test of the on path sets 1. A test of the old rule path
    keeps this pin.
    """
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("DMS_PLAIN_PATH", "0")
        mp.setenv("DMS_PLAIN_REASONS", "0")
        mp.setenv("DMS_JUDGE_GATES", "0")
        yield


@pytest.fixture
def real_openvault(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Opt out: the real discovery, key fetch, and transport, for this test only.

    Pair it with a loopback fake or a socket sentinel. Nothing else stops it
    reaching a live OpenVault on :5000.
    """
    monkeypatch.setattr(_ovd, "_candidate_urls", _real_candidate_urls)
    monkeypatch.setattr(ManifestMinter, "fetch_intermediate", _real_fetch_intermediate)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _real_handle)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _real_handle_async)
    yield


#: F-TBD-121 (#905): modules whose fake Cortex executes on the DMS file and whose
#: Executor has no file of its own. A certified door rechecks on the file Cortex
#: ran on and abstains (``engine_lake_not_named``) when it cannot name one. For
#: these fakes the DMS file IS that file, so it is named, read at call time so a
#: test's own ``DMS_WAREHOUSE_DB`` is followed. Tests of the resolver itself and
#: of the unnamed case (tests/redteam/test_certified_recheck_121a.py,
#: test_pack_door_recheck_01.py) are not listed and keep the real resolver.
_FAKE_CORTEX_ON_DMS_FILE = frozenset(
    {
        "test_bank_02_audit_export",
        "test_connect_gauss_oracle_01",
        "test_connect_grant_01",
        "test_e9_02_ask_envelope",
        "test_grounding_manifest",
        "test_name_echo_01",
        "test_served_attr_01",
        "test_space_boundary_envelope",
    }
)
#: Modules whose fake Cortex answers in the engine warehouse's encoding
#: (``txn_type = 'OUT'``; the DMS seed stores ``'outbound'``). Naming the DMS file
#: would make clause 1 refuse their filter (value_not_found), which is right for a
#: DMS file and wrong for the engine they stand for. They get a seeded copy recoded
#: as the engine stores it, made on first use in the test's own tmp dir.
_FAKE_CORTEX_ON_ENGINE_SHAPED_FILE = frozenset(
    {
        "test_gen01_generative_ask",
        "test_gen03_contain_ask_path",
        "test_live_ask",
        "test_vq01_ask_envelope",
    }
)
_ENGINE_TXN_TYPES = {"outbound": "OUT", "inbound": "IN"}


def _engine_shaped_copy(root: Path) -> Path:
    import duckdb
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    lake = root / "engine_shaped.duckdb"
    if lake.is_file():
        return lake
    ensure_demo_warehouse(lake)
    con = duckdb.connect(str(lake))
    try:
        for dms_value, engine_value in _ENGINE_TXN_TYPES.items():
            con.execute(
                "UPDATE transactions SET txn_type = ? WHERE txn_type = ?",
                [engine_value, dms_value],
            )
    finally:
        con.close()
    return lake


@pytest.fixture(autouse=True)
def _fake_cortex_runs_on_the_dms_file(request: pytest.FixtureRequest) -> Iterator[None]:
    # Its own MonkeyPatch, not the ``monkeypatch`` fixture: requesting that here would
    # set it up before the other autouse fixtures, so their teardowns would run while
    # a test's own patches are still in place.
    module = getattr(request.node, "module", None)
    name = str(getattr(module, "__name__", "")).rsplit(".", 1)[-1]
    if name not in _FAKE_CORTEX_ON_DMS_FILE | _FAKE_CORTEX_ON_ENGINE_SHAPED_FILE:
        yield
        return
    from dms_executor import warehouse_identity

    if name in _FAKE_CORTEX_ON_DMS_FILE:
        from dms_executor.demo_warehouse import warehouse_path

        named = warehouse_path
    else:
        root = request.getfixturevalue("tmp_path")

        def named() -> Path:
            return _engine_shaped_copy(root)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(warehouse_identity, "explicit_engine_warehouse", named)
        yield


@pytest.fixture(autouse=True)
def _fresh_answer_model_calls() -> None:
    """F124: every test starts with zero generate calls recorded.

    ``cortex_client.compute._answer_model_calls`` is a ContextVar; pytest runs
    every sync test in one context, so a count spent by one test (a cap test
    calling ``note_model_call``) otherwise carries into the next.
    """
    begin_answer_model_calls()


@pytest.fixture(autouse=True)
def _no_value_groups_bound() -> None:
    """Every test starts with no declared value groups bound for clause 1.

    ``stated_values._ASK_GROUPS`` is a ContextVar an ask binds and never unbinds; an
    ask in one test (a demo-ontology ask binds OUT/outbound) otherwise carries into
    the next test's unbound probe.
    """
    from dms_executor.stated_values import bind_value_groups

    bind_value_groups(None)


def _stop_schema_indexes() -> None:
    """Join a background catalog index if this process started one.

    The index reads on the same read-only parent as the next test. Leaving
    it running, then closing that parent, makes the next ``fetchall`` raise
    ``No open result set``.
    """
    mod = sys.modules.get("dms_executor.schema_context")
    if mod is not None:
        mod.stop_index_builds()


@pytest.fixture(autouse=True)
def _release_lake_and_parse() -> Iterator[None]:
    """The read parent stays open between asks. Drop it after each test.

    A later test that opens the same file itself, or the temp directory
    cleanup, must not find the process still holding the file. The schema
    index thread is stopped first, then again after the parent closes, so
    it cannot reopen the file under the next test.
    """
    yield
    from dms_executor.lake_registry import close_lakes
    from dms_executor.sql_parse import release_ask_parse

    release_ask_parse()
    _stop_schema_indexes()
    close_lakes()
    _stop_schema_indexes()
