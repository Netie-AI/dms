"""The ``dms`` service Bearer for OpenVault. The token is never logged.

Same rule as ``dms_executor.manifest._load_service_token``: the env wins, else
the 0600 file it names. Lives in ``dms_core`` so ``cortex_client`` can read it
without importing the executor. A missing or unreadable file reads as empty.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Current ``dms`` service Bearer for OpenVault. Wins over the file.
SERVICE_TOKEN_ENV = "DMS_OV_SERVICE_TOKEN"
#: Path of the secret file holding that Bearer. Deployments set this one.
SERVICE_TOKEN_FILE_ENV = "DMS_OV_SERVICE_TOKEN_FILE"


def read_service_token() -> str:
    """The env token, else the file's. Empty when neither is readable."""
    token = os.environ.get(SERVICE_TOKEN_ENV, "").strip()
    if token:
        return token
    raw = os.environ.get(SERVICE_TOKEN_FILE_ENV, "").strip()
    if not raw:
        return ""
    try:
        return Path(raw).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""
