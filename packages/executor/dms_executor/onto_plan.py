"""A question as a plan over confirmed things, and the SQL that plan means (dms#284).

The model reads the question and fills this plan. It names confirmed measures, objects
and links, and accounts for every word of the question. DMS checks the plan and writes the
SQL from the confirmed definitions, through ``Ontology._resolve_path``, so a measure is
never re-invented and a join is never guessed. DMS decides nothing about what the
question means: a plan that does not hold goes back to the model once with the reason,
or is a named "not confirmed".

Outcomes of :func:`check_and_compile`:

* :class:`Compiled` - SQL plus what it used;
* :class:`NotConfirmed` - the question needs a thing no steward confirmed
  (``no_declared_measure``, ``no_declared_link``, ``no_declared_object``) or a shape a plan
  cannot hold (``cannot_plan``). Never retried: a second try would reach for the closest
  confirmed thing, and that is a wrong answer;
* :class:`Unclear` - two confirmed links fit, so the person picks;
* :class:`Fix` - the plan is malformed; the model gets the sentence and one more try.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import sqlglot
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlglot import exp

from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.onto_view import ConfirmedView, MeasureInfo
from dms_executor.ontology import LinkType, Refusal

NO_MEASURE = "no_declared_measure"
NO_LINK = "no_declared_link"
NO_OBJECT = "no_declared_object"
CANNOT_PLAN = "cannot_plan"
MAX_LIMIT = 10_000

Bucket = Literal["", "day", "week", "month", "quarter", "year"]
Op = Literal[
    "=", "<>", "<", "<=", ">", ">=", "in", "not in", "contains", "is empty", "is not empty"
]
UsedIn = Literal["measure", "by", "filter", "having", "order", "limit", "show", "need", "nothing"]
NeedKind = Literal["measure", "link", "object", "other"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Ref(_Strict):
    object: str
    property: str
    #: The link that reaches ``object``, when more than one does.
    through: str = ""


class By(Ref):
    bucket: Bucket = ""


class Filter(Ref):
    op: Op
    values: list[str | int | float | bool] = Field(default_factory=list)

    @field_validator("values", mode="before")
    @classmethod
    def _one_value(cls, raw: Any) -> Any:
        return raw if isinstance(raw, list) else [raw]


class Having(_Strict):
    measure: str
    op: Literal["=", "<>", "<", "<=", ">", ">="]
    value: float


class Order(_Strict):
    #: A measure name, or ``Object.property``.
    by: str
    direction: Literal["asc", "desc"] = "desc"


class Part(_Strict):
    words: str
    used_in: UsedIn


class Need(_Strict):
    kind: NeedKind
    words: str
    from_object: str = ""
    to_object: str = ""


class Plan(_Strict):
    measures: list[str] = Field(default_factory=list)
    #: Set instead of measures when the person wants the things themselves.
    list_object: str = ""
    show: list[Ref] = Field(default_factory=list)
    by: list[By] = Field(default_factory=list)
    filters: list[Filter] = Field(default_factory=list)
    having: list[Having] = Field(default_factory=list)
    order: list[Order] = Field(default_factory=list)
    limit: int | None = None
    question_parts: list[Part]
    needs: list[Need] = Field(default_factory=list)


@dataclass(frozen=True)
class Compiled:
    sql: str
    used: dict[str, Any]
    #: The row cut, and the output columns it is ordered on, so a tie at the cut is seen.
    limit: int | None = None
    order_columns: tuple[str, ...] = ()


@dataclass(frozen=True)
class NotConfirmed:
    reason: str
    kind: str
    words: str
    from_object: str = ""
    to_object: str = ""
    detail: str = ""


@dataclass(frozen=True)
class Unclear:
    object: str
    links: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Fix:
    message: str
    #: Set when the words for a figure are not the words of the measure the plan chose.
    #: If the model does not put that right, the person is asked.
    said: str = ""
    measures: tuple[str, ...] = ()


@dataclass(frozen=True)
class Known:
    """What the Space itself holds, to compare a plan's words with. No word list."""

    #: Shown names of confirmed objects and measures.
    names: tuple[str, ...] = ()
    #: Values its text columns store that stand in the question.
    values: tuple[str, ...] = ()


Outcome = Compiled | NotConfirmed | Unclear | Fix


def parse_plan(raw: Mapping[str, Any]) -> Plan | Fix:
    try:
        return Plan.model_validate(dict(raw))
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc") or ())
        return Fix(f"The plan is not valid at {where or 'the top'}: {first.get('msg')}.")


# ---------------------------------------------------------------- the question's words
_STRIP = re.compile(r"[\W_]+", re.UNICODE)


def _squash(text: str) -> str:
    return _STRIP.sub("", text.casefold())


def _words(text: str) -> list[str]:
    """The words of a text, folded. A script without spaces counts sign by sign."""
    out: list[str] = []
    joined = False
    for ch in text.casefold():
        if not ch.isalnum():
            joined = False
        elif joined and ch.isascii():
            out[-1] += ch
        else:
            out.append(ch)
            joined = ch.isascii()
    return out


def unaccounted(question: str, plan: Plan) -> tuple[list[str], list[str]]:
    """What the plan's account of the question left out, and what it added.

    Two counts of words are compared, the question's and the plan's. No word means
    anything here, so there is nothing to add to when a question is not understood.
    """
    asked = Counter(_words(question))
    told = Counter(w for part in plan.question_parts for w in _words(part.words))
    return list((asked - told).elements()), list((told - asked).elements())


def _holds(text: str, values: Sequence[str]) -> str | None:
    """The first of ``values`` that stands in ``text`` as a whole word or phrase.

    A code of up to three letters has to be written as it is stored: ``IN`` is a place, and
    ``in`` is not. A script without spaces has no whole words, so it is looked up as it is.
    """
    for value in values:
        want = " ".join(value.split())
        if len(_squash(want)) < 2:
            continue
        flags = re.IGNORECASE if len(want) > 3 or not want.isascii() else 0
        # ``Hotel`` is meant by "hotels": a longer value may carry up to two more letters.
        tail = r"\w{0,2}" if len(want) > 3 else ""
        whole = rf"(?<!\w){re.escape(want)}{tail}(?!\w)"
        pattern = whole if want.isascii() else re.escape(want)
        if re.search(pattern, text, flags):
            return want
    return None


def _vocabulary(measures: Sequence[MeasureInfo]) -> str:
    return " ".join(
        " ".join((m.name.replace("_", " "), m.title, m.description, m.unit, *m.synonyms))
        for m in measures
    ).casefold()


def _unsaid(words: str, vocabulary: str) -> list[str]:
    """Words that are nowhere in what the steward wrote about the measure.

    ``orders`` is ``order``. A script without spaces is looked up as it stands.
    """
    have = re.findall(r"\w+", vocabulary)
    out = []
    for word in re.findall(r"\w+", words.casefold()):
        if not word.isascii():
            found = word in vocabulary
        else:
            found = any(
                w == word
                or (min(len(w), len(word)) > 3 and (w.startswith(word) or word.startswith(w)))
                for w in have
            )
        if not found:
            out.append(word)
    return out


def _other_measure(question: str, chosen: Sequence[MeasureInfo], view: ConfirmedView) -> str:
    """A confirmed measure the question names in the steward's own words and the plan left out.

    "late orders" is not answered by "orders". A name inside a longer one that was chosen is
    not left out, and a name that is also a thing ("trips") may just be the thing.
    """
    said = [n for m in chosen for n in (m.title, m.name.replace("_", " "), *m.synonyms)]
    for m in view.measures.values():
        if m in chosen:
            continue
        for name in (m.title, m.name.replace("_", " "), *m.synonyms):
            if _holds(question, [name]) is None:
                continue
            inside = any(_holds(other, [name]) and _holds(question, [other]) for other in said)
            thing = any(_holds(name, [t]) and len(name) <= len(t) + 2 for t in view.relation_of)
            if not inside and not thing:
                return m.title
    return ""


def check_parts(
    question: str, plan: Plan, known: Known, measures: Sequence[MeasureInfo] = ()
) -> str | Fix | None:
    """Every word is accounted for, and nothing that carries meaning is waved away.

    This compares the plan's own account with the question, with the customer's data and
    with what the steward wrote. It decides nothing about what the question means.
    """
    parts = plan.question_parts
    left, added = unaccounted(question, plan)
    if added:
        return f"question_parts holds words that are not in the question: {' '.join(added)!r}."
    if left:
        return (
            f"These words of the question are not in question_parts: {' '.join(left)!r}. Say "
            "where each "
            "is used, or list it under needs."
        )
    vocabulary = _vocabulary(measures)
    for part in parts:
        text = " ".join(part.words.split())
        if part.used_in == "measure" and not _unsaid(text, vocabulary):
            continue
        if any(ch.isdigit() for ch in text) and part.used_in in {
            "nothing",
            "measure",
            "by",
            "show",
        }:
            return (
                f"{part.words!r} holds a number, so it is not used in {part.used_in} alone. Split "
                "it and say what the number does."
            )
        if part.used_in in {"nothing", "measure", "by", "order", "limit"}:
            hit = _holds(text, known.values)
            if hit and _holds(hit, known.names) is None:
                return (
                    f"{part.words!r} holds {hit!r}, which is a value in this Space's data. Filter "
                    "on it, or list it under needs."
                )
        if part.used_in == "nothing":
            hit = _holds(text, known.names)
            if hit:
                return f"{part.words!r} names {hit!r}, so it cannot be used in nothing."
    used = {p.used_in for p in parts}
    have = {
        "measure": bool(plan.measures),
        "by": bool(plan.by),
        "filter": bool(plan.filters),
        "having": bool(plan.having),
        "limit": plan.limit is not None,
        "need": bool(plan.needs),
        "order": bool(plan.order),
        "show": bool(plan.show or plan.list_object),
    }
    for name, there in have.items():
        if name in used and not there:
            return f"question_parts says words are used in {name}, but the plan has no {name}."
    for name in ("measure", "by", "filter", "having", "limit"):
        if have[name] and name not in used:
            return f"The plan has a {name} that no words of the question ask for."
    stated = [int(n) for p in parts if p.used_in == "limit" for n in re.findall(r"\d+", p.words)]
    if plan.limit is not None and stated and plan.limit not in stated:
        return f"The question says {stated[0]} but the plan's limit is {plan.limit}."
    asked = [p for p in parts if p.used_in == "having"]
    wanted = {
        Decimal(n.replace(",", ""))
        for p in asked
        for n in re.findall(r"\d[\d,]*(?:\.\d+)?", p.words)
    }
    given = {Decimal(str(h.value)) for h in plan.having}
    if wanted and not (wanted & given):
        return "The number in the question is not the number in having."
    for part in parts:
        strange = _unsaid(part.words, vocabulary) if part.used_in == "measure" else []
        if strange:
            titles = ", ".join(m.title for m in measures)
            return Fix(
                f"{', '.join(strange)!r} is not in the name or description of {titles}. In measure "
                "put only the words that name it. If the person means another figure, use needs.",
                said=" ".join(part.words.split()),
                measures=tuple(m.title for m in measures),
            )
    return None


# ---------------------------------------------------------------- compile
class _Stop(Exception):
    def __init__(self, outcome: Outcome) -> None:
        self.outcome = outcome


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _snake(text: str) -> str:
    return re.sub(r"\W+", "_", text.strip().lower()).strip("_") or "value"


def family(sql_type: str) -> str:
    """``date``, ``time`` (a moment), ``number``, ``bool`` or ``text``."""
    t = sql_type.upper()
    if t.startswith("DATE") and not t.startswith("DATETIME"):
        return "date"
    if t.startswith(("TIMESTAMP", "DATETIME")):
        return "time"
    if t.startswith(("BOOL",)):
        return "bool"
    if re.match(r"(U?(TINY|SMALL|BIG|HUGE)?INT(EGER)?|DECIMAL|NUMERIC|FLOAT|DOUBLE|REAL)", t):
        return "number"
    return "text"


@dataclass
class _Build:
    view: ConfirmedView
    grain: str
    aliases: dict[tuple[str, ...], str] = field(default_factory=dict)
    joins: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    objects: list[str] = field(default_factory=list)

    def alias(self, path: Sequence[LinkType]) -> str:
        prev = "f"
        done: tuple[str, ...] = ()
        for link in path:
            done = (*done, link.name)
            here = self.aliases.get(done)
            if here is None:
                here = f"d{len(self.aliases)}"
                self.aliases[done] = here
                on = " AND ".join(
                    f"{prev}.{_ident(a)} = {here}.{_ident(b)}"
                    for a, b in zip(link.from_columns, link.to_columns, strict=True)
                )
                rel = self.view.onto.objects[link.to_object].relation
                # Every pointer was measured: none leads nowhere. A blank one is kept by LEFT,
                # in its own empty group, so the parts still add up to the whole.
                blank = link.name in self.view.blank_links
                if blank and link is not path[-1]:
                    raise _Stop(
                        NotConfirmed(
                            CANNOT_PLAN,
                            "other",
                            self.view.title_of[path[-1].to_object],
                            detail=(
                                f"Some rows have no {self.view.title_of[link.to_object]}, so I "
                                f"cannot go through it to {self.view.title_of[path[-1].to_object]} "
                                "without losing them. I did not give a figure."
                            ),
                        )
                    )
                self.joins.append(f"{'LEFT ' if blank else ''}JOIN {rel} {here} ON {on}")
                if link.name not in self.links:
                    self.links.append(link.name)
                if link.to_object not in self.objects:
                    self.objects.append(link.to_object)
            prev = here
        return prev


def _find(names: Mapping[str, Any], raw: str) -> str | None:
    """The one name spelled like ``raw`` (case and spacing apart)."""
    want = _squash(raw)
    hits = [n for n in names if _squash(n) == want]
    return hits[0] if want and len(hits) == 1 else None


def _object(view: ConfirmedView, raw: str) -> str:
    title = _find(view.relation_of, raw)
    if title is None:
        raise _Stop(NotConfirmed(NO_OBJECT, "object", raw))
    return view.relation_of[title]


def _measure(view: ConfirmedView, raw: str) -> MeasureInfo:
    name = _find(view.measures, raw)
    if name is None:
        by_title = {m.title: m for m in view.measures.values()}
        titled = _find(by_title, raw)
        if titled is None:
            raise _Stop(NotConfirmed(NO_MEASURE, "measure", raw))
        return by_title[titled]
    return view.measures[name]


def _path(build: _Build, relation: str, through: str) -> list[LinkType]:
    view = build.view
    via: dict[str, str] = {}
    if through.strip():
        ref = _find(view.links, through)
        if ref is None:
            raise _Stop(
                NotConfirmed(
                    NO_LINK,
                    "link",
                    through,
                    view.title_of[build.grain],
                    view.title_of[relation],
                )
            )
        link = view.onto.links[view.links[ref].name]
        via = {link.to_object: link.name}
    got = view.onto._resolve_path(build.grain, relation, via or None)
    if isinstance(got, list):
        return got
    if isinstance(got, Refusal) and got.reason == "ambiguous_path":
        raise _Stop(_unclear(view, build.grain, relation))
    if isinstance(got, Refusal) and got.reason in {"unused_via", "unknown_link"}:
        raise _Stop(
            Fix(
                f"through {through!r} does not lead from {view.title_of[build.grain]} to "
                f"{view.title_of[relation]}."
            )
        )
    raise _Stop(
        NotConfirmed(
            NO_LINK,
            "link",
            view.title_of[relation],
            view.title_of[build.grain],
            view.title_of[relation],
        )
    )


def _unclear(view: ConfirmedView, grain: str, relation: str) -> Unclear:
    """The confirmed links a person can choose between, on any route from the grain."""
    routes = view.onto._all_paths(grain, relation)
    names: list[str] = []
    for path in routes:
        # The first link the routes do not all share is what tells them apart.
        for link in path:
            if not all(link in other for other in routes) and link.name not in names:
                names.append(link.name)
                break
    found = []
    for name in names:
        info = view.link_of(name)
        if info is not None:
            found.append((info.ref, info.title))
    return Unclear(view.title_of[relation], tuple(found))


def _column(view: ConfirmedView, relation: str, raw: str) -> tuple[str, str]:
    cols = view.columns[relation]
    hit = next((c for c in cols if c.casefold() == raw.strip().casefold()), None)
    if hit is None:
        raise _Stop(
            Fix(f"{view.title_of[relation]} has no property {raw!r}. It has: {', '.join(cols)}.")
        )
    return hit, cols[hit]


def _day(raw: Any) -> date:
    text = str(raw).strip()
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    raise _Stop(Fix(f"{text!r} is not a date. Write dates as YYYY-MM-DD."))


def _moment(raw: Any) -> datetime | None:
    text = str(raw).strip()
    if len(text) <= 10:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        raise _Stop(Fix(f"{text!r} is not a time. Write YYYY-MM-DD HH:MM:SS.")) from None


def _number(raw: Any) -> str:
    try:
        value = Decimal(str(raw).replace(",", "").strip())
    except InvalidOperation:
        raise _Stop(Fix(f"{raw!r} is not a number.")) from None
    if isinstance(raw, bool) or not value.is_finite():
        raise _Stop(Fix(f"{raw!r} is not a number."))
    return format(value, "f")


def _predicate(expr: str, kind: str, name: str, op: str, values: Sequence[Any]) -> str:
    if op in {"is empty", "is not empty"}:
        return f"{expr} IS {'NOT ' if op == 'is not empty' else ''}NULL"
    if not values:
        raise _Stop(Fix(f"The filter on {name} has no value."))
    if op not in {"in", "not in"} and len(values) != 1:
        raise _Stop(Fix(f"The filter on {name} takes one value for {op}."))
    if op == "contains":
        if kind != "text":
            raise _Stop(Fix(f"{name} is not text, so contains does not apply."))
        safe = str(values[0]).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"{expr} ILIKE {_text('%' + safe + '%')} ESCAPE '\\'"
    if kind == "time":
        return _time_predicate(expr, name, op, values)
    if kind == "text" and op in {"<", "<=", ">", ">="}:
        raise _Stop(Fix(f"{name} is stored as text, so {op} would compare letters, not amounts."))
    if kind == "date":
        literals = [f"DATE '{_day(v).isoformat()}'" for v in values]
    elif kind == "number":
        literals = [_number(v) for v in values]
    elif kind == "bool":
        spelled = {"true": "TRUE", "yes": "TRUE", "false": "FALSE", "no": "FALSE"}
        literals = [spelled.get(str(v).strip().lower(), "") for v in values]
        if not all(literals):
            raise _Stop(Fix(f"{name} is true or false."))
    else:
        literals = [_text(str(v)) for v in values]
    if op == "in":
        return f"{expr} IN ({', '.join(literals)})"
    if op == "not in":
        # A blank is not one of the values, so it stays in. SQL alone would drop it.
        return f"({expr} NOT IN ({', '.join(literals)}) OR {expr} IS NULL)"
    if op == "<>":
        return f"({expr} <> {literals[0]} OR {expr} IS NULL)"
    return f"{expr} {op} {literals[0]}"


def _time_predicate(expr: str, name: str, op: str, values: Sequence[Any]) -> str:
    """A day against a moment means the whole day: ``<= 31 March`` keeps its afternoon."""
    if op in {"in", "not in"}:
        if len(values) != 1:
            raise _Stop(Fix(f"Filter {name} with a from and a to date, not a list of days."))
        op = "=" if op == "in" else "<>"
    exact = _moment(values[0])
    if exact is not None:
        if op == "<>":
            return f"({expr} <> TIMESTAMP '{exact.isoformat(' ')}' OR {expr} IS NULL)"
        return f"{expr} {op} TIMESTAMP '{exact.isoformat(' ')}'"
    day = _day(values[0])
    start, end = f"DATE '{day}'", f"DATE '{day + timedelta(days=1)}'"
    return {
        "=": f"({expr} >= {start} AND {expr} < {end})",
        "<>": f"({expr} < {start} OR {expr} >= {end} OR {expr} IS NULL)",
        "<": f"{expr} < {start}",
        "<=": f"{expr} < {end}",
        ">": f"{expr} >= {end}",
        ">=": f"{expr} >= {start}",
    }[op]


def _on_fact(expression: str) -> str:
    """The confirmed expression with every column named on the fact row."""
    tree = sqlglot.parse_one(expression, read=SERVING_DIALECT)
    for col in tree.find_all(exp.Column):
        col.set("table", exp.to_identifier("f"))
    return tree.sql(dialect=SERVING_DIALECT, comments=False)


def check_and_compile(question: str, plan: Plan, view: ConfirmedView, known: Known) -> Outcome:
    """The one door from a plan to SQL. Nothing here reads the question's meaning."""
    if plan.needs:
        # Named by the model. A thing we did confirm is a mistake it can correct.
        need = min(plan.needs, key=lambda n: ("measure", "link", "object", "other").index(n.kind))
        if need.kind == "measure" and any(
            _squash(need.words) in {_squash(m.name), _squash(m.title)}
            for m in view.measures.values()
        ):
            return Fix(f"{need.words!r} is a confirmed measure. Use it in measures.")
        reason = {"measure": NO_MEASURE, "link": NO_LINK, "object": NO_OBJECT}.get(
            need.kind, CANNOT_PLAN
        )
        return NotConfirmed(reason, need.kind, need.words, need.from_object, need.to_object)
    measures: list[MeasureInfo] = []
    try:
        measures = [_measure(view, m) for m in plan.measures]
        for ref in (*plan.show, *plan.by, *plan.filters):
            _object(view, ref.object)
        if bool(measures) == bool(plan.list_object.strip()):
            got: Outcome = Fix("Give measures for a figure, or list_object for a list. Not both.")
        else:
            got = _figures(plan, view, measures) if measures else _list(plan, view)
    except _Stop as stop:
        got = stop.outcome
    # Not confirmed stays not confirmed, whatever else the plan got wrong.
    if isinstance(got, NotConfirmed | Unclear):
        return got
    left_out = _other_measure(question, measures, view) if measures else ""
    if left_out and not isinstance(got, Fix):
        return Fix(f"The question names the confirmed measure {left_out!r}. Use it, or use needs.")
    wrong = check_parts(question, plan, known, measures)
    if isinstance(got, Fix) or wrong is None:
        return got
    return Fix(wrong) if isinstance(wrong, str) else wrong


def _expr(build: _Build, ref: Ref) -> tuple[str, str, str]:
    relation = _object(build.view, ref.object)
    column, sql_type = _column(build.view, relation, ref.property)
    alias = build.alias(_path(build, relation, ref.through))
    return f"{alias}.{_ident(column)}", column, family(sql_type)


def _label(build: _Build, ref: Ref, column: str, taken: set[str]) -> str:
    names = [_snake(column), f"{_snake(ref.object)}_{_snake(column)}"]
    if ref.through.strip():
        names.append(f"{_snake(ref.through.rsplit('.', 1)[-1])}_{_snake(column)}")
    for name in names:
        if name not in taken:
            taken.add(name)
            return name
    raise _Stop(Fix(f"{ref.object}.{ref.property} is in the plan twice."))


def _wheres(build: _Build, plan: Plan) -> list[str]:
    out = []
    for f in plan.filters:
        expr, column, kind = _expr(build, f)
        out.append(_predicate(expr, kind, f"{f.object}.{column}", f.op, f.values))
    return out


def _as_of(build: _Build, plan: Plan, measure: MeasureInfo) -> str | None:
    """A count of what is there on a date is taken on one date, never added over dates."""
    if not measure.as_of:
        return None
    same = measure.as_of.casefold()

    def on_it(ref: Ref) -> bool:
        return (
            _object(build.view, ref.object) == build.grain
            and not ref.through.strip()
            and ref.property.strip().casefold() == same
        )

    buckets = [b.bucket for b in plan.by if on_it(b)]
    fixed = [f for f in plan.filters if on_it(f)]
    kind = family(
        next(t for c, t in build.view.columns[build.grain].items() if c.casefold() == same)
    )
    if any(f.op == "=" for f in fixed) or any(
        b == "" or (b == "day" and kind == "date") for b in buckets
    ):
        return None
    if buckets or fixed:
        raise _Stop(
            Fix(
                f"{measure.title} is what is there on one {measure.as_of}. Filter "
                f"{measure.as_of} with =, or group by it with no bucket, or leave it out for the "
                "latest one."
            )
        )
    column = _ident(measure.as_of)
    rel = build.view.onto.objects[build.grain].relation
    return f"f.{column} = (SELECT MAX({column}) FROM {rel})"


def _figures(plan: Plan, view: ConfirmedView, measures: Sequence[MeasureInfo]) -> Outcome:
    grains = {m.relation for m in measures}
    if len(grains) > 1:
        names = " and ".join(m.title for m in measures)
        return NotConfirmed(
            CANNOT_PLAN,
            "other",
            names,
            detail=(
                f"{names} are counted on different things "
                f"({', '.join(sorted(view.title_of[g] for g in grains))}), so ask for them one "
                "at a time."
            ),
        )
    if len({m.name for m in measures}) != len(measures):
        return Fix("A measure is in the plan twice.")
    if plan.show:
        return Fix("show is for a list. Group a figure with by.")
    build = _Build(view, measures[0].relation)
    build.objects.append(build.grain)
    selects: list[str] = []
    groups: list[str] = []
    orderable: dict[str, tuple[str, str]] = {}
    taken = {_snake(m.name) for m in measures}
    for by in plan.by:
        expr, column, kind = _expr(build, by)
        label = _label(build, by, column, taken)
        if by.bucket:
            if kind not in {"date", "time"}:
                return Fix(f"{by.object}.{column} is not a date, so it has no {by.bucket}.")
            expr = f"CAST(DATE_TRUNC('{by.bucket}', {expr}) AS DATE)"
        selects.append(f"{expr} AS {_ident(label)}")
        groups.append(expr)
        orderable[_squash(f"{by.object}.{by.property}")] = (expr, label)
    wheres = _wheres(build, plan)
    stamps = {m.as_of for m in measures}
    if len(stamps) > 1:
        return NotConfirmed(
            CANNOT_PLAN,
            "other",
            " and ".join(m.title for m in measures),
            detail="One is counted on a date and the other is not, so ask for them one at a time.",
        )
    latest = _as_of(build, plan, measures[0])
    if latest:
        wheres.append(latest)
    aggs = {m.name: _on_fact(m.expression) for m in measures}
    selects += [f"{aggs[m.name]} AS {_ident(_snake(m.name))}" for m in measures]
    havings = []
    for h in plan.having:
        measure = _measure(view, h.measure)
        if measure.name not in aggs:
            return Fix(f"having names {measure.title}, so put it in measures too.")
        if not groups:
            return Fix("having needs a by.")
        havings.append(f"{aggs[measure.name]} {h.op} {_number(h.value)}")
    orders: list[str] = []
    order_columns: list[str] = []
    for o in plan.order:
        hit = orderable.get(_squash(o.by))
        if hit is None:
            by_measure = _measure(view, o.by) if "." not in o.by else None
            if by_measure is None or by_measure.name not in aggs:
                return Fix(f"order names {o.by!r}, which is not in the plan.")
            hit = (aggs[by_measure.name], _snake(by_measure.name))
        orders.append(f"{hit[0]} {o.direction.upper()} NULLS LAST")
        order_columns.append(hit[1])
    if plan.limit is not None and not groups:
        return Fix("limit needs a by.")
    if plan.limit is not None and not orders:
        return Fix("limit needs an order, or which rows are kept is chance.")
    rel = view.onto.objects[build.grain].relation
    sql = f"SELECT {', '.join(selects)}\nFROM {rel} f"
    sql += "".join(f"\n{j}" for j in build.joins)
    if wheres:
        sql += "\nWHERE " + "\n  AND ".join(wheres)
    if groups:
        sql += "\nGROUP BY " + ", ".join(groups)
    if havings:
        sql += "\nHAVING " + " AND ".join(havings)
    sql += _tail(orders, groups, plan.limit)
    used = _used(build, measures, latest is not None)
    return Compiled(sql, used, plan.limit, tuple(order_columns))


def _tail(orders: Sequence[str], ties: Sequence[str], limit: int | None) -> str:
    out = ""
    # The group keys break a tie, so the same question keeps the same rows.
    rest = [f"{t} ASC" for t in ties if not any(o.startswith(f"{t} ") for o in orders)]
    if orders or rest:
        out += "\nORDER BY " + ", ".join([*orders, *rest])
    if limit is not None:
        if not 0 < limit <= MAX_LIMIT:
            raise _Stop(Fix(f"limit must be between 1 and {MAX_LIMIT}."))
        out += f"\nLIMIT {limit}"
    return out


def _list(plan: Plan, view: ConfirmedView) -> Outcome:
    if plan.by or plan.having:
        return Fix("A list has no by and no having. Use show, filters, order and limit.")
    build = _Build(view, _object(view, plan.list_object))
    build.objects.append(build.grain)
    obj = view.onto.objects[build.grain]
    title = view.title_of[build.grain]
    refs: list[Ref] = list(plan.show)
    for o in plan.order:
        name, dot, prop = o.by.rpartition(".")
        if not dot:
            return Fix(f"order names {o.by!r}. In a list, order by Object.property.")
        if _squash(o.by) not in {_squash(f"{r.object}.{r.property}") for r in refs}:
            refs.append(Ref(object=name, property=prop))
    own = {
        r.property.strip().casefold()
        for r in refs
        if not r.through.strip() and _object(view, r.object) == build.grain
    }
    # The key goes in, so two things with one name are two rows a person can tell apart.
    keys = [Ref(object=title, property=k) for k in obj.key if k.casefold() not in own]
    selects: list[str] = []
    taken: set[str] = set()
    orderable: dict[str, tuple[str, str]] = {}
    for ref in [*keys, *refs]:
        expr, column, _kind = _expr(build, ref)
        label = _label(build, ref, column, taken)
        selects.append(f"{expr} AS {_ident(label)}")
        orderable.setdefault(_squash(f"{ref.object}.{ref.property}"), (expr, label))
    wheres = _wheres(build, plan)
    hits = [(orderable[_squash(o.by)], o.direction) for o in plan.order]
    orders = [f"{expr} {way.upper()} NULLS LAST" for (expr, _), way in hits]
    if plan.limit is not None and not orders:
        return Fix("limit needs an order, or which rows are kept is chance.")
    sql = f"SELECT {', '.join(selects)}\nFROM {obj.relation} f"
    sql += "".join(f"\n{j}" for j in build.joins)
    if wheres:
        sql += "\nWHERE " + "\n  AND ".join(wheres)
    sql += _tail(orders, [f"f.{_ident(k)}" for k in obj.key], plan.limit)
    cut = tuple(label for (_, label), _way in hits)
    return Compiled(sql, _used(build, (), False), plan.limit, cut)


def _used(build: _Build, measures: Sequence[MeasureInfo], latest: bool) -> dict[str, Any]:
    """What the answer rests on, by the steward's names."""
    view = build.view
    links = []
    for name in build.links:
        link, info = view.onto.links[name], view.link_of(name)
        links.append(
            {
                "from": view.title_of[link.from_object],
                "to": view.title_of[link.to_object],
                "on": ", ".join(link.from_columns),
                "title": info.title if info else "",
            }
        )
    return {
        "objects": [{"title": view.title_of[o]} for o in build.objects],
        "links": links,
        "measures": [
            {
                "title": m.title,
                "description": m.description,
                "formula": m.expression,
                "counted_on": view.title_of[m.relation],
                "latest": m.as_of if latest else "",
            }
            for m in measures
        ],
    }
