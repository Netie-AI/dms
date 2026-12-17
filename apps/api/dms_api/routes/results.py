"""Paged result rows and CSV / XLSX / Parquet download.

The ask path stores every executed result. Chat and the model see a 50-row
preview plus the exact row_count. These routes page and download the store.
"""

from __future__ import annotations

from typing import Any

from cortex_client import compliance_gate
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from dms_api.deps import CortexDep
from dms_api.gatekeeping import enforce
from dms_api.wiring import result_download, result_page

router = APIRouter(prefix="/v1/results", tags=["results"])


def _refuse(exc: BaseException) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail={"code": "result_not_found"})
    if isinstance(exc, ValueError):
        code = str(exc) or "bad_request"
        return HTTPException(status_code=400, detail={"code": code})
    return HTTPException(status_code=500, detail={"code": "result_store_failed"})


@router.get("/{result_id}")
def get_result_page(
    result_id: str,
    cortex: CortexDep,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=1000),
) -> dict[str, Any]:
    decision = compliance_gate(
        action="results.page",
        metadata={"task_id": "results.page", "result_id": result_id[:80]},
        client=cortex,
    )
    enforce(decision, mutation=False)
    try:
        return result_page(result_id, offset=offset, limit=limit)
    except Exception as exc:
        raise _refuse(exc) from exc


@router.get("/{result_id}/download")
def download_result(
    result_id: str,
    cortex: CortexDep,
    format: str = Query("parquet", alias="format"),
) -> Response:
    decision = compliance_gate(
        action="results.download",
        metadata={
            "task_id": "results.download",
            "result_id": result_id[:80],
            "format": format[:16],
        },
        client=cortex,
    )
    enforce(decision, mutation=False)
    try:
        data, filename, media = result_download(result_id, format)
    except Exception as exc:
        raise _refuse(exc) from exc
    return Response(
        content=data,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
