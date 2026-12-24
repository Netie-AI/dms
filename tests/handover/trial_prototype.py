"""Plant known faults in a renamed copy, run the check, score it.  trial.py <dms root> <company> <seeds>"""
import sys, os, types, json, random, tempfile, time, collections, decimal
root, name, seeds = sys.argv[1], sys.argv[2], int(sys.argv[3])
sys.path[:0] = [root + "/scripts/verify", root + "/scripts/fde"]
import onto_lab as L, duckdb
from handover_compare import compare, q
os.environ[L.link_evidence.FLAG] = "1"
lab = L.lab
truth = lab.build(name)                     # declared keys: used only for scoring
old = lab.build(name, "nokeys")             # what the checker sees: no declared key at all
body, failed = L.derive(L._as_landed(old), True)
bare = {"bronze." + L._landed(t.name): t.name for t in old.tables}
keys = {bare[p]: list(o["key"]) for p, o in body["objects"].items() if o["key"] and p not in failed}
links = [[bare[l["from"]], l["from_columns"][0], bare[l["to"]], l["to_columns"][0]]
         for k, l in body["links"].items() if l["cardinality"] == "many_to_one" and k not in failed and len(l["from_columns"]) == 1]
mapping = {"tables": {t.name: {"new": "x_" + t.name.lower() + "_v2", "key": keys.get(t.name, []),
           "columns": {c: "f_" + c.lower() for c, _ in t.columns}} for t in old.tables}, "links": links}
tot, hit, false_alarm, clean_alarm = collections.Counter(), collections.Counter(), 0, 0
t0 = time.time(); rows = sum(len(t.rows) for t in old.tables); sample = None
for seed in range(seeds + 1):               # seed 0 is a clean copy: any finding is a false alarm
    r = random.Random(seed); planted = set()
    new = {t.name: [list(x) for x in t.rows] for t in old.tables}
    if seed:
        parents = {l[2] for l in truth.links}
        for t in truth.tables:
            names = [c for c, _ in t.columns]; kinds = dict(t.columns); ki = [names.index(k) for k in t.pk]
            if not ki or len(new[t.name]) < 12: continue
            R = new[t.name]; idx = r.sample(range(len(R)), 6); kv = lambda i: tuple(R[i][k] for k in ki)
            free = [c for c in names if c not in t.pk]; fk = [l for l in truth.links if l[0] == t.name and l[1] in free]
            fkc = {l[1] for l in fk}
            money = [c for c in free if kinds[c] in ("dec", "rate")]; dates = [c for c in free if kinds[c] == "date"]
            text = [c for c in free if kinds[c] == "text" and c not in fkc]
            if money:
                c = r.choice(money); i = names.index(c); v = R[idx[0]][i]
                if v is not None and v != int(v): R[idx[0]][i] = type(v)(int(v)); planted.add(("changed_value", t.name, kv(idx[0]), c))
            if dates:
                c = r.choice(dates); i = names.index(c); v = R[idx[1]][i]
                if v and v.day <= 12 and v.day != v.month: R[idx[1]][i] = v.replace(month=v.day, day=v.month); planted.add(("changed_value", t.name, kv(idx[1]), c))
            if text:
                c = r.choice(text); i = names.index(c); v = R[idx[2]][i]
                if v: R[idx[2]][i] = v[:-1]; planted.add(("changed_value", t.name, kv(idx[2]), c))
            if fk:
                c = r.choice(fk)[1]; i = names.index(c); isint = kinds[c] == "int"
                if R[idx[3]][i] is not None:
                    R[idx[3]][i] = 987654321 if isint else "ZZ-GONE"
                    planted.add(("changed_value", t.name, kv(idx[3]), c)); planted.add(("broken_link", t.name, kv(idx[3]), c))
            dup = kv(idx[4]); planted.add(("duplicate_row", t.name, dup, "")); extra = list(R[idx[4]])
            if t.name not in parents:       # dropping a parent also breaks children: scored apart, not here
                planted.add(("missing_row", t.name, kv(idx[5]), "")); R.pop(idx[5])
            R.append(extra)
    with tempfile.TemporaryDirectory() as d:
        a, b = f"{d}/old.duckdb".replace("\\", "/"), f"{d}/new.duckdb".replace("\\", "/")
        con = duckdb.connect(a); lab.load_duckdb(con, old); con.close()
        con = duckdb.connect(b); lab.load_duckdb(con, old)
        for t in old.tables:
            con.execute(f"DELETE FROM bronze.{q(t.name)}")
            lab._insert(con, f"bronze.{q(t.name)}", types.SimpleNamespace(columns=t.columns, rows=[tuple(x) for x in new[t.name]]))
            for c, _ in t.columns: con.execute(f"ALTER TABLE bronze.{q(t.name)} RENAME COLUMN {q(c)} TO {q('f_' + c.lower())}")
            con.execute(f"ALTER TABLE bronze.{q(t.name)} RENAME TO {q('x_' + t.name.lower() + '_v2')}")
        con.close(); res = compare(a, b, mapping)
        if seed == 1 and os.environ.get("KEEP"):
            import shutil; shutil.copy(a, "sample_old.duckdb"); shutil.copy(b, "sample_new.duckdb"); json.dump(mapping, open("sample_map.json", "w"))
    # findings are keyed on the inferred key; compare on table + key when the inferred key is the true one
    f = res["found"]; norm = lambda s: {(k, t, tuple(str(x) for x in kk), c) for k, t, kk, c in s}
    F, P = norm(f), norm(planted)
    if not seed: clean_alarm = len(F); continue
    for p in P: tot[p[0]] += 1; hit[p[0]] += p in F
    false_alarm += len(F - P)
    if seed == 1: sample = {"found": sorted(map(list, F)), "missed": sorted(map(list, P - F)), "false": sorted(map(list, F - P))}
out = {"company": name, "tables": len(old.tables), "rows": rows, "seeds": seeds, "links_inferred": len(links), "links_true": len(truth.links),
       "tables_without_key": res["unchecked"], "planted": dict(tot), "caught": dict(hit), "false_alarms": false_alarm, "clean_copy_findings": clean_alarm,
       "seconds": round(time.time() - t0, 1), "sample": sample}
json.dump(out, open(f"result_{name}.json", "w"), indent=1)
print({k: v for k, v in out.items() if k != "sample"}); print("  missed:", sample["missed"][:4], " false:", sample["false"][:4])
