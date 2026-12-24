# ruff: noqa: E501
"""Where the seconds of an ask went: ``split.py <work dir> <since epoch> [until]``."""

from __future__ import annotations

import collections
import json
import statistics
import sys
from pathlib import Path


def rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def med(xs: list[float]) -> float:
    return round(statistics.median(xs), 1) if xs else 0.0


def union(spans: list[tuple[float, float]]) -> float:
    total, end = 0.0, 0.0
    for a, b in sorted(spans):
        total += max(0.0, b - max(a, end))
        end = max(end, b)
    return total


def main() -> None:
    work = Path(sys.argv[1])
    since = float(sys.argv[2])
    until = float(sys.argv[3]) if len(sys.argv) > 3 else 1e12  # under 10000: that many asks
    res = [r for r in rows(work / "results.jsonl") if since <= r["at"] < until]
    lane = [x for x in rows(work / "lane.jsonl") if x["at"] >= since - 5]
    if len(sys.argv) > 3 and until < 10000:
        res = [r for r in rows(work / "results.jsonl") if r["at"] >= since]
        res = sorted(res, key=lambda r: r["at"])[: int(until)]
        until = 1e12
    print("cross-person leaks", sum(bool(r["leaks"]) for r in res))
    for r in res:
        if r["outcome"] not in ("right", "right_after_asking", "no_answer"):
            print("check", r["outcome"], r["who"], r["intent"], str(r.get("why"))[:40])
    secs = sorted(r["seconds"] for r in res)
    print("asks", len(res), "median", med(secs), "p95", secs[int(0.95 * (len(secs) - 1))],
          dict(collections.Counter(r["outcome"] for r in res)))
    mine: dict[str, list[dict]] = collections.defaultdict(list)
    for x in lane:
        for a in x["asks"]:
            mine[a].append(x)
    seen = [r for r in res if mine.get(r["ask_id"])]
    wall, rest, ncalls, over, roles = [], [], [], 0, collections.defaultdict(list)
    for r in seen:
        calls = sorted(mine[r["ask_id"]], key=lambda x: x["at"])
        spans = [(x["at"], x["at"] + x["s"]) for x in calls]
        u = union(spans)
        over += sum(b - a for a, b in spans) > u + 1
        wall.append(u)
        rest.append(max(0.0, r["seconds"] - u))
        ncalls.append(len(calls))
        for x in calls:
            roles[(x["role"], x["status"])].append(x["s"])
    print("attributed", len(seen), "calls median", med(ncalls), "lane wall median", med(wall),
          "outside lane median", med(rest), "asks with overlapping calls", over)
    for key, v in sorted(roles.items(), key=lambda kv: -len(kv[1])):
        print(" role", key, "n", len(v), "median s", med(v))
    before, between, after = [], [], []
    for r in seen:
        calls = sorted(mine[r["ask_id"]], key=lambda x: x["at"])
        before.append(max(0.0, calls[0]["at"] - r["at"]))
        between.append(sum(max(0.0, b["at"] - a["at"] - a["s"]) for a, b in zip(calls, calls[1:], strict=False)))
        after.append(max(0.0, r["at"] + r["seconds"] - calls[-1]["at"] - calls[-1]["s"]))
    print("dms median s: before first call", med(before), "between calls", med(between), "after last call", med(after))
    ok = [x for x in lane if x["status"] == 200]
    print("all lane calls", len(lane), "ok", len(ok), "median ok s", med([x["s"] for x in ok]))
    steps: dict[str, list[float]] = collections.defaultdict(list)
    for r in seen:
        for x in mine[r["ask_id"]]:
            if x["status"] == 200:
                steps[x.get("step", "")[:60]].append(x["s"])
    for key, v in sorted(steps.items(), key=lambda kv: -len(kv[1]))[:8]:
        print(" step", len(v), "x", med(v), "s", key)
    seqs = collections.Counter(tuple(x.get("step", "")[:12] for x in sorted(mine[r["ask_id"]], key=lambda x: x["at"]))
                               for r in seen if r["outcome"].startswith("right"))
    for seq, n in seqs.most_common(4):
        print(" order", n, "x", ">".join(seq))
    print("no answer:")
    for r in res:
        if r["outcome"] == "no_answer":
            calls = sorted(mine.get(r["ask_id"], []), key=lambda x: x["at"])
            print(" ", r["seconds"], str(r.get("why"))[:40], "|", r["answer"][35:80], "|",
                  [(x["role"], x["status"], x["s"]) for x in calls][:6])


if __name__ == "__main__":
    main()
