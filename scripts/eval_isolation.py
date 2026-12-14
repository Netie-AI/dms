"""DMS-CALIB-01: scorers and benches run cold.

Import and call ``arm()`` before the first ask. The library gate is
``dms_executor.eval_mode``. ``scoped_arm`` restores the previous value so a
test that calls ``main()`` does not leak the flag into the next test.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

FLAG = "DMS_EVAL_MODE"


def arm() -> None:
    os.environ[FLAG] = "1"


@contextmanager
def scoped_arm() -> Iterator[None]:
    prev = os.environ.get(FLAG)
    os.environ[FLAG] = "1"
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop(FLAG, None)
        else:
            os.environ[FLAG] = prev
