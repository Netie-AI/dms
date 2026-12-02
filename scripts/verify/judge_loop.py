"""Judge loop: an LLM plays the user when DMS asks back, then rows are graded.

The model answers the ask-back or picks an offered option. This script does
not choose the option from the wording. Gold is used only after the answer,
to compare executed rows. A miss is appended to the lessons file. A prompt
change the model proposes is written as a diff and is not applied.

The loop is off unless ``DMS_JUDGE_LOOP`` is the exact digit 1. ``true``,
``01``, and `` 1 `` stay off. The judge model comes from ``DMS_JUDGE_MODEL``.
It must differ from the serving model on the envelope. Keys stay in the
environment. OpenVault is the only model route.

Stub (no OpenVault), from the repo root::

    DMS_JUDGE_LOOP=1 python scripts/verify/judge_loop.py --self-check

Live, on a machine that has OpenVault and a running DMS API. The key is
already in the environment. Do not paste it into the command. Each company
keeps its own space id. One ``--space-id`` is refused when the pack has two::

    DMS_JUDGE_LOOP=1 DMS_JUDGE_MODEL='<judge model, not the serving model>' \\
    DMS_API_URL='http://127.0.0.1:8000' \\
    python scripts/verify/judge_loop.py --pack fde --explore-all --label before

``--pack 52`` is the curated pack. ``--pack heldout.jsonl`` is a BIRD-style
file (``question_id``, ``question``, ``SQL`` or ``gold_sql``, ``db_id``).
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
for _entry in (
    ROOT / "scripts" / "fde",
    ROOT / "scripts" / "bench",
    ROOT / "packages" / "executor",
    ROOT / "packages" / "core",
):
    _text = str(_entry)
    if _text not in sys.path:
        sys.path.insert(0, _text)

FLAG = "DMS_JUDGE_LOOP"
MODEL_ENV = "DMS_JUDGE_MODEL"
ROLE_ENV = "DMS_JUDGE_ROLE"
STOP_ENV = "DMS_JUDGE_LOOP_N"
# OpenVault 422s a role outside its route list. ``reason`` is one of those.
# The judge model id is ``DMS_JUDGE_MODEL``, not this role.
DEFAULT_ROLE = "reason"
DEFAULT_STOP = 3
FDE_N = 37
PACK_52_N = 52
FDE_COMPANIES = ("hr", "retail")
LESSONS_PATH = ROOT / "docs" / "lessons" / "judge_loop.jsonl"
DIFF_PATH = ROOT / "docs" / "lessons" / "judge_loop_prompt.diff"
FIXTURE = ROOT / "tests" / "fixtures" / "judge_loop" / "pack.json"
PLAN_FILE = "packages/executor/dms_executor/scenario_plan.py"
ASK_FILE = "packages/executor/dms_executor/clarify.py"
CONFIDENT = frozenset({"L0_CERTIFIED", "L1_GOVERNED_METRIC", "L2_VALIDATED", "L2_ANOMALOUS"})
TRAP_EXPECT = frozenset({"clarify", "refuse", "abstain"})
PROMPT_IDS = frozenset({"plan", "ask_back"})
MAX_TURNS = 4

# The stable instruction in clarify._understand_prompt. The diff quotes it.
# The ontology and schema lines stay out: they are context, not the prompt.
ASK_BACK_PROMPT = (
    "Classify this question against the schema and ontology. "
    "Return a JSON object and nothing else. "
    "category is answerable, ambiguous, or unanswerable. "
    "readings is a list of 2 to 4 objects with id, text, and slots. "
    "text is one plain line describing that reading. "
    "missing is a list of slot names the question does not fix. "
    "Do not write SQL.\n"
)

JUDGE_SYSTEM = (
    "You are the business user who asked the question. "
    "The assistant has asked you something back, or offered choices. "
    "You see your question, that ask-back, and a compact schema. "
    "You do not see the correct rows. "
    "Choose the option you meant, or answer in your own words. "
    "If the ask-back is a poor question, say what it should have asked. "
    "If the plan prompt or the ask-back prompt should change, propose the full replacement text. "
    "Reply with one JSON object and nothing else. "
    "Keys are action, option_id, text, rationale, better_question, and prompt_edits. "
    "action is pick, answer, or abstain. "
    "option_id is one offered id when action is pick, otherwise null. "
    "prompt_edits is a list of objects with prompt (plan or ask_back) and proposed. "
    "Do not invent the figure the assistant should return."
)

Post = Callable[[str, Mapping[str, Any], Mapping[str, str]], Any]
JudgeFn = Callable[[Mapping[str, Any]], Mapping[str, Any]]


class LoopError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class InfraError(Exception):
    """A transport or hop failure. Not a wrong answer and not an abstain."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


STRICT_HEADER = "X-OpenVault-Strict"


def exact_digit_1(value: str | None) -> bool:
    """True only for the exact digit 1. Spaces, ``01``, and ``true`` stay off."""
    return value == "1"


def flag_on() -> bool:
    return exact_digit_1(os.environ.get(FLAG))


def stop_after() -> int:
    raw = os.environ.get(STOP_ENV)
    if raw is not None and raw.isdecimal() and int(raw) > 0:
        return int(raw)
    return DEFAULT_STOP


def redact(text: str) -> str:
    """Hide an ``ov_`` key or a bearer if one landed in a string we write."""
    out = text
    for needle in (os.environ.get("OPENVAULT_API_KEY"), os.environ.get("CORTEX_API_KEY")):
        if needle and len(needle) > 4:
            out = out.replace(needle, "[redacted]")
    marker = "ov_"
    while marker in out:
        start = out.find(marker)
        end = start + len(marker)
        while end < len(out) and (out[end].isalnum() or out[end] in "_-"):
            end += 1
        if end - start <= len(marker) + 4:
            break
        out = out[:start] + "[redacted]" + out[end:]
    return out


def _read_yaml(path: Path) -> dict[str, Any]:
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise LoopError("pack_yaml")
    return data


def fde_space_id(company: str) -> str:
    """The Space id ``fde_scenarios._space_id`` mints for this company."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"netie-fde-scenario/{company}"))


def _gold_pair(raw: Any) -> tuple[list[Any] | None, list[str]]:
    """Rows and column names from a frozen answer or an oracle block."""
    if not isinstance(raw, Mapping):
        return None, []
    rows = raw.get("rows") if isinstance(raw.get("rows"), list) else None
    if rows is None and isinstance(raw.get("gold_rows"), list):
        rows = raw["gold_rows"]
    named = raw.get("columns") if isinstance(raw.get("columns"), list) else raw.get("gold_columns")
    columns = [str(col) for col in named if isinstance(col, str)] if isinstance(named, list) else []
    return rows, columns


def _item(
    *,
    qid: str,
    question: str,
    expect: str,
    ordered: bool,
    gold_sql: str,
    schema: str,
    ontology: str,
    company: str = "",
    db: str = "",
    space_id: str = "",
    gold_rows: list[Any] | None = None,
    gold_columns: Sequence[str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": qid,
        "question": question,
        "expect": expect or "answer",
        "ordered": ordered,
        "gold_sql": gold_sql,
        "schema": schema,
        "ontology": ontology,
        "company": company,
        "db": db,
        "space_id": space_id,
        "gold_rows": gold_rows,
        "gold_columns": [col for col in (gold_columns or []) if isinstance(col, str)],
    }
    if extra:
        for key in ("script", "judge", "db_path"):
            if key in extra:
                row[key] = extra[key]
        if row["gold_rows"] is None:
            rows, columns = _gold_pair(extra)
            if rows is not None:
                row["gold_rows"] = rows
            if columns and not row["gold_columns"]:
                row["gold_columns"] = columns
        own = extra.get("space_id")
        if isinstance(own, str) and own.strip() and not row["space_id"]:
            row["space_id"] = own.strip()
    return row


def load_fde(root: Path = ROOT) -> list[dict[str, Any]]:
    """The hr + retail FDE pack. Other companies are not this 37.

    Each company keeps its own space id. Gold rows come from that company's
    frozen ``answers.json``, with the column names beside them.
    """
    items: list[dict[str, Any]] = []
    for company in FDE_COMPANIES:
        path = root / "tests" / "fde_scenarios" / company / "questions.yaml"
        data = _read_yaml(path)
        answers_path = root / "tests" / "fde_scenarios" / company / "answers.json"
        answers: dict[str, Any] = {}
        if answers_path.is_file():
            loaded = json.loads(answers_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                answers = loaded
        glossary = data.get("glossary") if isinstance(data.get("glossary"), dict) else {}
        ontology = "\n".join(f"{key}: {glossary[key]}" for key in glossary)
        company_space = data.get("space_id")
        if not isinstance(company_space, str) or not company_space.strip():
            company_space = fde_space_id(company)
        questions = data.get("questions")
        if not isinstance(questions, list):
            raise LoopError("fde_questions")
        for question in questions:
            if not isinstance(question, dict):
                continue
            qid = str(question.get("id") or "")
            gold_rows, gold_columns = _gold_pair(answers.get(qid))
            named = question.get("space_id")
            space = named.strip() if isinstance(named, str) and named.strip() else company_space
            items.append(
                _item(
                    qid=qid,
                    question=str(question.get("question") or ""),
                    expect=str(question.get("expect") or "answer"),
                    ordered=bool(question.get("ordered")),
                    gold_sql=str(question.get("gold_sql") or ""),
                    schema="",
                    ontology=ontology,
                    company=company,
                    space_id=space,
                    gold_rows=gold_rows,
                    gold_columns=gold_columns,
                )
            )
    if len(items) != FDE_N:
        raise LoopError(f"fde_n:{len(items)}")
    return items


def load_52(root: Path = ROOT) -> list[dict[str, Any]]:
    data = _read_yaml(root / "tests" / "fixtures" / "curated_ceo" / "questions.yaml")
    oracles_path = root / "tests" / "fixtures" / "curated_ceo" / "oracles.yaml"
    oracles: dict[str, Any] = {}
    if oracles_path.is_file():
        raw = _read_yaml(oracles_path).get("oracles")
        if isinstance(raw, dict):
            oracles = raw
    spaces = data.get("spaces") if isinstance(data.get("spaces"), dict) else {}
    questions = data.get("questions")
    if not isinstance(questions, list):
        raise LoopError("pack52_questions")
    items: list[dict[str, Any]] = []
    for question in questions:
        if not isinstance(question, dict):
            continue
        qid = str(question.get("id") or "")
        oracle = oracles.get(qid) if isinstance(oracles.get(qid), dict) else {}
        gold = oracle.get("sql") if isinstance(oracle, dict) else ""
        named = question.get("space")
        mapped = spaces.get(named) if isinstance(named, str) else ""
        space_id = mapped if isinstance(mapped, str) else ""
        own = question.get("space_id")
        if isinstance(own, str) and own.strip():
            space_id = own.strip()
        gold_rows, gold_columns = _gold_pair(oracle if isinstance(oracle, dict) else None)
        items.append(
            _item(
                qid=qid,
                question=str(question.get("question") or ""),
                expect=str(question.get("expect") or "answer"),
                ordered=bool(question.get("ordered")),
                gold_sql=gold if isinstance(gold, str) else "",
                schema="",
                ontology="",
                company=named if isinstance(named, str) else "",
                space_id=space_id,
                gold_rows=gold_rows,
                gold_columns=gold_columns,
            )
        )
    if len(items) != PACK_52_N:
        raise LoopError(f"pack52_n:{len(items)}")
    return items


def _bird_rows(path: Path) -> tuple[list[dict[str, Any]], str, str]:
    text = path.read_text(encoding="utf-8")
    shared_schema = ""
    shared_ontology = ""
    if path.suffix == ".jsonl":
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        return rows, shared_schema, shared_ontology
    parsed = json.loads(text)
    if isinstance(parsed, list):
        return [row for row in parsed if isinstance(row, dict)], "", ""
    if isinstance(parsed, dict):
        if isinstance(parsed.get("schema"), str):
            shared_schema = parsed["schema"]
        if isinstance(parsed.get("ontology"), str):
            shared_ontology = parsed["ontology"]
        rows = parsed.get("questions") or parsed.get("data") or []
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)], shared_schema, shared_ontology
    raise LoopError("bird_shape")


def load_bird(path: Path) -> list[dict[str, Any]]:
    """One BIRD-style file. A short file is accepted. Nothing is downloaded."""
    items: list[dict[str, Any]] = []
    rows, shared_schema, shared_ontology = _bird_rows(path)
    for row in rows:
        qid = row.get("question_id", row.get("id"))
        question = row.get("question")
        gold = ""
        for key in ("SQL", "sql", "gold_sql"):
            raw = row.get(key)
            if isinstance(raw, str) and raw.strip():
                gold = raw.strip()
                break
        if qid is None or not isinstance(question, str) or not question.strip():
            raise LoopError("bird_row")
        db = row.get("db_id", row.get("db"))
        schema = row.get("schema") if isinstance(row.get("schema"), str) else ""
        ontology = row.get("ontology") if isinstance(row.get("ontology"), str) else ""
        items.append(
            _item(
                qid=str(qid),
                question=question,
                expect=str(row.get("expect") or "answer"),
                ordered=bool(row.get("ordered")),
                gold_sql=gold,
                schema=schema or shared_schema,
                ontology=ontology or shared_ontology,
                db="" if db is None else str(db),
                extra=row,
            )
        )
    if not items:
        raise LoopError("bird_empty")
    return items


def load_pack(name: str, root: Path = ROOT) -> list[dict[str, Any]]:
    if name == "fde":
        return load_fde(root)
    if name == "52":
        return load_52(root)
    path = Path(name)
    if not path.is_file():
        path = root / name
    if not path.is_file():
        raise LoopError("pack_missing")
    if path.suffix in {".yaml", ".yml"}:
        raise LoopError("pack_file")
    return load_bird(path)


def stamp_space(items: Sequence[Mapping[str, Any]], space_id: str) -> None:
    """Fill a blank space id. Two companies never share the one id."""
    if not space_id:
        return
    named = {str(item.get("company") or "") for item in items if str(item.get("company") or "")}
    if len(named) > 1:
        raise LoopError("space_id_not_per_company")
    for item in items:
        if isinstance(item, dict) and not item.get("space_id"):
            item["space_id"] = space_id


def attach_databases(
    items: Sequence[Mapping[str, Any]], db_root: Path | None
) -> list[dict[str, Any]]:
    """Point each ``db`` at a sqlite file and fill a names-and-types schema."""
    from bird.gold import locate_db, schema_block

    out: list[dict[str, Any]] = []
    for item in items:
        row = dict(item)
        db = str(row.get("db") or "")
        if db_root is not None and db and not row.get("db_path"):
            found = locate_db(db_root, db)
            row["db_path"] = str(found)
        db_path = row.get("db_path")
        if isinstance(db_path, str) and db_path and not str(row.get("schema") or "").strip():
            row["schema"] = schema_block(Path(db_path), sample_rows=0)
        out.append(row)
    return out


def empty_suggested(env: Mapping[str, Any]) -> bool:
    """An empty Yes is a pipeline defect. The judge does not click it."""
    reconfirm = env.get("reconfirm")
    if not isinstance(reconfirm, Mapping) or "suggested_question" not in reconfirm:
        return False
    suggested = reconfirm.get("suggested_question")
    return not isinstance(suggested, str) or not suggested.strip()


def is_askback(env: Mapping[str, Any]) -> bool:
    """Same shape grade52 uses: the route, the clarify block, or a reconfirm."""
    if str(env.get("route") or "").lower() == "needs_clarification":
        return True
    block = env.get("clarify")
    if isinstance(block, Mapping) and block.get("blocks") is True:
        return True
    reconfirm = env.get("reconfirm")
    return isinstance(reconfirm, Mapping) and "suggested_question" in reconfirm


def is_confident(env: Mapping[str, Any]) -> bool:
    badge = str(env.get("badge") or "")
    if env.get("abstained") or badge == "ABSTAIN":
        return False
    return badge in CONFIDENT


def askback_parts(env: Mapping[str, Any]) -> tuple[str, list[dict[str, str]]]:
    """Ask-back text and options. Option payload is id and text only."""
    block = env.get("clarify")
    if isinstance(block, Mapping):
        options: list[dict[str, str]] = []
        for item in block.get("readings") or []:
            if not isinstance(item, Mapping):
                continue
            oid = item.get("id")
            text = item.get("text") or item.get("label")
            if isinstance(oid, str) and oid and isinstance(text, str):
                options.append({"id": oid, "text": text})
        if options:
            question = block.get("question") if isinstance(block.get("question"), str) else ""
            shown = env.get("text") if isinstance(env.get("text"), str) else question
            return shown, options
    reconfirm = env.get("reconfirm")
    if isinstance(reconfirm, Mapping) and "suggested_question" in reconfirm:
        suggested = reconfirm.get("suggested_question")
        text = suggested if isinstance(suggested, str) else ""
        if not text.strip():
            return "", []
        return text, [{"id": "yes", "text": text}]
    shown = env.get("text") if isinstance(env.get("text"), str) else ""
    return shown, []


def judge_view(
    question: str,
    env: Mapping[str, Any],
    *,
    schema: str,
    ontology: str,
) -> dict[str, Any]:
    """What the judge is allowed to see. Gold, SQL, and rows are not copied."""
    text, options = askback_parts(env)
    return {
        "question": question,
        "ask_back": text,
        "options": options,
        "schema": schema,
        "ontology": ontology,
    }


def stage_of(env: Mapping[str, Any]) -> str:
    reconfirm = env.get("reconfirm")
    if isinstance(reconfirm, Mapping) and isinstance(reconfirm.get("reason_code"), str):
        return reconfirm["reason_code"]
    reason = env.get("abstain_reason") or env.get("reason") or env.get("stage")
    return reason if isinstance(reason, str) else "ask_back"


def _lists(rows: Sequence[Any]) -> list[list[Any]]:
    out: list[list[Any]] = []
    for row in rows:
        if isinstance(row, Mapping):
            out.append(list(row.values()))
        else:
            out.append(list(row))
    return out


def rows_match(gold: Sequence[Any], served: Sequence[Any], *, ordered: bool) -> bool:
    """Multiset of cells. The answer text is not read. Extra cells do not match."""
    import eval_pack

    spec = {"rows": _lists(gold), "columns": [], "ordered": ordered, "alt": []}
    return eval_pack.grade_rows(spec, _lists(served), "answer") in {"correct", "correct_alt"}


def _project(rows: Sequence[Any], columns: Sequence[str]) -> list[list[Any]]:
    """Asked columns only. A list of cells is zipped onto those names in order."""
    if not columns:
        return _lists(rows)
    projected: list[list[Any]] = []
    for row in rows:
        if isinstance(row, Mapping):
            projected.append([row.get(col) for col in columns])
            continue
        values = list(row)
        projected.append([values[i] if i < len(values) else None for i in range(len(columns))])
    return projected


def rows_match_on_asked_columns(
    gold: Sequence[Any],
    served: Sequence[Any],
    columns: Sequence[str],
    *,
    ordered: bool,
) -> bool:
    """The strict grade's sibling. Extra served columns are not cells here."""
    names = [col for col in columns if isinstance(col, str) and col]
    if names:
        return rows_match(_project(gold, names), _project(served, names), ordered=ordered)
    gold_rows = _lists(gold)
    width = len(gold_rows[0]) if gold_rows else 0
    return rows_match(gold_rows, [row[:width] for row in _lists(served)], ordered=ordered)


def _read_sql(db_path: str, sql: str) -> tuple[list[list[Any]] | None, list[str]]:
    """One read-only statement. ``(None, [])`` when it does not return rows."""
    statement = sql.strip() if isinstance(sql, str) else ""
    if not statement:
        return None, []
    try:
        con = sqlite3.connect(f"file:{quote(str(Path(db_path).resolve()))}?mode=ro", uri=True)
    except sqlite3.Error:
        return None, []
    try:
        try:
            con.execute("PRAGMA query_only = ON")
            cur = con.execute(statement)
        except sqlite3.Error:
            return None, []
        if cur.description is None:
            return None, []
        columns = [str(item[0]) for item in cur.description]
        return [list(row) for row in cur.fetchall()], columns
    finally:
        con.close()


def _flags(
    gold: Sequence[Any],
    served: Sequence[Any],
    columns: Sequence[str],
    *,
    ordered: bool,
) -> dict[str, bool]:
    return {
        "rows_match": rows_match(gold, served, ordered=ordered),
        "rows_match_on_asked_columns": rows_match_on_asked_columns(
            gold, served, columns, ordered=ordered
        ),
    }


def executed_flags(
    db_path: str, gold_sql: str, served_sql: str, *, ordered: bool
) -> dict[str, bool]:
    """Run both statements read-only. The SQL text is not compared."""
    gold_rows, gold_columns = _read_sql(db_path, gold_sql)
    served_rows, _served_columns = _read_sql(db_path, served_sql)
    if gold_rows is None or served_rows is None:
        return {"rows_match": False, "rows_match_on_asked_columns": False}
    return _flags(gold_rows, served_rows, gold_columns, ordered=ordered)


def executed_match(db_path: str, gold_sql: str, served_sql: str, *, ordered: bool) -> bool:
    """The strict grade. Extra served columns do not match."""
    return executed_flags(db_path, gold_sql, served_sql, ordered=ordered)["rows_match"]


def _no_rows() -> dict[str, bool | None]:
    return {"rows_match": None, "rows_match_on_asked_columns": None}


def compare_results(item: Mapping[str, Any], env: Mapping[str, Any]) -> dict[str, bool | None]:
    ordered = bool(item.get("ordered"))
    columns = item.get("gold_columns") if isinstance(item.get("gold_columns"), list) else []
    db_path = item.get("db_path")
    gold_sql = item.get("gold_sql") if isinstance(item.get("gold_sql"), str) else ""
    served_sql = env.get("sql_used") if isinstance(env.get("sql_used"), str) else ""
    if isinstance(db_path, str) and db_path and gold_sql.strip() and served_sql.strip():
        return executed_flags(db_path, gold_sql, served_sql, ordered=ordered)
    gold_rows = item.get("gold_rows")
    if not isinstance(gold_rows, list):
        return _no_rows()
    served = env.get("rows")
    if not isinstance(served, list):
        served = env.get("values")
    if not isinstance(served, list):
        return {"rows_match": False, "rows_match_on_asked_columns": False}
    return _flags(gold_rows, served, columns, ordered=ordered)


def verdict_from(
    item: Mapping[str, Any], env: Mapping[str, Any], flags: Mapping[str, bool | None]
) -> str:
    expect = str(item.get("expect") or "answer")
    confident = is_confident(env)
    if expect in TRAP_EXPECT:
        return "WRONG" if confident else "correct"
    if is_askback(env) or not confident:
        return "abstain"
    if flags.get("rows_match") is None:
        return "ungraded"
    return "correct" if flags["rows_match"] else "WRONG"


def grade_final(item: Mapping[str, Any], env: Mapping[str, Any]) -> str:
    return verdict_from(item, env, compare_results(item, env))


def message_text(raw: Mapping[str, Any]) -> str:
    choices = raw.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
        message = choices[0].get("message")
        if isinstance(message, Mapping) and isinstance(message.get("content"), str):
            return message["content"]
    content = raw.get("content")
    return content if isinstance(content, str) else ""


def _whole(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _first_int(*values: Any) -> int:
    for value in values:
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return 0


def _money(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def usage_of(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Tokens and USD from one OpenVault reply or one ask envelope.

    OpenVault stamps ``est_cost_usd``, ``tokens_in`` and ``tokens_out`` on the
    reply itself. ``usage.cost_usd`` still counts when the top-level stamp is
    absent. An ask envelope's ``cost_v1`` is the same shape.
    """
    usage = raw.get("usage") if isinstance(raw.get("usage"), Mapping) else {}
    cost_v1 = raw.get("cost_v1") if isinstance(raw.get("cost_v1"), Mapping) else {}
    cost = _money(raw.get("est_cost_usd"))
    if cost is None:
        for key in ("cost_usd", "usd", "cost"):
            cost = _money(usage.get(key))
            if cost is not None:
                break
    if cost is None:
        cost = _money(cost_v1.get("est_usd"))
        if cost is None:
            cost = _money(cost_v1.get("est_cost_usd"))
    return {
        "prompt_tokens": _first_int(
            raw.get("tokens_in"), usage.get("prompt_tokens"), cost_v1.get("tokens_in")
        ),
        "completion_tokens": _first_int(
            raw.get("tokens_out"), usage.get("completion_tokens"), cost_v1.get("tokens_out")
        ),
        "cost_usd": cost,
    }


def model_of(raw: Mapping[str, Any]) -> str:
    """The hop that answered. ``served_model`` wins when both stamps are present."""
    served = raw.get("served_model")
    if isinstance(served, str) and served.strip():
        return served.strip()
    model = raw.get("model")
    if isinstance(model, str) and model.strip():
        return model.strip()
    return ""


def parse_reply(raw: Mapping[str, Any]) -> dict[str, Any]:
    """A stub action, or one JSON object from the model. Anything else is unreadable."""
    if "action" in raw and "choices" not in raw:
        parsed = dict(raw)
        parsed.setdefault("usage", usage_of(raw))
        parsed.setdefault("model", model_of(raw))
        return parsed
    try:
        loaded = json.loads(message_text(raw))
    except json.JSONDecodeError:
        loaded = None
    if not isinstance(loaded, dict) or "action" not in loaded:
        return {"action": "unreadable", "usage": usage_of(raw), "model": model_of(raw)}
    loaded["usage"] = usage_of(raw)
    loaded["model"] = model_of(raw)
    return loaded


def judge_request(view: Mapping[str, Any], *, model: str, role: str) -> dict[str, Any]:
    """One pinned hop. ``strict`` is the JSON boolean OpenVault requires."""
    return {
        "role": role,
        "model": model,
        "strict": True,
        "messages": [
            {"role": "system", "content": JUDGE_SYSTEM},
            {
                "role": "user",
                "content": json.dumps(view, sort_keys=True, ensure_ascii=True),
            },
        ],
        "response_format": {"type": "json_object"},
    }


def plan_prompt() -> str:
    """The plan ``_SYSTEM`` text. Read from the file so the ask stack stays unloaded."""
    import ast

    tree = ast.parse((ROOT / PLAN_FILE).read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "_SYSTEM":
                value = ast.literal_eval(node.value)
                if isinstance(value, str) and value.strip():
                    return value
    raise LoopError("plan_prompt")


def render_diff(edits: Sequence[Mapping[str, Any]]) -> str:
    """A unified diff for review. The prompt files are not opened for writing."""
    current = {"plan": plan_prompt(), "ask_back": ASK_BACK_PROMPT}
    files = {"plan": PLAN_FILE, "ask_back": ASK_FILE}
    chunks = ["# NOT APPLIED. Review only. This file does not change the prompts.\n"]
    for edit in edits:
        name = edit.get("prompt")
        proposed = edit.get("proposed")
        if name not in PROMPT_IDS or not isinstance(proposed, str) or not proposed.strip():
            continue
        if proposed == current[str(name)]:
            continue
        diff = "".join(
            difflib.unified_diff(
                current[str(name)].splitlines(keepends=True),
                proposed.splitlines(keepends=True),
                fromfile="a/" + files[str(name)],
                tofile="b/" + files[str(name)],
            )
        )
        if not diff:
            continue
        chunks.append(diff)
        if not diff.endswith("\n"):
            chunks.append("\n")
    if len(chunks) == 1:
        return ""
    return "".join(chunks)


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ScriptAsk:
    """Replay one fixture. ``branch`` does not move the primary cursor."""

    def __init__(self, script: Mapping[str, Any]) -> None:
        self.script = script
        self.calls: list[tuple[str, str]] = []

    def start(self, _item: Mapping[str, Any]) -> dict[str, Any]:
        self.calls.append(("start", ""))
        return dict(self.script["first"])

    def pick(self, _env: Mapping[str, Any], option_id: str) -> dict[str, Any]:
        self.calls.append(("pick", option_id))
        return dict(self.script["picks"][option_id])

    def say(self, _env: Mapping[str, Any], text: str) -> dict[str, Any]:
        self.calls.append(("say", text))
        texts = self.script.get("texts")
        if not isinstance(texts, Mapping) or text not in texts:
            raise KeyError(text)
        return dict(texts[text])

    def branch(self, _item: Mapping[str, Any], option_id: str) -> dict[str, Any]:
        self.calls.append(("branch", option_id))
        return dict(self.script["picks"][option_id])


class ScriptJudge:
    def __init__(self, replies: Sequence[Mapping[str, Any]]) -> None:
        self.replies = [dict(reply) for reply in replies]
        self.seen: list[dict[str, Any]] = []

    def __call__(self, view: Mapping[str, Any]) -> dict[str, Any]:
        self.seen.append(dict(view))
        if len(self.seen) > len(self.replies):
            raise LoopError("stub_judge_short")
        return dict(self.replies[len(self.seen) - 1])


def _http_post(url: str, payload: Mapping[str, Any], headers: Mapping[str, str]) -> Any:
    data = json.dumps(payload).encode("utf-8")
    request = Request(url, data=data, headers=dict(headers), method="POST")
    try:
        with urlopen(request, timeout=120) as response:  # noqa: S310
            raw = response.read().decode("utf-8")
    except HTTPError as exc:
        raise InfraError(f"http_{exc.code}") from None
    except (URLError, TimeoutError, OSError):
        raise InfraError("http_unreachable") from None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise InfraError("http_unreadable") from None


class HttpAsk:
    """The product ask, pick, and confirm routes. The token is a header only."""

    def __init__(self, base: str, token: str, post: Post | None = None) -> None:
        self.base = base.rstrip("/")
        self.token = token
        self.post = post or _http_post
        self.session = "jl-" + uuid.uuid4().hex

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        return headers

    def _send(self, path: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        body = self.post(self.base + path, payload, self._headers())
        if not isinstance(body, dict):
            raise LoopError("ask_body")
        return body

    def _ask(self, item: Mapping[str, Any], session: str) -> dict[str, Any]:
        payload: dict[str, Any] = {"question": item["question"], "session_id": session}
        space = item.get("space_id")
        if isinstance(space, str) and space:
            payload["space_id"] = space
        return self._send("/v1/chat/ask", payload)

    def start(self, item: Mapping[str, Any]) -> dict[str, Any]:
        return self._ask(item, self.session)

    def pick(self, env: Mapping[str, Any], option_id: str) -> dict[str, Any]:
        if option_id == "yes":
            reconfirm = env.get("reconfirm")
            token = reconfirm.get("token") if isinstance(reconfirm, Mapping) else None
            if isinstance(token, str) and token:
                return self._send("/v1/chat/ask/confirm", {"token": token, "yes": True})
        block = env.get("clarify")
        clarify_id = block.get("clarify_id") if isinstance(block, Mapping) else None
        if not isinstance(clarify_id, str) or not clarify_id:
            raise LoopError("clarify_id_missing")
        return self._send(
            "/v1/chat/clarify/pick",
            {"clarify_id": clarify_id, "reading_id": option_id},
        )

    def say(self, env: Mapping[str, Any], text: str) -> dict[str, Any]:
        block = env.get("clarify")
        clarify_id = block.get("clarify_id") if isinstance(block, Mapping) else None
        if isinstance(clarify_id, str) and clarify_id:
            return self._send(
                "/v1/chat/clarify/pick",
                {"clarify_id": clarify_id, "text": text},
            )
        return self._send(
            "/v1/chat/ask",
            {"question": text, "session_id": self.session},
        )

    def branch(self, item: Mapping[str, Any], option_id: str) -> dict[str, Any]:
        env = self._ask(item, self.session + "-b-" + option_id)
        if not is_askback(env):
            return env
        return self.pick(env, option_id)


def openvault_transport(body: Mapping[str, Any]) -> Any:
    from dms_core.ov_chat import Egress, OvCallError, Sends, post_chat

    role = str(body.get("role") or "")
    try:
        return post_chat(
            body,
            egress=Egress(role=role, sends=frozenset({Sends.QUESTION, Sends.SCHEMA})),
            extra_headers={STRICT_HEADER: "true"},
        )
    except OvCallError as exc:
        raise InfraError(exc.code) from None


def live_judge(model: str, role: str, transport: Callable[[Mapping[str, Any]], Any]) -> JudgeFn:
    def _call(view: Mapping[str, Any]) -> dict[str, Any]:
        raw = transport(judge_request(view, model=model, role=role))
        if not isinstance(raw, Mapping):
            return {"action": "unreadable", "usage": usage_of({}), "model": ""}
        return parse_reply(raw)

    return _call


def _same(left: str, right: str) -> bool:
    return bool(left) and bool(right) and left == right


def _add_usage(total: dict[str, Any], usage: Mapping[str, Any]) -> None:
    total["prompt_tokens"] += _whole(usage.get("prompt_tokens"))
    total["completion_tokens"] += _whole(usage.get("completion_tokens"))
    cost = usage.get("cost_usd")
    if isinstance(cost, (int, float)) and not isinstance(cost, bool):
        total["cost_usd"] = float(total["cost_usd"] or 0) + float(cost)


def _blank_usage() -> dict[str, Any]:
    return {"prompt_tokens": 0, "completion_tokens": 0, "cost_usd": None}


def _combined(serving: Mapping[str, Any], judge: Mapping[str, Any]) -> dict[str, Any]:
    total = _blank_usage()
    _add_usage(total, serving)
    _add_usage(total, judge)
    return total


def _finish(
    item: Mapping[str, Any],
    *,
    verdict: str,
    reason: str,
    turns: int,
    picked: str | None,
    right: list[str],
    rationale: str,
    better: str | None,
    serving_model: str,
    judge_model: str,
    judge_served: str,
    usage: Mapping[str, Any],
    serving_usage: Mapping[str, Any],
    judge_usage: Mapping[str, Any],
    flags: Mapping[str, bool | None],
    explore: list[dict[str, str]],
    ask_back_text: str,
    edits: list[dict[str, str]],
) -> dict[str, Any]:
    return {
        "id": item.get("id"),
        "verdict": verdict,
        "reason": reason,
        "askback_turns": turns,
        "picked_option": picked,
        "right_option": right,
        "rationale": redact(rationale),
        "better_question": better,
        "serving_model": serving_model,
        "judge_model": judge_model,
        "judge_served_model": judge_served,
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "cost_usd": usage["cost_usd"],
        "serving_prompt_tokens": serving_usage["prompt_tokens"],
        "serving_completion_tokens": serving_usage["completion_tokens"],
        "serving_cost_usd": serving_usage["cost_usd"],
        "judge_prompt_tokens": judge_usage["prompt_tokens"],
        "judge_completion_tokens": judge_usage["completion_tokens"],
        "judge_cost_usd": judge_usage["cost_usd"],
        "rows_match": flags.get("rows_match"),
        "rows_match_on_asked_columns": flags.get("rows_match_on_asked_columns"),
        "explore": explore,
        "ask_back_text": ask_back_text,
        "prompt_edits": edits,
        "expect": str(item.get("expect") or "answer"),
    }


def _right(explore: Sequence[Mapping[str, str]]) -> list[str]:
    return [row["option_id"] for row in explore if row["verdict"] == "correct"]


def run_one(
    item: Mapping[str, Any],
    ask: Any,
    judge: JudgeFn,
    *,
    explore_all: bool,
    max_turns: int,
    judge_model: str,
) -> dict[str, Any]:
    turns = 0
    picked: str | None = None
    rationale = ""
    better: str | None = None
    judge_served = ""
    ask_back_text = ""
    edits: list[dict[str, str]] = []
    explore: list[dict[str, str]] = []
    did_explore = False
    serving_usage = _blank_usage()
    judge_usage = _blank_usage()
    flags: dict[str, bool | None] = _no_rows()
    serving_model = ""
    pinned = judge_model.strip()

    def stop(verdict: str, reason: str, *, model: str) -> dict[str, Any]:
        return _finish(
            item,
            verdict=verdict,
            reason=reason,
            turns=turns,
            picked=picked,
            right=_right(explore),
            rationale=rationale,
            better=better,
            serving_model=model,
            judge_model=judge_model,
            judge_served=judge_served,
            usage=_combined(serving_usage, judge_usage),
            serving_usage=serving_usage,
            judge_usage=judge_usage,
            flags=flags,
            explore=explore,
            ask_back_text=ask_back_text,
            edits=edits,
        )

    def note(bucket: dict[str, Any], payload: Mapping[str, Any]) -> None:
        _add_usage(bucket, usage_of(payload))

    try:
        env = ask.start(item)
    except InfraError as exc:
        return stop("infra_error", exc.code, model="")
    if isinstance(env, Mapping):
        note(serving_usage, env)

    while is_askback(env) and turns < max_turns:
        turns += 1
        if empty_suggested(env):
            serving_model = str(env.get("served_model") or serving_model).strip()
            return stop("failure", "empty_suggested_question", model=serving_model)
        ask_back_text, options = askback_parts(env)
        serving_model = str(env.get("served_model") or "").strip()
        if explore_all and options and not did_explore:
            did_explore = True
            # ponytail: the fork is the first ask-back only. A later ask-back
            # stays on one judge path. Upgrade: fork every turn.
            for option in options:
                try:
                    branched = ask.branch(item, option["id"])
                except InfraError:
                    explore.append({"option_id": option["id"], "verdict": "infra_error"})
                    continue
                except (KeyError, LoopError):
                    explore.append({"option_id": option["id"], "verdict": "ungraded"})
                    continue
                explore.append({"option_id": option["id"], "verdict": grade_final(item, branched)})
        if not serving_model:
            return stop("abstain", "serving_model_unknown", model="")
        if _same(serving_model, pinned):
            return stop("abstain", "same_model", model=serving_model)
        view = judge_view(
            str(item.get("question") or ""),
            env,
            schema=str(item.get("schema") or ""),
            ontology=str(item.get("ontology") or ""),
        )
        try:
            reply = judge(view)
        except InfraError as exc:
            return stop("infra_error", exc.code, model=serving_model)
        if not isinstance(reply, Mapping):
            return stop("abstain", "judge_unusable", model=serving_model)
        note(judge_usage, reply)
        served_judge = str(reply.get("model") or "").strip()
        if served_judge:
            judge_served = served_judge
        if not served_judge or served_judge != pinned:
            return stop("infra_error", "judge_pin_miss", model=serving_model)
        if _same(served_judge, serving_model):
            return stop("abstain", "same_model", model=serving_model)
        if isinstance(reply.get("rationale"), str):
            rationale = reply["rationale"]
        stated = reply.get("better_question")
        if isinstance(stated, str) and stated.strip():
            better = stated.strip()
        for edit in reply.get("prompt_edits") or []:
            if isinstance(edit, Mapping) and edit.get("prompt") in PROMPT_IDS:
                proposed = edit.get("proposed")
                if isinstance(proposed, str):
                    edits.append({"prompt": str(edit["prompt"]), "proposed": proposed})
        action = reply.get("action")
        try:
            if action == "pick":
                option_id = reply.get("option_id")
                known = {option["id"] for option in options}
                if not isinstance(option_id, str) or option_id not in known:
                    return stop("abstain", "judge_unusable", model=serving_model)
                picked = option_id
                env = ask.pick(env, option_id)
            elif action == "answer":
                text = reply.get("text")
                if not isinstance(text, str) or not text.strip():
                    return stop("abstain", "judge_unusable", model=serving_model)
                env = ask.say(env, text)
            elif action == "abstain":
                break
            else:
                return stop("abstain", "judge_unusable", model=serving_model)
        except InfraError as exc:
            return stop("infra_error", exc.code, model=serving_model)
        if action in {"pick", "answer"} and isinstance(env, Mapping):
            note(serving_usage, env)
            continue

    measured = compare_results(item, env)
    verdict = verdict_from(item, env, measured)
    expect = str(item.get("expect") or "answer")
    if expect not in TRAP_EXPECT and verdict in {"correct", "WRONG"}:
        flags.update(measured)
    reason = "" if verdict == "correct" else (stage_of(env) if verdict == "abstain" else "rows")
    right = _right(explore)
    if not right and verdict == "correct" and picked:
        right = [picked]
    return _finish(
        item,
        verdict=verdict,
        reason=reason,
        turns=turns,
        picked=picked,
        right=right,
        rationale=rationale,
        better=better,
        serving_model=serving_model or str(env.get("served_model") or ""),
        judge_model=judge_model,
        judge_served=judge_served,
        usage=_combined(serving_usage, judge_usage),
        serving_usage=serving_usage,
        judge_usage=judge_usage,
        flags=flags,
        explore=explore,
        ask_back_text=ask_back_text,
        edits=edits,
    )


def lesson_for(case: Mapping[str, Any]) -> dict[str, Any] | None:
    if case["verdict"] in {"correct", "infra_error"}:
        return None
    return {
        "question_id": case["id"],
        "failing_stage": case["reason"] or case["verdict"],
        "ask_back_text": case["ask_back_text"],
        "better_question": case.get("better_question"),
        "verdict": case["verdict"],
        "picked_option": case["picked_option"],
        "right_option": case["right_option"],
    }


def append_lesson(path: Path, lesson: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = redact(json.dumps(lesson, sort_keys=True, ensure_ascii=True))
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def _sum_cost(cases: Sequence[Mapping[str, Any]], key: str) -> float | None:
    cost: float | None = None
    for case in cases:
        value = case.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            cost = float(cost or 0) + float(value)
    return cost


def summarise(cases: Sequence[Mapping[str, Any]], *, label: str) -> dict[str, Any]:
    counts = {
        "correct": 0,
        "WRONG": 0,
        "abstain": 0,
        "ungraded": 0,
        "infra_error": 0,
        "failure": 0,
    }
    askback = 0
    prompt_tokens = 0
    completion_tokens = 0
    serving_prompt = 0
    serving_completion = 0
    judge_prompt = 0
    judge_completion = 0
    for case in cases:
        verdict = str(case["verdict"])
        if verdict in counts:
            counts[verdict] += 1
        if int(case["askback_turns"]) > 0:
            askback += 1
        prompt_tokens += int(case["prompt_tokens"])
        completion_tokens += int(case["completion_tokens"])
        serving_prompt += int(case.get("serving_prompt_tokens") or 0)
        serving_completion += int(case.get("serving_completion_tokens") or 0)
        judge_prompt += int(case.get("judge_prompt_tokens") or 0)
        judge_completion += int(case.get("judge_completion_tokens") or 0)
    total = len(cases)
    scored = total - counts["infra_error"]
    return {
        "label": label,
        "correct": counts["correct"],
        "WRONG": counts["WRONG"],
        "abstain": counts["abstain"],
        "ungraded": counts["ungraded"],
        "infra_error": counts["infra_error"],
        "failure": counts["failure"],
        "total": total,
        "accuracy": f"{counts['correct']}/{scored}",
        "askback": askback,
        "applied": False,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cost_usd": _sum_cost(cases, "cost_usd"),
        "serving_prompt_tokens": serving_prompt,
        "serving_completion_tokens": serving_completion,
        "serving_cost_usd": _sum_cost(cases, "serving_cost_usd"),
        "judge_prompt_tokens": judge_prompt,
        "judge_completion_tokens": judge_completion,
        "judge_cost_usd": _sum_cost(cases, "judge_cost_usd"),
    }


def _public_case(case: Mapping[str, Any]) -> dict[str, Any]:
    hidden = {"ask_back_text", "prompt_edits", "expect"}
    return {key: case[key] for key in case if key not in hidden}


def _pair(
    item: Mapping[str, Any],
    *,
    stub: bool,
    api_url: str,
    judge_model: str,
    role: str,
    ask_factory: Callable[[Mapping[str, Any]], Any] | None,
    judge_factory: Callable[[Mapping[str, Any]], JudgeFn] | None,
) -> tuple[Any, JudgeFn]:
    if stub:
        script = item.get("script")
        replies = item.get("judge")
        if not isinstance(script, Mapping) or not isinstance(replies, list):
            raise LoopError("stub_shape")
        return ScriptAsk(script), ScriptJudge(replies)
    if ask_factory is not None:
        ask = ask_factory(item)
    else:
        ask = HttpAsk(api_url, os.environ.get("DMS_API_TOKEN") or "")
    if judge_factory is not None:
        return ask, judge_factory(item)
    return ask, live_judge(judge_model, role, openvault_transport)


def run(
    items: Sequence[Mapping[str, Any]],
    *,
    stub: bool,
    explore_all: bool,
    iterations: int,
    max_turns: int,
    label: str,
    lessons: Path,
    diff_path: Path,
    judge_model: str,
    role: str,
    api_url: str,
    enabled: bool,
    ask_factory: Callable[[Mapping[str, Any]], Any] | None = None,
    judge_factory: Callable[[Mapping[str, Any]], JudgeFn] | None = None,
) -> dict[str, Any]:
    """One pack. Returns before the lessons are applied. Never writes a prompt file."""
    if not enabled:
        return {"ran": False, "reason": "flag_off", "applied": False}
    if iterations < 1:
        raise LoopError("iterations")
    if not stub and not judge_model.strip():
        raise LoopError("judge_model_missing")
    before: dict[str, Any] | None = None
    last_cases: list[dict[str, Any]] = []
    all_edits: list[dict[str, str]] = []
    for _ in range(iterations):
        cases: list[dict[str, Any]] = []
        for item in items:
            ask, judge = _pair(
                item,
                stub=stub,
                api_url=api_url,
                judge_model=judge_model,
                role=role,
                ask_factory=ask_factory,
                judge_factory=judge_factory,
            )
            try:
                case = run_one(
                    item,
                    ask,
                    judge,
                    explore_all=explore_all,
                    max_turns=max_turns,
                    judge_model=judge_model,
                )
            except InfraError as exc:
                case = _finish(
                    item,
                    verdict="infra_error",
                    reason=exc.code,
                    turns=0,
                    picked=None,
                    right=[],
                    rationale="",
                    better=None,
                    serving_model="",
                    judge_model=judge_model,
                    judge_served="",
                    usage=_blank_usage(),
                    serving_usage=_blank_usage(),
                    judge_usage=_blank_usage(),
                    flags=_no_rows(),
                    explore=[],
                    ask_back_text="",
                    edits=[],
                )
            lesson = lesson_for(case)
            if lesson is not None:
                append_lesson(lessons, lesson)
            all_edits.extend(case["prompt_edits"])
            cases.append(case)
        if before is None:
            before = summarise(cases, label="before")
        last_cases = cases
    diff = render_diff(all_edits)
    if diff:
        diff_path.parent.mkdir(parents=True, exist_ok=True)
        diff_path.write_text(diff, encoding="utf-8")
    summary = summarise(last_cases, label=label)
    return {
        "ran": True,
        "applied": False,
        "stop_after": stop_after(),
        "before": before,
        "after": summary if label == "after" else None,
        "last": summary,
        "cases": [_public_case(case) for case in last_cases],
        "diff_written": bool(diff),
    }


def _models() -> tuple[str, str]:
    model = os.environ.get(MODEL_ENV) or ""
    role = os.environ.get(ROLE_ENV) or DEFAULT_ROLE
    if not role.strip():
        role = DEFAULT_ROLE
    return model, role


def format_summary(report: Mapping[str, Any]) -> str:
    if not report.get("ran"):
        return "judge_loop off"
    last = report["last"]
    after = "unmeasured" if report.get("after") is None else report["after"]["accuracy"]
    return (
        f"correct={last['accuracy']} WRONG={last['WRONG']} abstain={last['abstain']} "
        f"infra_error={last['infra_error']} failure={last['failure']} "
        f"ungraded={last['ungraded']} askback={last['askback']} "
        f"label={last['label']} applied=false after={after}"
    )


def self_check() -> int:
    """Offline proof. Does not read OpenVault and does not write the repo lessons."""
    before = {path: file_sha(ROOT / path) for path in (PLAN_FILE, ASK_FILE)}
    pack = load_pack(str(FIXTURE))
    with tempfile.TemporaryDirectory() as tmp:
        report = run(
            pack,
            stub=True,
            explore_all=True,
            iterations=1,
            max_turns=MAX_TURNS,
            label="before",
            lessons=Path(tmp) / "lessons.jsonl",
            diff_path=Path(tmp) / "prompt.diff",
            judge_model="anthropic/claude-sonnet-5-5",
            role=DEFAULT_ROLE,
            api_url="",
            enabled=True,
        )
        lessons = (Path(tmp) / "lessons.jsonl").read_text(encoding="utf-8")
        diff = (Path(tmp) / "prompt.diff").read_text(encoding="utf-8")
    after = {path: file_sha(ROOT / path) for path in (PLAN_FILE, ASK_FILE)}
    last = report["last"]
    by_id = {case["id"]: case for case in report["cases"]}
    first = pack[0]
    view = judge_view(
        str(first["question"]),
        first["script"]["first"],
        schema=str(first.get("schema") or ""),
        ontology=str(first.get("ontology") or ""),
    )
    shown = json.dumps(view, sort_keys=True)
    ok = (
        report["ran"] is True
        and report["applied"] is False
        and last["correct"] == 1
        and last["WRONG"] == 1
        and last["abstain"] == 1
        and last["total"] == 3
        and by_id["q_wrong"]["right_option"] == ["r_sum"]
        and by_id["q_wrong"]["picked_option"] == "r_count"
        and "q_ok" not in lessons
        and "q_wrong" in lessons
        and "SELECT SUM(amount) AS total FROM orders" not in lessons
        and "SELECT SUM(amount) AS total FROM orders" not in shown
        and "Ask whether you want the sum of order amounts or the number of orders." in lessons
        and diff.startswith("# NOT APPLIED")
        and before == after
    )
    print(format_summary(report))
    return 0 if ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DMS judge loop")
    parser.add_argument("--pack", default="")
    parser.add_argument("--stub", action="store_true")
    parser.add_argument("--explore-all", action="store_true")
    parser.add_argument("--iterations", type=int, default=1)
    parser.add_argument("--max-turns", type=int, default=MAX_TURNS)
    parser.add_argument("--label", choices=("before", "after"), default="before")
    parser.add_argument("--lessons", type=Path, default=LESSONS_PATH)
    parser.add_argument("--diff", type=Path, default=DIFF_PATH)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--db-root", type=Path, default=None)
    parser.add_argument("--space-id", default="")
    parser.add_argument("--self-check", action="store_true")
    args = parser.parse_args(argv)
    if args.self_check:
        return self_check()
    if not flag_on():
        print("judge_loop off")
        return 2
    if not args.pack:
        print("judge_loop: pack_missing", file=sys.stderr)
        return 2
    try:
        items = attach_databases(load_pack(args.pack), args.db_root)
        stamp_space(items, args.space_id)
        model, role = _models()
        report = run(
            items,
            stub=args.stub,
            explore_all=args.explore_all,
            iterations=args.iterations,
            max_turns=args.max_turns,
            label=args.label,
            lessons=args.lessons,
            diff_path=args.diff,
            judge_model=model,
            role=role,
            api_url=os.environ.get("DMS_API_URL") or "http://127.0.0.1:8000",
            enabled=True,
        )
    except LoopError as exc:
        print("judge_loop: " + redact(exc.code), file=sys.stderr)
        return 2
    line = redact(format_summary(report))
    print(line)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            redact(json.dumps(report, indent=2, sort_keys=True, default=str)),
            encoding="utf-8",
        )
    wrong = int(report["last"]["WRONG"]) if report.get("ran") else 0
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
