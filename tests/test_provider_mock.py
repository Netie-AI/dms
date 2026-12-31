"""Rung-2 provider mock: the official anthropic SDK against provider_standins/mock_anthropic.py.

PROVIDER: mock. Every test runs in-process on an ephemeral loopback port. Nothing here calls
the real Anthropic API; the only key used is the clearly fake ``common.MOCK_TEST_KEY``.
"""

from __future__ import annotations

import http.client
import json
import sys
from pathlib import Path

import anthropic
import pytest
from anthropic.types import Message

sys.path.insert(0, str(Path(__file__).parent / "provider_standins"))
import common  # noqa: E402
import mock_anthropic  # noqa: E402

MODEL = "claude-haiku-5-5"
USER = [{"role": "user", "content": "hi"}]


def _message(text: str = "hello from the fixture, long enough to chunk") -> dict:
    return {
        "id": "msg_fx_1", "type": "message", "role": "assistant", "model": MODEL,
        "content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
        "stop_sequence": None, "usage": {"input_tokens": 3, "output_tokens": 7},
    }


def _write(root: Path, scenario: str, *resps: dict, reqs: dict[int, dict] | None = None) -> Path:
    d = root / scenario
    d.mkdir(parents=True)
    for i, resp in enumerate(resps, 1):
        (d / f"{i:02d}.resp.json").write_text(json.dumps(resp), encoding="utf-8")
    for i, req in (reqs or {}).items():
        (d / f"{i:02d}.req.json").write_text(json.dumps({"body": req}), encoding="utf-8")
    return root


@pytest.fixture
def start(tmp_path):
    started = []

    def _start(scenario: str | None = None, *resps: dict,
               reqs: dict[int, dict] | None = None, log=None):
        if scenario:
            _write(tmp_path, scenario, *resps, reqs=reqs)
        srv, url = mock_anthropic.serve_in_thread(
            fixtures_dir=tmp_path, scenario=scenario, log_path=log)
        started.append(srv)
        return srv, url

    yield _start
    for srv in started:
        srv.shutdown()
        srv.server_close()


def client(url: str, key: str = common.MOCK_TEST_KEY) -> anthropic.Anthropic:
    return anthropic.Anthropic(base_url=url, api_key=key, max_retries=0)


def create(c: anthropic.Anthropic, **kw):
    return c.messages.create(model=MODEL, max_tokens=16, messages=USER, **kw)


def test_echo_returns_message_and_provider_header(start):
    _, url = start()
    raw = client(url).messages.with_raw_response.create(model=MODEL, max_tokens=16, messages=USER)
    assert raw.headers["x-netie-provider"] == "mock"
    assert raw.headers["request-id"].startswith("req_mock_")
    msg = raw.parse()
    assert isinstance(msg, Message)
    assert msg.model == MODEL and msg.stop_reason == "end_turn"
    assert msg.content[0].text.startswith("MOCK reply ")
    again = create(client(url))
    assert again.content[0].text == msg.content[0].text  # deterministic for the same body
    other = client(url).messages.create(
        model=MODEL, max_tokens=16, messages=[{"role": "user", "content": "x"}])
    assert other.content[0].text != msg.content[0].text


def test_wrong_key_is_401_authentication_error(start):
    _, url = start()
    with pytest.raises(anthropic.AuthenticationError) as ei:
        create(client(url, "sk-ant-api03-wrong"))
    assert ei.value.status_code == 401
    assert ei.value.body["error"]["type"] == "authentication_error"
    assert ei.value.response.headers["x-netie-provider"] == "mock"


def test_models_list_and_wrong_key(start):
    _, url = start()
    page = client(url).models.list()
    assert [m.id for m in page.data] == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
    with pytest.raises(anthropic.AuthenticationError) as ei:
        client(url, "nope").models.list()
    assert ei.value.status_code == 401


def test_x_api_key_header_also_accepted_and_version_required(start):
    srv, _ = start()
    port = srv.server_address[1]

    def get(headers):
        c = http.client.HTTPConnection("127.0.0.1", port)
        c.request("GET", "/v1/models", headers=headers)
        r = c.getresponse()
        body = json.loads(r.read())
        c.close()
        return r.status, body, r.getheader("x-netie-provider")

    status, _, prov = get({"x-api-key": common.MOCK_TEST_KEY, "anthropic-version": "2023-06-01"})
    assert (status, prov) == (200, "mock")
    status, body, _ = get({"x-api-key": common.MOCK_TEST_KEY})
    assert status == 400 and body["error"]["message"] == "anthropic-version: header is required"
    status, body, _ = get({"x-api-key": "bad", "anthropic-version": "2023-06-01"})
    assert status == 401 and body["error"]["message"] == "invalid x-api-key"
    c = http.client.HTTPConnection("127.0.0.1", port)
    c.request("GET", "/nope")
    r = c.getresponse()
    r.read()
    assert r.status == 404 and r.getheader("x-netie-provider") == "mock"


def test_invalid_body_is_400(start):
    _, url = start()
    with pytest.raises(anthropic.BadRequestError) as ei:
        client(url).messages.create(
            model=MODEL, max_tokens=16, messages=[{"role": "assistant", "content": "x"}])
    assert ei.value.body["error"]["type"] == "invalid_request_error"
    assert "user" in ei.value.body["error"]["message"]
    with pytest.raises(anthropic.BadRequestError):
        client(url).messages.create(model=MODEL, max_tokens=16, messages=[])


def test_replay_429_headers_visible(start):
    fx = {"status": 429,
          "headers": {"retry-after": "7", "anthropic-ratelimit-requests-remaining": "0"},
          "body": {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}}
    _, url = start("rl", fx)
    with pytest.raises(anthropic.RateLimitError) as ei:
        create(client(url))
    resp = ei.value.response
    assert ei.value.status_code == 429
    assert resp.headers["retry-after"] == "7"
    assert resp.headers["anthropic-ratelimit-requests-remaining"] == "0"
    assert resp.headers["x-netie-provider"] == "mock"
    assert ei.value.body["request_id"].startswith("req_mock_")  # filled in by the mock


def test_replay_529_overloaded(start):
    fx = {"status": 529, "headers": {},
          "body": {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}}
    _, url = start("ov", fx)
    with pytest.raises(anthropic.APIStatusError) as ei:
        create(client(url))
    assert ei.value.status_code == 529
    assert isinstance(ei.value, anthropic.InternalServerError)
    assert ei.value.body["error"]["type"] == "overloaded_error"


def test_stream_happy_path_echo(start):
    _, url = start()
    with client(url).messages.stream(model=MODEL, max_tokens=16, messages=USER) as s:
        text = "".join(s.text_stream)
        final = s.get_final_message()
    assert text.startswith("MOCK reply ") and len(text) == len("MOCK reply ") + 12
    assert isinstance(final, Message)
    assert final.content[0].text == text
    assert final.stop_reason == "end_turn"
    assert final.usage.output_tokens >= 1


def test_stream_synthesised_from_json_fixture(start):
    _, url = start("syn", {"status": 200, "headers": {}, "body": _message()})
    with client(url).messages.stream(model=MODEL, max_tokens=16, messages=USER) as s:
        text = "".join(s.text_stream)
    assert text == _message()["content"][0]["text"]


def test_stream_cut_after_3_ends_silently_without_message_stop(start):
    sse = common.sse_events_from_message(_message())
    _, url = start("cut", {"status": 200, "headers": {}, "sse": sse, "cut_after": 3})
    seen, text = [], ""
    with client(url).messages.stream(model=MODEL, max_tokens=16, messages=USER) as s:
        for ev in s:  # the SDK does NOT raise on a clean close mid-stream
            seen.append(ev.type)
            if ev.type == "text":
                text += ev.text
        final = s.get_final_message()
    # message_start, content_block_start, one content_block_delta; nothing after
    assert "message_stop" not in seen
    assert seen[:3] == ["message_start", "content_block_start", "content_block_delta"]
    assert final.stop_reason is None  # incomplete: no message_delta/message_stop ever arrived
    assert final.content[0].text == text
    assert text and text != _message()["content"][0]["text"]


def test_stream_request_against_json_error_fixture_raises(start):
    err = {"type": "rate_limit_error", "message": "x"}
    fx = {"status": 429, "headers": {}, "body": {"type": "error", "error": err}}
    _, url = start("rl2", fx)
    with pytest.raises(anthropic.RateLimitError):
        with client(url).messages.stream(model=MODEL, max_tokens=16, messages=USER) as s:
            list(s)


def test_non_stream_request_against_sse_fixture_is_500(start):
    sse = common.sse_events_from_message(_message())
    _, url = start("sse1", {"status": 200, "headers": {}, "sse": sse})
    with pytest.raises(anthropic.InternalServerError) as ei:
        create(client(url))
    assert ei.value.status_code == 500
    assert "fixture 01 is a stream, request was not" in ei.value.body["error"]["message"]


def test_scenario_exhausted_is_500(start):
    _, url = start("one", {"status": 200, "headers": {}, "body": _message()})
    assert create(client(url)).content[0].text.startswith("hello from the fixture")
    with pytest.raises(anthropic.InternalServerError) as ei:
        create(client(url))
    assert ei.value.status_code == 500
    assert ei.value.body["error"]["message"] == "mock: scenario one exhausted after 1 calls"


def test_control_endpoints_log_and_divergence(start, tmp_path):
    logf = tmp_path / "mock.jsonl"
    srv, url = start("div", {"status": 200, "headers": {}, "body": _message()},
                     reqs={1: {"model": MODEL, "messages": USER, "stream": False}}, log=str(logf))
    port = srv.server_address[1]

    def ctl(method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", port)
        c.request(method, path, body=json.dumps(body) if body is not None else None)
        r = c.getresponse()
        data = json.loads(r.read())
        c.close()
        return r.status, data

    # request differs from the fixture (extra system, two messages): logged, never failed
    c = client(url)
    c.messages.create(model="claude-opus-5-5", max_tokens=16, system="s",
                      messages=[*USER, {"role": "assistant", "content": "a"}, USER[0]])
    status, log = ctl("GET", "/_mock/log")
    assert status == 200 and len(log) == 1
    entry = log[0]
    assert entry["call"] == 1 and entry["scenario"] == "div" and entry["status"] == 200
    assert entry["headers"]["authorization"] == "<TEST_KEY>"
    assert any(d.startswith("model:") for d in entry["divergence"])
    assert any(d.startswith("has_system:") for d in entry["divergence"])
    assert common.MOCK_TEST_KEY not in json.dumps(log)
    assert len(logf.read_text().splitlines()) == 1

    assert ctl("POST", "/_mock/scenario", {"name": "missing"})[0] == 404
    assert ctl("POST", "/_mock/scenario", {"name": "div"})[0] == 200  # resets the counter
    assert create(c).content[0].text.startswith("hello from the fixture")
    assert ctl("POST", "/_mock/scenario", {"name": None})[0] == 200
    assert create(c).content[0].text.startswith("MOCK reply ")
    assert ctl("POST", "/_mock/reset")[0] == 200
    assert ctl("GET", "/_mock/log")[1] == []


def test_require_loopback_refuses_non_loopback_and_accepts_loopback():
    for bad in ("0.0.0.0", "::", "192.0.2.10", ""):
        with pytest.raises(common.NonLoopbackBind):
            common.require_loopback(bad)
    common.require_loopback("127.0.0.1")
    common.require_loopback("localhost")
    with pytest.raises(common.NonLoopbackBind):
        mock_anthropic.make_server("0.0.0.0", 0)
    assert mock_anthropic.main(["--host", "0.0.0.0", "--port", "0"]) == 2


def test_auth_gate_can_fail(start, monkeypatch):
    """The 401 assertion depends on the gate: break the gate and the same request succeeds."""
    _, url = start()
    with pytest.raises(anthropic.AuthenticationError):  # gate intact
        create(client(url, "wrong-key"))
    monkeypatch.setattr(mock_anthropic, "key_ok", lambda provided: True)  # gate broken
    msg = create(client(url, "wrong-key"))
    assert isinstance(msg, Message) and msg.content[0].text.startswith("MOCK reply ")
