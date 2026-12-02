"""SUBMIT-422-01: a Cortex refusal sent as 422 reaches DMS with its status and body.

The generated submit parser reads every 422 as FastAPI's validation list
(``{"detail": [{loc, msg, type}]}``). Cortex's named refusal is
``{"detail": {"code", "message"}}``; on a 422 the parser died on it with a bare
``ValueError`` and the status and code were lost. Cortex will move
``sql_gate_abstain`` / ``sql_runtime_error`` from 403 to 422 only after this
lands. A refusal 422 now raises ``UnexpectedStatus(422, body)`` exactly as a 403
does; a FastAPI validation 422 parses as before.
"""

from __future__ import annotations

import json

import httpx
import pytest
from cortex_client.client import CortexClient
from cortex_client.generated.api.contract import submit as submit_api
from cortex_client.generated.errors import UnexpectedStatus
from cortex_contract.execution import Manifest, PoolSpec, SubmitRequest

REFUSAL = json.dumps(
    {"detail": {"code": "sql_gate_abstain", "message": "Table bronze.x does not exist"}}
).encode()
VALIDATION = json.dumps(
    {"detail": [{"loc": ["body", "pool"], "msg": "Field required", "type": "missing"}]}
).encode()


def _client(status: int, content: bytes) -> CortexClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/contract/submit"
        return httpx.Response(
            status, content=content, headers={"content-type": "application/json"}
        )

    client = CortexClient("http://cortex.test")
    client._client.set_httpx_client(
        httpx.Client(base_url="http://cortex.test", transport=httpx.MockTransport(handler))
    )
    return client


def _req() -> SubmitRequest:
    return SubmitRequest(
        pool=PoolSpec(id="pool_422"),
        plan={"kind": "sql"},
        body={"sql": "SELECT 1"},
        manifest=Manifest(
            session_id="ses_422",
            org_id="org_422",
            expires_at="2099-01-01T00:00:00Z",
            signature="sig_422",
        ),
    )


@pytest.mark.parametrize("status", [422, 403])
def test_a_cortex_refusal_raises_its_status_with_the_body_intact(status: int) -> None:
    with pytest.raises(UnexpectedStatus) as caught:
        _client(status, REFUSAL).submit(_req())
    assert caught.value.status_code == status
    assert caught.value.content == REFUSAL
    detail = json.loads(caught.value.content)["detail"]
    assert detail["code"] == "sql_gate_abstain"


def test_before_this_fix_a_refusal_422_lost_its_status() -> None:
    """The generated parser, called as client.submit used to, on the same 422."""
    client = _client(422, REFUSAL)
    with pytest.raises(Exception) as caught:
        submit_api.sync(client=client._client, body=submit_api.SubmitRequest.from_dict(
            {"pool": {"id": "p"}, "plan": {"kind": "sql"}, "body": {}, "manifest": {
                "session_id": "s", "org_id": "o", "expires_at": "x", "signature": "g"}}
        ))
    assert not isinstance(caught.value, UnexpectedStatus)


def test_a_fastapi_validation_422_parses_as_before() -> None:
    client = _client(422, VALIDATION)
    with pytest.raises(Exception) as now:
        client.submit(_req())
    assert not isinstance(now.value, UnexpectedStatus)
    parsed = submit_api._build_response(
        client=client._client, response=httpx.Response(422, content=VALIDATION)
    ).parsed
    assert type(parsed).__name__ == "HTTPValidationError"
    # Same outcome as the untouched generated path.
    with pytest.raises(type(now.value)):
        from cortex_contract.execution import QueryResult

        QueryResult.model_validate(parsed.to_dict())


def test_a_served_submit_is_unchanged() -> None:
    ok = json.dumps({"ok": True, "status": "ok", "run_id": "run_1", "output": {"rows": []}})
    result = _client(200, ok.encode()).submit(_req())
    assert (result.ok, result.status, result.run_id) == (True, "ok", "run_1")
