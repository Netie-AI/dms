"""Every DMS env flag reader: on only for the digit 1."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from cortex_client.ask_clock import (
  ask_lean_cancel,
  ask_lean_defer,
  ask_lean_single,
  ask_lean_trim,
  ask_timings_enabled,
)
from cortex_client.compute import (
  cloop_b_enabled,
  gen01_rules_enabled,
  ontology_ranked_lane_enabled,
  schema_retry_enabled,
  stage_budget_enabled,
  tie_projection_enabled,
)
from cortex_client.insights import schema_context_enabled
from cortex_client.runtime_check import runtime_selfcheck_enabled
from dms_api import settings as settings_mod
from dms_core.ask_stream import _big_steps, stream_enabled
from dms_core.control_plane.connect_grants import sql_source_bind_enabled
from dms_executor.ai_first import ai_first_enabled
from dms_executor.arbiter import arbiter_enabled
from dms_executor.ask_ladder import ask_ladder_enabled
from dms_executor.bronze_sheet_ask import bronze_sheet_lane_enabled
from dms_executor.cca.cascade import cascade_enabled
from dms_executor.clarify import ai_clarify_enabled
from dms_executor.drivers import flag_on
from dms_executor.generative_ask import served_diag_enabled
from dms_executor.verified_queries import vq_rag_enabled

_TOKEN_CASES: tuple[tuple[str, bool], ...] = (
  ("1", True),
  ("", False),
  ("0", False),
  ("true", False),
  ("yes", False),
  ("on", False),
  ("01", False),
  (" 1", False),
  ("1 ", False),
  ("1\n", False),
)


def test_env_flag_on_exact_digit_only() -> None:
  from dms_core.env_flag import env_flag_on

  assert env_flag_on("DMS_X", source={"DMS_X": "1"}) is True
  for raw in (" 1", "1 ", "1\n", "true", "yes", "on", "01", "  1  "):
    assert env_flag_on("DMS_X", source={"DMS_X": raw}) is False


def test_env_flag_raw_exact_string_only() -> None:
  from dms_core.env_flag import env_flag_raw

  assert env_flag_raw("1") is True
  assert env_flag_raw(True) is True
  assert env_flag_raw(False) is False
  for raw in (None, "", "0", " 1", "1\n", "true", "yes"):
    assert env_flag_raw(raw) is False


def test_settings_honours_bool_constructor_and_exact_env_only(
  monkeypatch: pytest.MonkeyPatch,
) -> None:
  from dms_api.settings import Settings

  settings_mod.get_settings.cache_clear()
  assert (
    Settings(_env_file=None, dms_harness_ask_paths=True).dms_harness_ask_paths  # type: ignore[call-arg]
    is True
  )
  assert (
    Settings(_env_file=None, dms_harness_ask_paths=False).dms_harness_ask_paths  # type: ignore[call-arg]
    is False
  )
  monkeypatch.delenv("DMS_HARNESS_ASK_PATHS", raising=False)
  assert Settings(_env_file=None).dms_harness_ask_paths is False  # type: ignore[call-arg]
  monkeypatch.setenv("DMS_HARNESS_ASK_PATHS", "1")
  assert Settings(_env_file=None).dms_harness_ask_paths is True  # type: ignore[call-arg]
  for raw in ("true", " 1", "yes"):
    monkeypatch.setenv("DMS_HARNESS_ASK_PATHS", raw)
    assert Settings(_env_file=None).dms_harness_ask_paths is False  # type: ignore[call-arg]
  settings_mod.get_settings.cache_clear()

_SETTINGS_BOOLS: tuple[tuple[str, str], ...] = (
  ("DMS_DEMO_FALLBACK", "dms_demo_fallback"),
  ("DMS_MCP", "dms_mcp"),
  ("DMS_MCP_V2", "dms_mcp_v2"),
  ("DMS_CONNECT_API", "dms_connect_api"),
  ("DMS_CONNECT_V2", "dms_connect_v2"),
  ("DMS_HARNESS_ASK_PATHS", "dms_harness_ask_paths"),
  ("DMS_RUNTIME_SELFCHECK", "dms_runtime_selfcheck"),
)


def _settings_reader(field: str) -> Callable[[], bool]:
  def read() -> bool:
    settings_mod.get_settings.cache_clear()
    try:
      return bool(getattr(settings_mod.get_settings(), field))
    finally:
      settings_mod.get_settings.cache_clear()

  return read


READERS: tuple[tuple[str, Callable[[], bool]], ...] = (
  ("DMS_SQL_SOURCE_BIND", sql_source_bind_enabled),
  ("DMS_VQ_RAG", vq_rag_enabled),
  ("DMS_AI_CLARIFY", ai_clarify_enabled),
  ("DMS_AI_FIRST", ai_first_enabled),
  ("DMS_AI_ARBITER", arbiter_enabled),
  ("DMS_ASK_LADDER", ask_ladder_enabled),
  ("DMS_LANE_BRONZE_SHEET", bronze_sheet_lane_enabled),
  ("DMS_CCA_CASCADE", cascade_enabled),
  ("DMS_SERVED_ATTR_DIAG", served_diag_enabled),
  ("DMS_SCHEMA_CONTEXT", schema_context_enabled),
  ("DMS_LANE_ONTOLOGY_RANKED", ontology_ranked_lane_enabled),
  ("DMS_GEN01_RULES", gen01_rules_enabled),
  ("DMS_CLOOP_B", cloop_b_enabled),
  ("DMS_SCHEMA_RETRY", schema_retry_enabled),
  ("DMS_RUNTIME_SELFCHECK", runtime_selfcheck_enabled),
  ("DMS_ASK_TIMINGS", ask_timings_enabled),
  ("DMS_ASK_LEAN_CANCEL", ask_lean_cancel),
  ("DMS_ASK_LEAN_DEFER", ask_lean_defer),
  ("DMS_ASK_LEAN_TRIM", ask_lean_trim),
  ("DMS_ASK_LEAN_SINGLE", ask_lean_single),
  ("DMS_CONNECT_GAUSS", lambda: flag_on("DMS_CONNECT_GAUSS")),
  ("DMS_CONNECT_ORACLE", lambda: flag_on("DMS_CONNECT_ORACLE")),
  ("DMS_STAGE_BUDGET", stage_budget_enabled),
  ("DMS_TIE_PROJECTION", tie_projection_enabled),
  ("DMS_BIG_SCHEMA", _big_steps),
  *((env, _settings_reader(field)) for env, field in _SETTINGS_BOOLS),
)


@pytest.mark.parametrize("env_name,reader", READERS)
@pytest.mark.parametrize("token,expected", _TOKEN_CASES)
def test_flag_accepts_only_digit_one(
  env_name: str,
  reader: Callable[[], bool],
  token: str,
  expected: bool,
  monkeypatch: pytest.MonkeyPatch,
) -> None:
  for other, _ in READERS:
    monkeypatch.delenv(other, raising=False)
  monkeypatch.delenv("DMS_ASK_STREAM", raising=False)
  monkeypatch.delenv("DMS_DEADLINE_ADAPTIVE", raising=False)
  monkeypatch.delenv("DMS_AI_FLOOR", raising=False)
  monkeypatch.delenv("DMS_SELL_PROFILE", raising=False)
  monkeypatch.delenv("DMS_ASK_LEAN", raising=False)
  if env_name in {e for e, _ in _SETTINGS_BOOLS}:
    settings_mod.get_settings.cache_clear()
  if token:
    monkeypatch.setenv(env_name, token)
  else:
    monkeypatch.delenv(env_name, raising=False)
  assert reader() is expected
  if env_name in {e for e, _ in _SETTINGS_BOOLS}:
    settings_mod.get_settings.cache_clear()


@pytest.mark.parametrize("token,expected", _TOKEN_CASES)
def test_ask_stream_flag_digit_one(
  token: str, expected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
  for name in ("DMS_DEADLINE_ADAPTIVE", "DMS_AI_FLOOR", "DMS_SELL_PROFILE"):
    monkeypatch.delenv(name, raising=False)
  if token:
    monkeypatch.setenv("DMS_ASK_STREAM", token)
  else:
    monkeypatch.delenv("DMS_ASK_STREAM", raising=False)
  assert stream_enabled() is expected