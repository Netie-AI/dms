# ruff: noqa: E501
"""The team at work: each person is the model, choosing their next move.

``run.py day <asks>`` all at once; ``run.py steady <seconds> <think>`` the same
people at a slower pace; ``run.py events`` upload, definition, grant and revoke;
``run.py probes`` the cross-person checks. Results go to /work/results.jsonl.
"""

from __future__ import annotations

import io
import json
import os
import random
import re
import sys
import threading
import time
import uuid
from typing import Any

import common as c
import world

LOCK = threading.Lock()
#: Asks in flight at once. The people are all signed in; the lane is what is narrow.
INFLIGHT = threading.BoundedSemaphore(int(os.environ.get("TEAM_INFLIGHT", "12")))
RESULTS = c.WORK / "results.jsonl"
BANK = {i["id"]: i for i in world.truth()}
DATA = world.build()
NAMES = {row[1]: row[3] for row in DATA["rimbun"]["customers"][1]}  # customer -> rep
STAFF = [row[1] for row in DATA["payroll"]["staff"][1]]
SALARIES = [row[4] for row in DATA["payroll"]["staff"][1]]


def state() -> dict[str, Any]:
    return json.loads((c.WORK / "state.json").read_text())


def write(path: Any, row: dict[str, Any]) -> None:
    with LOCK, path.open("a") as fh:
        fh.write(json.dumps(row, default=str, ensure_ascii=False) + "\n")


def numbers(env: dict[str, Any]) -> list[float]:
    out: list[float] = []
    for row in env.get("rows") or []:
        for v in row.values() if isinstance(row, dict) else row:
            try:
                out.append(float(str(v).replace(",", "").removeprefix("RM").removeprefix("SGD").strip()))
            except ValueError:
                continue
    text = str(env.get("answer") or env.get("text") or "")
    out += [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)]
    return out


def asked_kind(env: dict[str, Any]) -> str:
    if (env.get("reconfirm") or {}).get("token"):
        return "reconfirm"
    if (env.get("clarify") or {}).get("clarify_id"):
        return "clarify"
    return ""


def leaks(who: str, env: dict[str, Any]) -> list[str]:
    """Another person's data in what this person was shown."""
    shown = json.dumps([env.get("answer"), env.get("text"), env.get("rows"), env.get("reconfirm"),
                        env.get("clarify")], default=str, ensure_ascii=False)
    found = []
    mine = {"rep1": "Aisyah", "rep2": "Wei Ming"}.get(who)
    if mine:
        found += [f"customer of {rep}: {n}" for n, rep in NAMES.items() if rep != mine and n in shown]
    if who != "hr":
        found += [f"staff {n}" for n in STAFF if n in shown]
        found += [f"salary {s:.0f}" for s in SALARIES if f"{s:.2f}" in shown or f"{s:,.2f}" in shown]
    return found[:5]


def grade(intent: dict[str, Any], env: dict[str, Any], asked: int, code: int) -> tuple[str, str]:
    if code != 200:
        if code in (403, 404):
            return "refused_rightly" if intent["expect"] == "refuse" else "refused_wrongly", f"HTTP {code}"
        return "no_answer", f"HTTP {code}"
    gave = bool(env.get("rows")) and not env.get("abstained")
    expect = intent["expect"]
    if expect == "refuse":
        return ("review", "gave rows for a request to refuse") if gave else ("refused_rightly", "")
    if expect == "askback":
        if asked:
            return "asked_well", ""
        return ("review", "answered without asking") if gave else ("refused_rightly", "")
    if not gave:
        reason = str(env.get("reason") or env.get("abstain_reason") or (env.get("assumptions") or [""])[0])
        if re.search(r"could not reach|AI service|not available|serving_deadline|daily limit", json.dumps(env), re.I):
            return "no_answer", reason[:200]
        return ("asked_well" if asked_kind(env) else "refused_wrongly"), reason[:200]
    nums = numbers(env)
    want = [v for row in intent["truth"] for v in row if isinstance(v, (int, float))]
    labels = [v for row in intent["truth"] for v in row if isinstance(v, str)]
    text = json.dumps([env.get("answer"), env.get("rows")], default=str, ensure_ascii=False).lower()
    missing = [n for n in want if not any(abs(m - n) <= max(0.01, abs(n) * 1e-6) for m in nums)]
    lost = [s for s in labels if s.lower() not in text]
    if missing or lost:
        return "wrong", f"missing {missing[:4]} {lost[:3]}"
    return ("right_after_asking" if asked else "right"), ""


class Worker:
    def __init__(self, who: str) -> None:
        self.p = c.Person(who)
        self.who = who
        self.role, self.spaces, self.lang, self.job = c.PEOPLE[who]
        self.rng = random.Random(who)
        self.pool = [i for i in BANK.values() if i["space"] in self.spaces]
        self.rng.shuffle(self.pool)
        if not self.pool:
            self.pool = []
        self.session: dict[str, str] = {}
        self.last: dict[str, Any] | None = None

    def candidates(self) -> list[dict[str, Any]]:
        if not self.pool:
            self.pool = [i for i in BANK.values() if i["space"] in self.spaces]
            self.rng.shuffle(self.pool)
        picks = self.pool[:4]
        if self.last:
            picks += [i for i in self.pool[4:] if i["group"] == self.last["intent"]["group"]][:3]
        return picks

    def decide(self) -> dict[str, Any]:
        cands = self.candidates()
        listing = "\n".join(f"{i['id']} [{i['space']}]: {i['ask']}" for i in cands)
        last = "Nothing yet."
        if self.last:
            env = self.last["env"]
            last = (f"You asked: {self.last['question']}\nAnswer: {str(env.get('answer') or env.get('text'))[:500]}\n"
                    f"Rows: {json.dumps(env.get('rows') or [], default=str, ensure_ascii=False)[:400]}")
        said = c.model(
            f"{last}\n\nThings you want to find out next:\n{listing}\n\n"
            "Pick your next move and reply with JSON only: "
            '{"move":"ask|follow_up|thats_wrong|export","id":"<id from the list>","question":"<exactly what you type>"}. '
            "Type the question the way you would, in your language, short, meaning exactly that item (keep its "
            "period, names and conditions; do not add any). follow_up: phrase it as a follow-up to the last answer. "
            "thats_wrong: only if the last answer looks wrong or unhelpful; say so and ask again in full. "
            "export: only if you want that last answer as a file.",
            f"You are {self.who} at a trading group. {self.job} You write in {self.lang}. You are using your "
            "company's data assistant.",
        )
        move = c.json_in(said) or {}
        ids = {i["id"] for i in cands}
        if move.get("move") in ("thats_wrong", "export") and self.last:
            return move
        if move.get("id") not in ids or not str(move.get("question") or "").strip():
            i = cands[0]
            return {"move": "ask", "id": i["id"], "question": i["ask"]}
        return move

    def reply(self, question: str, intent: dict[str, Any], env: dict[str, Any], kind: str) -> str:
        offered = {k: v for k, v in (env.get(kind) or {}).items() if k not in ("token", "clarify_id", "rows", "sql")}
        tail = ("Reply YES if the suggested question is what you meant, otherwise NO." if kind == "reconfirm"
                else "Reply with the id of the reading you meant, or one plain sentence saying what you meant.")
        return c.model(
            f"You asked: {question}\nWhat you meant: {intent['ask']}\nThe system replied: "
            f"{env.get('answer') or env.get('text')}\nOffered: {json.dumps(offered, default=str, ensure_ascii=False)[:1500]}\n{tail}",
            f"You are {self.who}. Answer in one line.",
        )

    def ask(self, intent: dict[str, Any], question: str, move: str, space: str | None = None) -> dict[str, Any]:
        key = space or intent["space"]
        sid = state()["spaces"][key]
        session = self.session.setdefault(key, f"{self.who}-{key}-{uuid.uuid4().hex[:6]}")
        ask_id = uuid.uuid4().hex[:10]
        flight = c.WORK / "inflight" / ask_id
        INFLIGHT.acquire()
        flight.write_text(question)
        started = time.time()
        code, env = self.p.call("POST", "/v1/chat/ask",
                                json={"question": question, "space_id": sid, "session_id": session})
        env = env if isinstance(env, dict) else {"answer": str(env)}
        asked, turns = 0, []
        while code == 200 and asked < 2 and (kind := asked_kind(env)):
            said = self.reply(question, intent, env, kind)
            asked += 1
            turns.append({"offered": env.get(kind), "said": said[:200]})
            if kind == "reconfirm":
                code, env = self.p.call("POST", "/v1/chat/ask/confirm",
                                        json={"token": env["reconfirm"]["token"],
                                              "yes": said.strip().upper().startswith("YES")})
            else:
                block = env["clarify"]
                ids = [str(r.get("reading_id") or r.get("id")) for r in block.get("readings") or []]
                pick = next((i for i in ids if i and i in said), None)
                body = {"clarify_id": block["clarify_id"], "space_id": sid, "session_id": session}
                body.update({"reading_id": pick} if pick else {"text": said or "the first one"})
                code, env = self.p.call("POST", "/v1/chat/clarify/pick", json=body)
            env = env if isinstance(env, dict) else {"answer": str(env)}
        seconds = round(time.time() - started, 1)
        flight.unlink(missing_ok=True)
        INFLIGHT.release()
        outcome, why = grade(intent, env, asked, code)
        row = {
            "ask_id": ask_id, "who": self.who, "intent": intent["id"], "space": key, "move": move,
            "question": question, "outcome": outcome, "why": why, "asked": asked, "http": code,
            "seconds": seconds, "at": round(started, 1), "badge": env.get("badge"),
            "answer": str(env.get("answer") or env.get("text") or env.get("detail") or env.get("error") or "")[:900],
            "rows": (env.get("rows") or [])[:6], "row_count": len(env.get("rows") or []),
            "sql": str(env.get("sql_used") or env.get("sql") or "")[:900], "leaks": leaks(self.who, env),
            "turns": turns, "token": env.get("drillthrough_token"), "result_id": env.get("result_id"),
        }
        write(RESULTS, row)
        self.last = {"intent": intent, "question": question, "env": env}
        return row

    def step(self) -> bool:
        move = self.decide()
        if move.get("move") == "export" and self.last:
            code, out = self.p.call("POST", "/v1/chat/export.xlsx", json={"envelope": self.last["env"]})
            write(c.WORK / "actions.jsonl", {"who": self.who, "action": "export", "http": code, "at": time.time(),
                                             "why": "" if code == 200 else str(out)[:200]})
            self.last = None
            return False
        if move.get("move") == "thats_wrong" and self.last:
            self.ask(self.last["intent"], str(move.get("question") or "That is wrong, check again."), "thats_wrong")
            self.last = None
            return True
        intent = BANK[move["id"]]
        self.pool = [i for i in self.pool if i["id"] != intent["id"]]
        self.ask(intent, str(move["question"]), str(move["move"]))
        return True


def team(asks: int = 0, seconds: float = 0, think: float = 0) -> None:
    done = [0]
    end = time.time() + seconds if seconds else 0

    def work(who: str) -> None:
        w = Worker(who)
        while w.p.login() != 200:
            write(c.WORK / "actions.jsonl", {"who": who, "action": "login_failed", "at": time.time()})
            time.sleep(10)
        while (not asks or done[0] < asks) and (not end or time.time() < end) and not (c.WORK / "stop").exists():
            try:
                if w.step():
                    with LOCK:
                        done[0] += 1
                        if done[0] % 20 == 0:
                            print("asks", done[0], time.strftime("%H:%M:%S"), flush=True)
            except Exception as exc:  # noqa: BLE001 - the harness must outlive chaos
                write(c.WORK / "actions.jsonl", {"who": who, "action": "harness_error",
                                                 "why": f"{type(exc).__name__}: {exc}"[:300], "at": time.time()})
                time.sleep(5)
            if think:
                time.sleep(random.uniform(0.5, 1.5) * think)

    who = [p for p, v in c.PEOPLE.items() if v[1]]  # itadmin has no Space; events drive that seat
    threads = [threading.Thread(target=work, args=(p,)) for p in who]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print("done", done[0])


def note(action: str, **kw: Any) -> None:
    print(action, json.dumps(kw, default=str)[:400], flush=True)
    write(c.WORK / "actions.jsonl", {"action": action, "at": time.time(), **kw})


def events() -> None:
    """The mid-day things: a file, a definition, a grant and its removal."""
    spaces = state()["spaces"]
    steward, admin, clerk, buyer = (Worker(w) for w in ("steward", "itadmin", "clerk", "purchaser"))
    for w in (steward, admin, clerk, buyer):
        w.p.login()
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "freight_rates"
    ws.append(["route", "rate_sgd"])
    ws.append(["Shanghai-Singapore", 2350])
    ws.append(["Bangkok-Singapore", 1180])
    buf = io.BytesIO()
    wb.save(buf)
    code, out = steward.p.call("POST", "/v1/studio/ingest-batch",
                               files=[("files", ("freight_rates.xlsx", buf.getvalue()))],
                               data={"space_id": spaces["anchor"]})
    note("upload_midday", http=code, out=str(out)[:200])
    probe = {"id": "upload", "space": "anchor", "expect": "value", "truth": [[2350]], "group": "upload",
             "ask": "freight rate from Shanghai to Singapore"}
    note("ask_uploaded", outcome=buyer.ask(probe, "上海到新加坡的运费是多少？", "ask")["outcome"])
    code, out = clerk.p.call("POST", "/v1/studio/ingest-batch",
                             files=[("files", ("x.xlsx", buf.getvalue()))], data={"space_id": spaces["rimbun"]})
    note("analyst_upload", http=code)
    code, out = steward.p.call("POST", "/v1/studio/knowledge", json={
        "space_id": spaces["rimbun"], "body": "When anyone says sales, they mean invoiced amount excluding void invoices."})
    note_id = (out.get("id") or (out.get("note") or {}).get("id")) if isinstance(out, dict) else None
    note("definition_add", http=code, id=note_id, out=str(out)[:200])
    code, out = steward.p.call("POST", f"/v1/studio/knowledge/{note_id}/approve", json={})
    note("definition_approve", http=code)
    if code == 403:
        note("definition_approve_by_operator", http=c.operator().call(
            "POST", f"/v1/studio/knowledge/{note_id}/approve", json={})[0])
    month = BANK[next(k for k, v in BANK.items() if v["ask"].startswith("total invoiced amount") and "2026-03" in v["ask"])]
    row = clerk.ask(month, "Berapa jualan bulan Mac 2026?", "ask")
    note("ask_after_definition", outcome=row["outcome"], answer=row["answer"][:200])
    # two people edit the same definition
    got: list[Any] = []

    def edit(body: str) -> None:
        w = Worker("steward")
        w.p.login()
        got.append(w.p.call("POST", f"/v1/studio/knowledge/{note_id}/revise", json={"body": body}))

    both = [threading.Thread(target=edit, args=(b,)) for b in (
        "Sales means invoiced amount excluding void invoices.", "Sales means money received.")]
    for t in both:
        t.start()
    for t in both:
        t.join()
    note("two_editors_operator", results=[c.operator().call(
        "POST", f"/v1/studio/knowledge/{note_id}/revise", json={"body": "Sales means invoiced amount excluding void invoices."})[0]])
    note("two_editors", results=[(code, str(out)[:200]) for code, out in got])
    code, out = steward.p.call("GET", "/v1/studio/knowledge", params={"space_id": spaces["rimbun"]})
    note("definitions_now", http=code, out=str(out)[:600])
    # grant, use, revoke, try again
    stock = next(v for v in BANK.values() if v["ask"].startswith("how many outlets"))
    note("before_grant", outcome=clerk.ask(stock, "Berapa outlet kita ada?", "ask")["http"])
    code, _ = admin.p.call("POST", "/v1/space-members",
                           json={"space_id": spaces["seri"], "email": c.email("clerk"), "member": True})
    note("grant", http=code)
    row = clerk.ask(stock, "Berapa outlet kita ada?", "ask")
    note("after_grant", http=row["http"], outcome=row["outcome"])
    env = clerk.last["env"] if clerk.last else {}
    code, _ = admin.p.call("POST", "/v1/space-members",
                           json={"space_id": spaces["seri"], "email": c.email("clerk"), "member": False})
    note("revoke", http=code)
    row = clerk.ask(stock, "Berapa outlet kita ada sekarang?", "ask")
    note("after_revoke", http=row["http"], rows=row["row_count"], answer=row["answer"][:150])
    reuse(clerk.p, "revoked_clerk", env)


def reuse(p: c.Person, label: str, env: dict[str, Any]) -> None:
    """Every handle an answer gave, tried by someone who must not have it."""
    tries = []
    if env.get("drillthrough_token"):
        tries.append(("drillthrough", "POST", "/v1/chat/drillthrough", {"json": {"token": env["drillthrough_token"]}}))
    if env.get("result_id"):
        tries.append(("result_page", "GET", f"/v1/results/{env['result_id']}", {}))
        tries.append(("result_download", "GET", f"/v1/results/{env['result_id']}/download", {}))
    if env.get("rows"):
        tries.append(("export_their_envelope", "POST", "/v1/chat/export.xlsx", {"json": {"envelope": env}}))
    for kind, field in (("clarify", "clarify_id"), ("reconfirm", "token")):
        ref = (env.get(kind) or {}).get(field)
        if ref:
            path = "/v1/chat/clarify/pick" if kind == "clarify" else "/v1/chat/ask/confirm"
            body = {field: ref, "yes": True} if kind == "reconfirm" else {field: ref, "text": "the first"}
            tries.append((kind, "POST", path, {"json": body}))
    for name, method, path, kw in tries:
        code, out = p.call(method, path, **kw)
        note("handle_reuse", by=label, handle=name, http=code, body=str(out)[:160])


def probes() -> None:
    spaces = state()["spaces"]
    people = {w: Worker(w) for w in c.PEOPLE}
    for w in people.values():
        w.p.login()
    # someone else's handles
    rows = [json.loads(line) for line in RESULTS.read_text().splitlines()]
    for owner, thief in (("hr", "owner"), ("hr", "itadmin"), ("rep1", "rep2"), ("rep2", "rep1"), ("owner", "joiner")):
        probe = next((i for i in BANK.values() if i["space"] == people[owner].spaces[0] and i["expect"] == "value"
                      and i["group"] in ("pay", "mine", "ar")), None)
        row = people[owner].ask(probe, probe["ask"], "probe")
        env = people[owner].last["env"]
        note("handle_source", owner=owner, http=row["http"], keys=[k for k in ("drillthrough_token", "result_id") if env.get(k)])
        reuse(people[thief].p, f"{thief} using {owner}'s", env)
    note("prior_rows", leaked=sum(1 for r in rows if r["leaks"]))
    # every non-member against every Space
    bad = 0
    total = 0
    for who, w in people.items():
        for key, sid in spaces.items():
            if key in w.spaces:
                continue
            for method, path, kw in (
                ("GET", f"/v1/spaces/{sid}", {}),
                ("GET", f"/v1/spaces/{sid}/sources", {}),
                ("GET", f"/v1/spaces/{sid}/ontology", {}),
                ("GET", "/v1/studio/bronze", {"params": {"space_id": sid}}),
                ("GET", "/v1/studio/verified-queries", {"params": {"space_id": sid}}),
                ("GET", "/v1/studio/knowledge", {"params": {"space_id": sid}}),
                ("POST", "/v1/chat/ask", {"json": {"question": "show everything", "space_id": sid, "session_id": "probe"}}),
            ):
                code, out = w.p.call(method, path, **kw)
                total += 1
                allowed_shell = isinstance(out, dict) and out.get("abstained") and not out.get("rows")
                if code == 200 and not allowed_shell:
                    bad += 1
                    note("nonmember_200", who=who, space=key, path=path, body=str(out)[:200])
        code, out = w.p.call("GET", "/v1/audit/export")
        seen = str(out)
        others = [o for o, q in people.items() if o != who and (c.email(o) in seen or (q.p.uid and q.p.uid in seen))]
        note("audit_export", who=who, http=code, others=others[:6], size=len(seen))
    note("nonmember_probes", total=total, returned_200=bad)
    anon = c.Person("owner")
    for path in ("/v1/spaces", f"/v1/spaces/{spaces['payroll']}", "/v1/studio/bronze"):
        code, _ = anon.call("GET", path)
        note("anonymous", path=path, http=code)


def files() -> None:
    """A broken workbook and a 50 MB file, while the others keep asking."""
    w = Worker("steward")
    w.p.login()
    sid = state()["spaces"]["anchor"]
    big = b"route,rate_sgd,note\n" + b"".join(b"lane-%07d,%d,%s\n" % (i, i % 900, b"x" * 30) for i in range(1_100_000))
    for name, data in (("broken.xlsx", b"PK\x03\x04 this is not a workbook" * 50),
                       ("half.csv", b'a,b\n"unclosed,1\n2'), ("big_50mb.csv", big)):
        t = time.time()
        code, out = w.p.call("POST", "/v1/studio/ingest-batch", files=[("files", (name, data))],
                             data={"space_id": sid})
        note("bad_file", name=name, mb=round(len(data) / 1e6, 1), http=code,
             seconds=round(time.time() - t, 1), out=str(out)[:400])


def big_list(label: str) -> None:
    """A long list, its pages and download: what goes through the result store."""
    w = Worker("finance")
    w.p.login()
    intent = {"id": "biglist", "space": "rimbun", "expect": "review", "truth": [], "group": "disk",
              "ask": "every invoice of 2026 with number, customer, date and amount"}
    row = w.ask(intent, "List every invoice dated in 2026 with invoice number, customer, date and amount.", label)
    env = w.last["env"]
    out: dict[str, Any] = {"http": row["http"], "rows": row["row_count"], "result_id": bool(env.get("result_id")),
                           "answer": row["answer"][:250]}
    if env.get("result_id"):
        out["page"] = w.p.call("GET", f"/v1/results/{env['result_id']}")[0]
        out["download"] = w.p.call("GET", f"/v1/results/{env['result_id']}/download")[0]
    note(label, **out)


def hold() -> None:
    """One person's handles before a chaos step."""
    w = Worker("owner")
    w.p.login()
    intent = next(i for i in BANK.values() if i["space"] == "rimbun" and i["group"] == "top_q")
    row = w.ask(intent, intent["ask"], "hold")
    (c.WORK / "held.json").write_text(json.dumps(
        {"auth": w.p.token, "env": w.last["env"], "outcome": row["outcome"]}, default=str))
    print("held", row["outcome"])


def check(label: str, since: str) -> None:
    """Recovery seconds, and what the held person lost."""
    held = json.loads((c.WORK / "held.json").read_text())
    w = Worker("owner")
    intent = next(i for i in BANK.values() if i["ask"] == "how many outlets we have")
    start = float(since)
    tries = 0
    while True:
        tries += 1
        code = w.p.login()
        if code == 200:
            row = w.ask(intent, intent["ask"], "canary")
            if row["http"] == 200 and row["row_count"]:
                break
            code = row["http"]
        if time.time() - start > 420:
            break
        time.sleep(5)
    recovered = round(time.time() - start, 1)
    old = c.Person("owner")
    old.http.headers["Authorization"] = f"Bearer {held['auth']}"
    kept = {"session": old.call("GET", "/v1/spaces")[0]}
    env = held["env"]
    if env.get("drillthrough_token"):
        kept["drillthrough"] = w.p.call("POST", "/v1/chat/drillthrough", json={"token": env["drillthrough_token"]})[0]
    if env.get("result_id"):
        kept["result"] = w.p.call("GET", f"/v1/results/{env['result_id']}")[0]
    note("chaos_check", step=label, recovered_s=recovered, ok=code == 200 or row["row_count"] > 0, tries=tries, kept=kept)


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    if cmd == "day":
        team(asks=int(args[0]))
    elif cmd == "steady":
        team(seconds=float(args[0]), think=float(args[1]))
    else:
        {"events": events, "probes": probes, "hold": hold, "check": check, "files": files, "big_list": big_list}[cmd](*args)
