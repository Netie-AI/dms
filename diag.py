"""Opus reads every DEV question that was not right and names the cause. DEV only; output stays on the NAS.
python diag.py <bird dir> <export dir> <out name> <arm,arm,...> <at once>"""
import collections, concurrent.futures as F, json, pathlib, sqlite3, sys, urllib.request as U
sys.path[:0] = ["/proof/scripts/verify", "/proof/scripts", "/proof"]
import bird_run as B
bird, exp, name, arms, n = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3], sys.argv[4].split(","), int(sys.argv[5])
out = exp / name; out.mkdir(parents=True, exist_ok=True)
items = {B.qid_of(it, i): it for i, it in enumerate(B.load_questions(bird / "mini_dev_sqlite.json"))}
rec = {a: {r["qid"]: r for r in B.load_records(exp / a)} for a in arms}
CAUSES = ["wrong_table_or_column", "wrong_join_or_fanout", "wrong_filter_value", "wrong_aggregation_or_grain", "output_columns_differ", "ordering_ties_or_limit", "null_or_type_handling", "misread_question", "refused_by_privacy_rule", "refused_by_figure_check", "refused_by_other_check", "asked_back_needlessly", "ran_out_of_time_or_error", "gold_is_questionable"]
def ask(prompt, tokens=6000):
    b = json.dumps({"model": "x", "max_tokens": tokens, "messages": [{"role": "user", "content": prompt}]}).encode()
    with U.urlopen(U.Request("http://127.0.0.1:8132/o56/diag/v1/chat/completions", b, {"Content-Type": "application/json"}), timeout=280) as r:
        return json.load(r)["choices"][0]["message"]["content"]
def ddl(it):
    con = sqlite3.connect(f"file:{B.locate_db(bird, B.db_id_of(it))}?mode=ro", uri=True)
    try: return "\n".join(r[0] for r in con.execute("select sql from sqlite_master where type='table' and sql is not null"))[:24000]
    finally: con.close()
def one(q):
    p = out / f"{q}.json"
    if p.exists(): return json.loads(p.read_text())
    it = items[q]; seen = {}
    for a in arms:
        r = rec[a].get(q); d = exp / a / "debug" / f"{q}.json"
        if r: seen[a] = {"grade_first": r["first"], "grade_final": r["final"], "tag": r["tag"], "debug": json.loads(d.read_text()) if d.exists() else None}
    prompt = f"""<task>
A data assistant answered a database question. It was graded by comparing its rows with those of a reference SQL. Find why it was not graded right. Work it out from the schema, not from a guess. Say so when the reference SQL itself is the doubtful one: the reference is sometimes wrong, and that is worth knowing.
</task>
<schema>\n{ddl(it)}\n</schema>
<question>\n{B.asked_text(it, evidence=True)}\n</question>
<reference_sql>\n{B.gold_sql_of(it)}\n</reference_sql>
<assistant_runs>\n{json.dumps(seen, default=str)[:30000]}\n</assistant_runs>
<answer_format>
One JSON object and nothing else:
{{"cause": one of {json.dumps(CAUSES)}, "sure": 0 to 1, "why": "at most 40 words, specific", "general_fix": "at most 40 words: what a general data assistant should be told, shown or checked so this KIND of mistake stops, on any customer's database. Never a rule for this question, database or word. Empty when nothing should change", "fix_kind": one of ["prompt", "context_shown_to_model", "tool", "check_in_code", "check_too_strict", "none"]}}
</answer_format>"""
    try:
        t = ask(prompt); d = json.loads(t[t.index("{"): t.rindex("}") + 1])
    except Exception as e: return {"qid": q, "error": type(e).__name__}
    d.update(qid=q, grades={a: s["grade_final"] for a, s in seen.items()}); p.write_text(json.dumps(d)); return d
bad = sorted({q for a in arms for q, r in rec[a].items() if r["split"] == "dev" and r["final"] != "correct" and r["tag"] != "pii"})
with F.ThreadPoolExecutor(n) as ex: got = list(ex.map(one, bad))
ok = [d for d in got if "cause" in d]
print("looked at", len(bad), "explained", len(ok)); print(collections.Counter(d["cause"] for d in ok).most_common()); print(collections.Counter(d["fix_kind"] for d in ok).most_common())
if ok:
    t = ask("""These are causes found one by one for questions a governed data assistant did not get right. Each has the grade per run.
Group them into at most 8 root causes and rank by how many questions a general fix would turn right without making any other answer wrong. For each: name, count, qids, the one general change to make, where (prompt, context shown, tool, check), what it could break, and how to test it on data that is not this benchmark. No rule may depend on words in a question or on one database. Never mention table names, column names or question text. End with what is not worth fixing and why.
""" + json.dumps(ok), 16000)
    (out / "SUMMARY.md").write_text(t); print(t)
