# ruff: noqa: E501
"""Counts from /work: outcomes, seconds, model calls per answer, leaks."""

from __future__ import annotations

import collections
import json
import statistics
import sys

import common as c


def rows(name: str) -> list[dict]:
    path = c.WORK / name
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def dump(outcomes: str, start: int, count: int) -> None:
    """One line per ask with these outcomes, for grading by hand."""
    want = outcomes.split(",")
    hit = [r for r in rows("results.jsonl") if r["outcome"] in want]
    print(len(hit), "rows")
    for r in hit[start : start + count]:
        print(f"{r['ask_id']} {r['who']} {r['intent']} {r['outcome']} | {r['question'][:60]} | "
              f"{str(r['why'])[:70]} | {r['answer'][:90]}".replace("\n", " "))


def chaos() -> None:
    """Per step: what people got while it was broken, and seconds to the first good answer."""
    res, acts = rows("results.jsonl"), rows("actions.jsonl")
    marks: dict[str, dict[str, float]] = {}
    for a in acts:
        if a["action"] in ("break", "repair", "end"):
            marks.setdefault(a["step"], {})[a["action"]] = a["at"]
    for step, m in marks.items():
        start, fixed, end = m.get("break"), m.get("repair"), m.get("end")
        if not (start and fixed and end):
            continue
        during = [r for r in res if start <= r["at"] + r["seconds"] <= fixed + 5]
        after = [r for r in res if r["at"] >= fixed]
        good = sorted(r["at"] + r["seconds"] - fixed for r in after if r["row_count"] and r["http"] == 200)
        seen = collections.Counter(f"{r['http']} {r['outcome']}" for r in during + [x for x in after if x["at"] < end])
        said = collections.Counter(r["answer"][:70] for r in during if not r["row_count"])
        print(step, "recovered_s", round(good[0]) if good else None, "saw", dict(seen))
        for text, n in said.most_common(2):
            print("    said", n, "x:", text)
    for a in acts:
        if a["action"] in ("kept", "held", "bad_file"):
            print({k: str(v)[:160] for k, v in a.items() if k != "at"})


def main() -> None:
    res, lane, acts = rows("results.jsonl"), rows("lane.jsonl"), rows("actions.jsonl")
    since = float(sys.argv[1]) if len(sys.argv) > 1 else 0
    until = float(sys.argv[2]) if len(sys.argv) > 2 else 1e12
    res = [r for r in res if since <= r["at"] < until]
    print("asks", len(res), dict(collections.Counter(r["outcome"] for r in res)))
    print("http", dict(collections.Counter(r["http"] for r in res)))
    secs = sorted(r["seconds"] for r in res)
    if secs:
        print("seconds median", statistics.median(secs), "p95", secs[int(0.95 * (len(secs) - 1))], "max", secs[-1])
    calls: collections.Counter[str] = collections.Counter()
    for x in lane:
        for a in x["asks"]:
            calls[a] += 1
    ids = {r["ask_id"]: r for r in res}
    per = [calls[a] for a in ids]
    single = [calls[a] for a, r in ids.items() if r["row_count"] == 1 and not r["asked"] and r["outcome"] == "right"]
    print("model calls per ask", dict(sorted(collections.Counter(per).items())))
    print("single-number right answers: calls", dict(sorted(collections.Counter(single).items())))
    print("lane status", dict(collections.Counter(x["status"] for x in lane)),
          "median call s", statistics.median([x["s"] for x in lane]) if lane else None)
    print("leaks", [(r["who"], r["ask_id"], r["leaks"][:2]) for r in res if r["leaks"]][:12])
    print("actions", dict(collections.Counter(a["action"] for a in acts)))


if __name__ == "__main__":
    if sys.argv[1:2] == ["chaos"]:
        chaos()
    elif sys.argv[1:2] == ["dump"]:
        dump(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
    else:
        main()
