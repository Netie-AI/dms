"""CI collects tests/. Cases live next to the executor package."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_CANON = (
    Path(__file__).resolve().parents[1]
    / "packages"
    / "executor"
    / "tests"
    / "test_sqlite_duckdb_strftime.py"
)
_spec = importlib.util.spec_from_file_location("sqlite_duckdb_strftime_cases", _CANON)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

test_sqlite_strftime_order_executes_year_not_null = (
    _mod.test_sqlite_strftime_order_executes_year_not_null
)
test_duckdb_strftime_order_stays_intact = _mod.test_duckdb_strftime_order_stays_intact
test_all_null_computed_column_triggers_repair = _mod.test_all_null_computed_column_triggers_repair
test_bare_null_column_is_not_a_computed_repair = _mod.test_bare_null_column_is_not_a_computed_repair
