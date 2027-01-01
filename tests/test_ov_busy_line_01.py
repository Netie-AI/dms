"""BUSY-LINE-01: a busy OpenVault makes an ask wait its turn, not fail at once."""

from __future__ import annotations

import contextvars
import threading
import time

import pytest
from dms_core import ov_chat, ov_line
from dms_core.request_owner import bind_owner

EGRESS = ov_chat.Egress(role="sql", sends=frozenset({ov_chat.Sends.SCHEMA}))


class Reply:
    def __init__(self, status: int, retry: str | None = None) -> None:
        self.status_code = status
        self.headers = {"Retry-After": retry} if retry else {}

    def json(self):
        if self.status_code == 429:
            return {"error": {"type": "rate_limited", "limited_by": "requests"}}
        return {"ok": True}


class Provider:
    """Admits ``burst`` sends, then one every ``every`` seconds; else 429."""

    def __init__(self, burst: int, every: float) -> None:
        self.tokens, self.every = float(burst), every
        self.burst, self.at = float(burst), time.monotonic()
        self.lock = threading.Lock()
        self.served: list[str] = []
        self.refused = 0

    def post(self, url, headers, json, timeout):
        with self.lock:
            now = time.monotonic()
            self.tokens = min(self.burst, self.tokens + (now - self.at) / self.every)
            self.at = now
            if self.tokens < 1:
                self.refused += 1
                return Reply(429, f"{self.every:.2f}")
            self.tokens -= 1
            self.served.append(json["who"])
        return Reply(200)


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("DMS_BUSY_WAIT_S", "20")
    monkeypatch.delenv("DMS_HARNESS_SEC", raising=False)
    monkeypatch.delenv("DMS_LLM_DIRECT", raising=False)
    monkeypatch.delenv("DMS_EGRESS_GATE", raising=False)
    monkeypatch.setattr(ov_line, "START_GAP_S", 0.01)
    ov_line.LINE.reset()


def send(provider: Provider, who: str, deadline: float | None = None):
    bind_owner(who)
    return ov_chat.post_chat(
        {"who": who, "messages": []},
        egress=EGRESS,
        url="http://ov.test/v1/chat/completions",
        api_key="ov_test",
        post=provider.post,
        deadline=deadline,
    )


def together(provider: Provider, people: list[str], **kwargs) -> dict[int, object]:
    got: dict[int, object] = {}

    def one(i: int, who: str) -> None:
        try:
            got[i] = send(provider, who, **kwargs)
        except ov_chat.OvCallError as exc:
            got[i] = exc

    threads = []
    for i, who in enumerate(people):
        context = contextvars.copy_context()
        threads.append(threading.Thread(target=context.run, args=(one, i, who)))
        threads[-1].start()
        time.sleep(0.002)
    for thread in threads:
        thread.join(30)
    return got


def test_more_asks_than_the_limit_all_get_answered():
    provider = Provider(burst=3, every=0.1)
    got = together(provider, [f"p{i}" for i in range(12)])
    assert list(got.values()) == [{"ok": True}] * 12


def test_a_short_first_hop_deadline_does_not_turn_waiting_into_a_failure():
    provider = Provider(burst=1, every=0.6)
    together(provider, ["a"])
    got = together(provider, ["b", "c"], deadline=time.monotonic() + 0.3)
    assert list(got.values()) == [{"ok": True}] * 2


def test_one_persons_many_asks_do_not_starve_the_others():
    provider = Provider(burst=1, every=0.1)
    got = together(provider, ["hog"] * 10 + ["ana", "ben"])
    assert all(v == {"ok": True} for v in got.values())
    place = {who: provider.served.index(who) for who in ("ana", "ben")}
    assert max(place.values()) <= 4, provider.served


def test_when_the_wait_runs_out_it_says_busy(monkeypatch):
    monkeypatch.setenv("DMS_BUSY_WAIT_S", "0.5")
    provider = Provider(burst=0, every=5)
    started = time.monotonic()
    got = together(provider, ["a", "b"])
    assert [type(v) for v in got.values()] == [ov_chat.OvBusy] * 2
    assert time.monotonic() - started < 3


def test_digit_zero_nothing_queues(monkeypatch):
    monkeypatch.setenv("DMS_BUSY_WAIT_S", "0")
    provider = Provider(burst=0, every=60)
    with pytest.raises(ov_chat.OvBusy):
        send(provider, "a", deadline=time.monotonic() + 1)
    assert provider.refused == 1
    assert not ov_line.LINE.crowded()


def test_unset_setting_uses_the_team_wait(monkeypatch):
    monkeypatch.delenv("DMS_BUSY_WAIT_S")
    assert ov_line.wait_budget_s() == 90.0


def test_unset_setting_queues_a_small_team(monkeypatch):
    monkeypatch.delenv("DMS_BUSY_WAIT_S")
    provider = Provider(burst=1, every=0.05)
    got = together(provider, ["a", "b", "c"])
    assert all(v == {"ok": True} for v in got.values())
