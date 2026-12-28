"""BIRD Mini-Dev over the DMS HTTP API: all questions, resumable, with ask-back.

The 500 questions are split once by a hash of the question id: 200 DEV, 300
HELD OUT. Failure detail is written for DEV only. Held-out records carry an id,
a database, an outcome and a time. No record carries question text or gold SQL.

Each answer is saved as it arrives. A rerun never asks a saved question again.
A request that got no answer (transport failure) is not saved. Creating the
stop file, or a usage file at or above the limit, stops new questions.

When DMS asks back, a simulated client (a model) sees the question, the
evidence line and the options DMS showed. It never sees gold. The first answer
and the answer after the dialog are scored separately.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pickle
import shutil
import sqlite3
import sys
import threading
import time
import urllib.request
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "scripts", ROOT / "scripts" / "verify", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from bench.bird.corpus import (  # noqa: E402
    asked_text,
    db_id_of,
    gold_sql_of,
    load_questions,
)
from bench.bird.ex import calculate_ex, calculate_ex_normalised, result_tuples  # noqa: E402
from bench.bird.gold import execute_readonly, locate_db  # noqa: E402

SPLIT_SALT = "bird-minidev-500-split-v1"
DEV_N = 200
MAX_TURNS = 2
NO_ANSWER_LIMIT = 10
#: (status, body) for one POST.
Post = Callable[[str, dict[str, Any]], tuple[int, Any]]
Client = Callable[[str], str]


def qid_of(item: dict[str, Any], index: int) -> str:
    raw = item.get("question_id")
    return str(index if raw is None else raw)


def split_ids(ids: list[str]) -> set[str]:
    """The DEV ids: the first ``DEV_N`` by a fixed hash of the id."""
    ranked = sorted(ids, key=lambda q: hashlib.sha256(f"{SPLIT_SALT}:{q}".encode()).hexdigest())
    return set(ranked[:DEV_N])


def asked_back(env: dict[str, Any]) -> bool:
    return bool(offered(env))


def offered(env: dict[str, Any]) -> list[dict[str, str]]:
    """The choices this envelope shows the person. Empty when it asks nothing."""
    if not env.get("abstained"):
        return []
    clarify = env.get("clarify")
    if isinstance(clarify, dict) and clarify.get("readings"):
        return [
            {"kind": "reading", "id": str(r.get("id") or ""), "text": str(r.get("text") or "")}
            for r in clarify["readings"]
            if isinstance(r, dict)
        ]
    again = env.get("reconfirm")
    if isinstance(again, dict) and again.get("token") and again.get("suggested_question"):
        return [{"kind": "yes", "id": "", "text": str(again["suggested_question"])}]
    return []


def abstain_tag(env: dict[str, Any]) -> str:
    stamps = [str(a) for a in (env.get("assumptions") or []) if not str(a).startswith("source:")]
    tag = stamps[-1] if stamps else str(env.get("abstain_reason") or "abstained")
    return tag.split(":", 1)[0].split(" ", 1)[0]


def no_answer(status: int, env: Any) -> bool:
    """True when the model or the server never answered, or ran out of time.

    Such a question is not saved, so a rerun asks it again. It is never wrong
    or abstained.
    """
    if status != 200 or not isinstance(env, dict):
        return True
    if not env.get("abstained"):
        return False
    tag = abstain_tag(env)
    return tag == "OvCallError" or "timeout" in tag.lower() or "deadline" in tag.lower()


def grade(env: dict[str, Any], gold_rows: list[tuple[Any, ...]]) -> str:
    """``correct``, ``wrong`` or ``abstained``."""
    if env.get("abstained"):
        return "abstained"
    if env.get("truncated"):
        return "wrong"
    got = env.get("rows") or []
    if calculate_ex(result_tuples(got), gold_rows) == 1:
        return "correct"
    return "correct" if calculate_ex_normalised(got, gold_rows) == 1 else "wrong"


def client_prompt(question: str, env: dict[str, Any]) -> str:
    lines = [
        "You are a customer using a data assistant. You asked a question and it asked you",
        "something back. Reply as the customer, using only what is written here.",
        "",
        f"Your question and what you know about your data:\n{question}",
        "",
        f"The assistant said:\n{env.get('text') or env.get('answer') or ''}",
        "",
        "Choices shown:",
    ]
    lines += [f"{n}. {c['text']}" for n, c in enumerate(offered(env), start=1)]
    lines += [
        "",
        "Reply with one JSON object and nothing else:",
        '{"action": "pick", "option": <number>}  if a choice asks for what you meant',
        '{"action": "type", "text": "<one short sentence that says what you meant>"}',
        '{"action": "give_up"}  if you cannot tell',
    ]
    return "\n".join(lines)


def parse_reply(raw: str) -> dict[str, Any]:
    start, end = raw.find("{"), raw.rfind("}")
    try:
        data = json.loads(raw[start : end + 1]) if start >= 0 else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict) or data.get("action") not in {"pick", "type", "give_up"}:
        return {"action": "give_up"}
    return data


def follow(
    post: Post, env: dict[str, Any], reply: dict[str, Any], *, question: str, owner: dict[str, str]
) -> tuple[int, Any] | None:
    """Send the client's reply back to DMS. None when the reply sends nothing."""
    choices = offered(env)
    clarify = env.get("clarify") if isinstance(env.get("clarify"), dict) else {}
    if reply["action"] == "pick":
        number = reply.get("option")
        if not isinstance(number, int) or not 1 <= number <= len(choices):
            return None
        choice = choices[number - 1]
        if choice["kind"] == "yes":
            token = env["reconfirm"]["token"]
            return post("/v1/chat/ask/confirm", {"token": token, "yes": True})
        body = {"clarify_id": clarify.get("clarify_id") or clarify.get("id"), **owner}
        return post("/v1/chat/ask/clarify", {**body, "reading_id": choice["id"]})
    text = str(reply.get("text") or "").strip() if reply["action"] == "type" else ""
    if not text:
        return None
    return post("/v1/chat/ask", {"question": f"{question}\nClarification: {text}"[:2000], **owner})


def dialog(
    post: Post, client: Client, env: dict[str, Any], *, question: str, owner: dict[str, str]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Up to ``MAX_TURNS`` of ask-back. Returns the last envelope and the turns."""
    turns: list[dict[str, Any]] = []
    while asked_back(env) and len(turns) < MAX_TURNS:
        raw = client(client_prompt(question, env))
        if not raw:
            turns.append({"action": "none", "lost": True})
            break
        reply = parse_reply(raw)
        turn: dict[str, Any] = {
            "action": reply["action"],
            "shown": [c["text"] for c in offered(env)],
            "reply": reply,
        }
        turns.append(turn)
        sent = follow(post, env, reply, question=question, owner=owner)
        if sent is None:
            break
        status, body = sent
        turn["status"] = status
        if no_answer(status, body):
            turn["error"] = str(body)[:200]
            turn["lost"] = True
            break
        env = body
        turn["ran"] = not env.get("abstained")
    return env, turns


def debug_view(env: dict[str, Any]) -> dict[str, Any]:
    keys = ("abstained", "abstain_reason", "reason", "assumptions", "sql_used", "text", "badge")
    out = {k: env.get(k) for k in keys}
    out["rows"] = (env.get("rows") or [])[:5]
    out["row_count"] = len(env.get("rows") or [])
    out["clarify"] = env.get("clarify")
    again = env.get("reconfirm")
    if isinstance(again, dict):
        out["reconfirm"] = {k: v for k, v in again.items() if k != "token"}
    return out


def _save(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, default=str), encoding="utf-8")
    os.replace(tmp, path)


def run_one(
    item: dict[str, Any],
    *,
    qid: str,
    split: str,
    post: Post,
    client: Client | None,
    space_id: str,
    gold_rows: list[tuple[Any, ...]],
    out: Path,
) -> dict[str, Any] | None:
    """Ask, talk back, grade, save. None when there was no answer to save."""
    question = asked_text(item, evidence=True)
    owner = {"space_id": space_id, "session_id": f"ses_bird_{qid}"}
    started = time.perf_counter()
    status, env = post("/v1/chat/ask", {"question": question, **owner})
    elapsed = round((time.perf_counter() - started) * 1000.0, 1)
    if no_answer(status, env):
        return None
    first = grade(env, gold_rows)
    if first == "abstained" and asked_back(env):
        first = "asked_back"
    last, turns = env, []
    if client is not None and first == "asked_back":
        last, turns = dialog(post, client, env, question=question, owner=owner)
        if any(t.get("lost") for t in turns):
            return None
    record = {
        "qid": qid,
        "db_id": db_id_of(item),
        "split": split,
        "first": first,
        "final": grade(last, gold_rows),
        "tag": abstain_tag(env) if env.get("abstained") else None,
        "latency_ms": elapsed,
        "served_model": env.get("served_model"),
        "served_models": sorted({str(e.get("served_model")) for e in (env, last)}),
        "turns": [{k: t.get(k) for k in ("action", "status", "ran")} for t in turns],
    }
    if split == "dev":
        _save(
            out / "debug" / f"{qid}.json",
            {"first": debug_view(env), "last": debug_view(last), "turns": turns},
        )
    _save(out / "answers" / f"{qid}.json", record)
    return record


def stopped(stop_file: Path, usage_file: Path | None, usage_stop: float) -> bool:
    if stop_file.exists():
        return True
    if usage_file is None:
        return False
    try:
        return float(usage_file.read_text(encoding="utf-8").strip()) >= usage_stop
    except (OSError, ValueError):
        return False


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(pct * len(ordered)) - 1))]


def tally(records: list[dict[str, Any]]) -> dict[str, Any]:
    first = [r["first"] for r in records]
    final = [r["final"] for r in records]
    turns = [t for r in records for t in r.get("turns") or []]
    models: dict[str, int] = {}
    for r in records:
        key = str(r.get("served_model"))
        models[key] = models.get(key, 0) + 1
    return {
        "n": len(records),
        **{k: first.count(k) for k in ("correct", "wrong", "asked_back", "abstained")},
        "after": {k: final.count(k) for k in ("correct", "wrong", "abstained")},
        "options_picked": sum(1 for t in turns if t.get("action") == "pick"),
        "options_ran": sum(1 for t in turns if t.get("action") == "pick" and t.get("ran")),
        "p50_s": round((percentile([r["latency_ms"] for r in records], 0.5) or 0) / 1000.0, 1),
        "served_model": models,
    }


def report(records: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"all": tally(records), "split": {}, "db": {}}
    for split in ("dev", "heldout"):
        out["split"][split] = tally([r for r in records if r["split"] == split])
    for db in sorted({r["db_id"] for r in records}):
        out["db"][db] = tally([r for r in records if r["db_id"] == db])
    # DEV ids only: held-out ids are not listed for reading.
    out["dev_not_correct"] = {
        r["qid"]: [r["first"], r["final"], r["tag"]]
        for r in records
        if r["split"] == "dev" and r["final"] != "correct"
    }
    return out


def load_records(out: Path) -> list[dict[str, Any]]:
    return [
        json.loads(p.read_text(encoding="utf-8")) for p in sorted((out / "answers").glob("*.json"))
    ]


def chat_client(base: str, model: str) -> Client:
    def ask(prompt: str) -> str:
        payload = json.dumps(
            {"model": model, "messages": [{"role": "user", "content": prompt}]}
        ).encode()
        req = urllib.request.Request(
            base.rstrip("/") + "/chat/completions",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:  # noqa: S310
                body = json.loads(resp.read())
            return str(body["choices"][0]["message"]["content"])
        except Exception:  # noqa: BLE001 - a silent client gives up
            return ""

    return ask


def gold_copy(source: Path, target: Path) -> Path:
    """A copy of the database with its declared keys indexed, for gold SQL only.

    Some gold statements scan a child table once per parent row and never end.
    Indexes change the plan and not the rows. DMS still queries the original.
    """
    if target.is_file():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + f".{uuid.uuid4().hex[:6]}")
    shutil.copyfile(source, tmp)
    con = sqlite3.connect(tmp)
    try:
        tables = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
        n = 0
        for table in tables:
            quoted = table.replace('"', '""')
            for fk in con.execute(f'pragma foreign_key_list("{quoted}")').fetchall():
                column = str(fk[3]).replace('"', '""')
                n += 1
                con.execute(f'create index if not exists bird_gold_{n} on "{quoted}"("{column}")')
        con.execute("analyze")
        con.commit()
    finally:
        con.close()
    os.replace(tmp, target)
    return target


def gold_rows_of(
    db: Path, sql: str, saved: Path, limit_s: float
) -> tuple[list[tuple[Any, ...]] | None, str | None]:
    """Gold rows, computed once and reused on every rerun.

    Some gold statements run for hours. Past ``limit_s`` the question is left
    unscored and listed as missing.
    """
    if saved.is_file():
        with saved.open("rb") as handle:
            return pickle.load(handle), None
    rows, err = execute_readonly(db, sql, limit_s)
    if rows is not None:
        saved.parent.mkdir(parents=True, exist_ok=True)
        tmp = saved.with_name(saved.name + f".{uuid.uuid4().hex[:6]}")
        tmp.write_bytes(pickle.dumps(rows))
        os.replace(tmp, saved)
    return rows, err


def connect_space(post: Post, db_id: str, sqlite_file: Path, tag: str) -> str:
    status, body = post("/v1/spaces", {"name": f"bird_{db_id}_{tag}"})
    if status != 201:
        raise RuntimeError(f"space create failed for {db_id}: {status}")
    space_id = str(body["space"]["id"])
    status, body = post(
        f"/v1/spaces/{space_id}/inplace-sources",
        {
            "source_id": f"src_{db_id}",
            "alias": db_id,
            "name": f"BIRD {db_id}",
            "kind": "sqlite",
            "database": str(sqlite_file.resolve()),
            "verify_connection": True,
        },
    )
    if status != 201:
        raise RuntimeError(f"sqlite connect failed for {db_id}: {status} {str(body)[:200]}")
    return space_id


def connected(
    post: Post, wanted: dict[str, Path], keep: Path | None, tag: str, *, get: Post | None = None
) -> dict[str, str]:
    """A Space per database. One that ``keep`` names and DMS still has is used again.

    ``keep`` stands beside the warehouse it speaks of, so a copy of that folder
    is a DMS with every database connected already.
    """
    kept: dict[str, dict[str, str]] = {}
    if keep is not None and keep.is_file():
        kept = json.loads(keep.read_text(encoding="utf-8"))
    there: set[str] = set()
    if kept and get is not None:
        status, body = get("/v1/spaces", {})
        if status != 200:
            raise RuntimeError(f"cannot see which spaces are there: {status}")
        rows = body if isinstance(body, list) else body.get("spaces") or body.get("items") or []
        there = {str(r["id"]) for r in rows}
    spaces: dict[str, str] = {}
    for db, path in wanted.items():
        have = kept.get(db)
        if have and have["file"] == str(path.resolve()) and have["space"] in there:
            spaces[db] = have["space"]
            continue
        spaces[db] = connect_space(post, db, path, tag)
        kept[db] = {"file": str(path.resolve()), "space": spaces[db]}
        if keep is not None:
            tmp = keep.with_name(keep.name + ".new")
            tmp.write_text(json.dumps(kept, indent=1), encoding="utf-8")
            os.replace(tmp, keep)
    return spaces


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--api-base", required=True)
    ap.add_argument("--bird-dir", required=True, help="mini_dev_sqlite.json + dev_databases/")
    ap.add_argument("--out", required=True)
    ap.add_argument("--split", choices=("dev", "heldout", "all"), default="all")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--client-base", help="turns the ask-back loop on")
    ap.add_argument("--client-model", default="haiku")
    ap.add_argument("--gold-cache", help="indexed copies of the databases, for gold only")
    ap.add_argument("--gold-limit-s", type=float, default=300.0)
    ap.add_argument("--spaces-file", help="keeps which Space has which database, for the next run")
    ap.add_argument("--connect-only", action="store_true", help="connect every database and stop")
    ap.add_argument("--usage-file")
    ap.add_argument("--usage-stop", type=float, default=0.91)
    args = ap.parse_args(argv)

    from e2e_api_proof import HttpApiClient

    api = HttpApiClient(args.api_base, timeout=600.0)

    def post(path: str, body: dict[str, Any]) -> tuple[int, Any]:
        try:
            return api.request("POST", path, json_body=body)
        except Exception as exc:  # noqa: BLE001 - counted as no answer
            return 0, type(exc).__name__

    def get(path: str, _body: dict[str, Any]) -> tuple[int, Any]:
        return api.request("GET", path)

    bird = Path(args.bird_dir)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    questions = load_questions(bird / "mini_dev_sqlite.json")
    by_id = {qid_of(q, i): q for i, q in enumerate(questions)}
    dev = split_ids(list(by_id))
    wanted = [q for q in by_id if args.split == "all" or (q in dev) == (args.split == "dev")]
    if args.limit:
        wanted = wanted[: args.limit]
    todo = [q for q in wanted if not (out / "answers" / f"{q}.json").exists()]
    client = chat_client(args.client_base, args.client_model) if args.client_base else None
    stop_file = out / "STOP"
    usage = Path(args.usage_file) if args.usage_file else None

    db_root = bird / "dev_databases"
    tag = uuid.uuid4().hex[:8]
    need = sorted({db_id_of(by_id[q]) for q in (by_id if args.connect_only else todo)})
    keep = Path(args.spaces_file) if args.spaces_file else None
    began = time.monotonic()
    spaces = connected(post, {db: locate_db(db_root, db) for db in need}, keep, tag, get=get)
    print(f"{len(spaces)} databases ready in {time.monotonic() - began:.1f} s", flush=True)
    if args.connect_only:
        return 0
    gold_dbs = {db: locate_db(db_root, db) for db in spaces}
    if args.gold_cache:
        cache = Path(args.gold_cache)
        gold_dbs = {db: gold_copy(p, cache / p.name) for db, p in gold_dbs.items()}
    print(f"wanted {len(wanted)} saved {len(wanted) - len(todo)} to ask {len(todo)}", flush=True)

    lock = threading.Lock()
    missed = {"run": 0, "total": 0}
    halt = threading.Event()

    def one(qid: str) -> None:
        if halt.is_set() or stopped(stop_file, usage, args.usage_stop):
            halt.set()
            return
        item = by_id[qid]
        db = db_id_of(item)
        sql = gold_sql_of(item)
        digest = hashlib.sha256(f"{qid}\n{sql}".encode()).hexdigest()[:16]
        saved = out.parent / "goldrows" / f"{digest}.pickle"
        gold_rows, err = gold_rows_of(gold_dbs[db], sql, saved, args.gold_limit_s)
        if err or gold_rows is None:
            print(f"{qid} gold_error {err}", flush=True)
            return
        record = run_one(
            item,
            qid=qid,
            split="dev" if qid in dev else "heldout",
            post=post,
            client=client,
            space_id=spaces[db],
            gold_rows=gold_rows,
            out=out,
        )
        with lock:
            if record is None:
                missed["run"] += 1
                missed["total"] += 1
                print(f"{qid} no_answer", flush=True)
                if missed["run"] >= NO_ANSWER_LIMIT:
                    halt.set()
                return
            missed["run"] = 0
            print(f"{qid} {db} {record['first']} {record['final']}", flush=True)

    with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
        list(pool.map(one, todo))

    records = [r for r in load_records(out) if r["qid"] in set(wanted)]
    result = report(records)
    result["no_answer"] = missed["total"]
    result["stopped_early"] = halt.is_set()
    result["missing"] = len(wanted) - len(records)
    _save(out / "report.json", result)
    print(json.dumps(result["all"]), flush=True)
    return 0 if result["missing"] == 0 else 3


if __name__ == "__main__":
    raise SystemExit(main())
