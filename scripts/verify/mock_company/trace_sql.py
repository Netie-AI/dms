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
print("ok")
