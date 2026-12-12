"""Public EX suite: BIRD 98 and Spider 2.0-Lite SQLite 135.

Measurement only. Not a product path. Not PASS.
"""

from __future__ import annotations

FLAG = "DMS_EX_SUITE"
KIND = "dms.ex_suite"
TICKET = "EX-SUITE-01"
BIRD98_N = 98
SPIDER_SQLITE_N = 135
DEFAULT_RUNS = 3
ARMS = ("dms", "baseline")
DATASETS = ("bird98", "spider2_lite_sqlite")
EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_CONFIG = 2
EMPTY_SURFACE = {"prompt": None, "envelope": None, "route": None}

# Mini-Dev question_id 0 through 97. Ids only. No question text and no SQL.
BIRD98_IDS = tuple(range(BIRD98_N))
