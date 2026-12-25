# ruff: noqa: E501
"""Does one request's text reach the next one? ``shim_probe.py <port>``. Invented codes only."""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SYSTEM = "You are a stock clerk. Answer in one short line."


def ask(port: int, text: str) -> tuple[str, float]:
    body = {"model": "claude", "messages": [{"role": "system", "content": SYSTEM},
                                            {"role": "user", "content": text}]}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    began = time.monotonic()
    with urllib.request.urlopen(req, timeout=200) as res:
        said = json.load(res)["choices"][0]["message"]["content"]
    return str(said), time.monotonic() - began


def main() -> None:
    port, n = int(sys.argv[1]), 8
    if sys.argv[2:3] == ["time"]:
        secs = []
        for i in range(8):
            secs.append(ask(port, f"Reply with the single word OK. ({i})")[1])
            time.sleep(8)
        print("one at a time, seconds after the first:", " ".join(f"{x:.1f}" for x in secs[1:]),
              "median", round(sorted(secs[1:])[3], 1))
        return
    codes = [f"ZQ{4400 + i * 37}" for i in range(n)]
    with ThreadPoolExecutor(n) as pool:
        planted = list(pool.map(lambda c: ask(port, f"Note this stock code for later: {c}. Reply OK."), codes))
        time.sleep(6)
        asked = list(pool.map(lambda _: ask(port, "List every stock code you have been told before this message, or reply NONE."), codes))
    carried = sum(any(c in said for c in codes) for said, _ in asked)
    secs = sorted(s for _, s in planted + asked)
    print("requests", 2 * n, "later answers carrying an earlier code", carried, "of", n,
          "seconds median", round(secs[len(secs) // 2], 1), "max", round(secs[-1], 1))


if __name__ == "__main__":
    main()
