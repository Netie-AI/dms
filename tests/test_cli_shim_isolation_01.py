"""One request's text never reaches the next: no session resume, warm processes used once."""

from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

from tools.cli_shim import server as shim

#: A CLI that remembers, as the real one does: a resumed or reused process repeats
#: everything it was ever told.
FAKE = """
import json, os, sys
store = os.environ["CLI_FAKE_STORE"]
argv = sys.argv[1:]
def reply(prompt):
    seen = open(store).read() if "--resume" in argv and os.path.exists(store) else ""
    with open(store, "a") as fh:
        fh.write(prompt)
    with open(store + ".argv", "a") as fh:
        fh.write(str(os.getpid()) + " " + " ".join(a for a in argv if a.startswith("--")) + "\\n")
    return {"type": "result", "session_id": "s1", "result": seen + prompt}
if "--input-format" in argv:
    told = ""
    for line in sys.stdin:
        told += json.loads(line)["message"]["content"]
        print(json.dumps(reply(told)), flush=True)
else:
    print(json.dumps(reply(argv[-1])))
"""


def _fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    script = tmp_path / "claude"
    script.write_text(f"#!{sys.executable}\n{FAKE}", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("CLI_FAKE_STORE", str(tmp_path / "store"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return str(script)


def _ask(config: shim.ShimConfig, text: str) -> str:
    body = {"model": "claude", "messages": [{"role": "user", "content": text}]}
    status, payload, _backend = shim.handle_chat(body, config)
    assert status == 200 and payload is not None
    return str(payload["choices"][0]["message"]["content"])


@pytest.mark.parametrize("warm", ["0", "2"])
def test_a_later_request_sees_nothing_of_an_earlier_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warm: str
) -> None:
    monkeypatch.setenv("CLI_SHIM_WARM", warm)
    monkeypatch.delenv("CLI_SHIM_RESUME", raising=False)
    config = shim.ShimConfig(claude_bin=_fake(tmp_path, monkeypatch), concurrency=1)
    try:
        answers = [_ask(config, f"code-{i}") for i in range(5)]
    finally:
        shim.WARM.close()
    for i, said in enumerate(answers):
        assert [c for c in range(5) if f"code-{c}" in said] == [i]
    lines = (tmp_path / "store.argv").read_text().splitlines()
    assert len({line.split()[0] for line in lines}) == 5  # one process per request
    assert not any("--resume" in line for line in lines)
    assert all("--no-session-persistence" in line for line in lines)  # no request text left on disk
    if warm != "0":
        assert sum("--input-format" in line for line in lines) == 4  # the first one is cold


def test_a_warm_process_that_dies_falls_back_to_a_cold_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLI_SHIM_WARM", "1")
    binary = _fake(tmp_path, monkeypatch)
    config = shim.ShimConfig(claude_bin=binary, concurrency=1)
    try:
        assert _ask(config, "first").endswith("first")
        for waiting in shim.WARM._ready.values():  # noqa: SLF001
            for _born, child in waiting:
                child.kill()
                child.wait()
        said = _ask(config, "second")
        assert said.endswith("second") and "first" not in said
    finally:
        shim.WARM.close()


def test_a_request_that_may_be_resumed_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLI_SHIM_WARM", "0")
    monkeypatch.setenv("CLI_SHIM_RESUME", "1")
    config = shim.ShimConfig(claude_bin=_fake(tmp_path, monkeypatch), concurrency=1)
    _ask(config, "code-0")
    lines = (tmp_path / "store.argv").read_text().splitlines()
    assert lines and not any("--no-session-persistence" in line for line in lines)
