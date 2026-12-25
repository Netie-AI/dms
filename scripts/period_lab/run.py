"""30 questions of the six-company set, before and after. No question text is printed."""
import json, os, sys, time
sys.path.insert(0, "/after/scripts/verify")
import onto_lab_live as live

PICK = {"warehouse": [0, 1, 7, 9, 23], "saas": [10, 11, 14, 15, 16, 17, 19, 24],
        "startup": [0, 1, 3, 7, 23], "fnb": [0, 1, 2, 10], "lcc": [0, 10, 16, 21, 24],
        "fsc": [0, 14, 20]}
BASE = {"before": "http://127.0.0.1:8343", "after": "http://127.0.0.1:8340"}
arm, step = sys.argv[1], sys.argv[2]
live.OUT.mkdir(parents=True, exist_ok=True)
if step == "setup":
    live.setup(BASE[arm], arm, PICK)
elif step == "ask":
    for name, picked in PICK.items():
        done = live.load(f"ans-{arm}-{name}.json", {})
        for i in range(len(live.QUESTIONS[name])):
            if i not in picked:
                done.setdefault(str(i), {"skip": True})
        live.save(f"ans-{arm}-{name}.json", done)
    live.ask(BASE[arm], arm, PICK, 2)
else:
    total = {}
    for name, picked in PICK.items():
        items = live.QUESTIONS[name]
        company = live.lab.build(name)
        con = live.duckdb.connect(config={"threads": 1})
        live.lab.load_duckdb(con, company, "main")
        codes = live.name_codes(company)
        coded = lambda v: codes.get(v.strip().casefold(), v) if isinstance(v, str) else v
        answers = live.load(f"ans-{arm}-{name}.json", {})
        for i in picked:
            rec = answers.get(str(i))
            if not rec:
                print(arm, name, i, "missing"); continue
            gold_sql = items[i][1]
            gold = None if gold_sql in (live.ASK, live.REFUSE) else con.execute(gold_sql).fetchall()
            v = live.judge(gold_sql, gold, rec)
            if v == "wrong" and gold is not None:
                rows = [{k: coded(x) for k, x in r.items()} for r in rec["rows"]]
                if live.rows_match(rows, [tuple(coded(x) for x in r) for r in gold]):
                    v = "right"
            total[v] = total.get(v, 0) + 1
            text = rec.get("text") or ""
            said = "Dates used" in text or "on record" in text
            if v != "right" or step == "all":
                print(arm, name, i, v, "dates-said" if said else "", rec.get("reason", "")[:60])
            elif said:
                print(arm, name, i, v, "dates-said")
    print("TOTAL", arm, total)
