# test copy only: write every statement the model sends, its result code and seconds
import re,sys
p=sys.argv[1];s=open(p).read()
if "_TRACE" not in s:
    s=s.replace('''def _handle_run_sql(
    state: _InplaceState, raw_sql: str, *, peek: bool = False
) -> tuple[str, bool, bool]:
''','''def _handle_run_sql(
    state: _InplaceState, raw_sql: str, *, peek: bool = False
) -> tuple[str, bool, bool]:
    _TRACE = time.time()
    out = _handle_run_sql_0(state, raw_sql, peek=peek)
    with open("/t/sql.log", "a") as f:
        f.write(json.dumps({"q": state.question, "s": round(time.time() - _TRACE, 1), "sql": raw_sql, "out": out[0][:500]}) + "\\n")
    return out


def _handle_run_sql_0(
    state: _InplaceState, raw_sql: str, *, peek: bool = False
) -> tuple[str, bool, bool]:
''')
    open(p,"w").write(s)
q = p.replace("inplace_ask.py", "join_measured.py")
s = open(q).read()
if "/t/link.log" not in s:
    s = s.replace('log.info("measured_links could not measure: %s", type(exc).__name__)', 'open("/t/link.log", "a").write(f"{child}.{column} {parent}.{key} {exc!r}\\n")')
    s = s.replace('log.info("join_measured could not finish: %s", type(exc).__name__)', 'open("/t/link.log", "a").write(f"safe {exc!r}\\n")')
    s = s.replace("            if link is not None:\n                out.append(link)", '            open("/t/link.log", "a").write(f"{child}.{column} {parent}.{key} -> {link}\\n")\n            if link is not None:\n                out.append(link)')
    open(q, "w").write(s)
print("ok")
