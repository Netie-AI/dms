"""Changing DMS's own objects: checked, all or nothing, approved, undoable.

dms#280 (create, change, link rules, one transaction), dms#285 (rules as data) and dms#286
(registered functions over several objects). ``DMS_ONTO_ACTIONS`` defaults off; only the
exact digit 1 turns it on. DR-0008 is still *proposed*: a steward approves every run,
nothing applies itself, and only two DMS-owned tables are written
(``dms.onto_things``, ``dms.onto_runs``). A customer's system is never written, and this
module cannot reach one: it reads a source row only through the ``Source`` it is handed.

What an object may hold is declared on the confirmed object type
(``own_properties``, ``rules``). A property that comes from the customer's table is
read-only here. Types with no table (``own: true``) live in DMS alone and can be created.

A request is a list of steps. :func:`plan` walks them over a copy and either refuses with a
named reason or gives every change, before and after. The plan is stored; :func:`apply`
plans again on today's state, refuses if anything moved, and writes all rows, one audit row
and the run in one transaction. The Cortex ledger entry (the one ledger) is appended inside
it, so no entry means no write. :func:`undo` plans the way back, and is approved like
anything else.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from uuid import UUID, uuid4

FLAG = "DMS_ONTO_ACTIONS"
MAX_OBJECTS = 500
TEXT_MAX = 2000
TYPES = ("text", "number", "date", "yes_no", "link")
#: The whole operator list (dms#285). Nothing here is evaluated as code.
OPS = ("=", "<>", "<", "<=", ">", ">=", "in", "not in", "is empty", "is not empty")
ACTIONS = ("create", "change", "link", "unlink")


def enabled() -> bool:
    """True only for the exact string ``1``."""
    return os.environ.get(FLAG) == "1"


class ActionRefused(ValueError):
    """Nothing was written. ``code`` is stable (``rule:<name>`` for a rule)."""

    def __init__(self, code: str, text: str) -> None:
        super().__init__(text)
        self.code = code


# ---------------------------------------------------------------- what is declared
@dataclass(frozen=True)
class Prop:
    name: str
    type: str
    title: str = ""
    required: bool = False
    min: float | None = None
    max: float | None = None
    choices: tuple[str, ...] = ()
    #: For ``link``: the object type it points to, and whether only one may point there.
    to: str = ""
    one_to_one: bool = False


@dataclass(frozen=True)
class Rule:
    """Refuses the whole request when every ``block_when`` condition holds."""

    name: str
    text: str
    on: tuple[str, ...]
    block_when: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True)
class ObjectType:
    name: str
    title: str
    key: tuple[str, ...]
    #: Columns of the customer's table. Empty for a type of our own.
    source: tuple[str, ...] = ()
    own: bool = False
    props: Mapping[str, Prop] = field(default_factory=dict)
    rules: tuple[Rule, ...] = ()
    item_id: str = ""


@dataclass(frozen=True)
class SourceLink:
    """A confirmed link in the customer's data, so a function can find the parts of a thing."""

    ref: str
    child: str
    column: str
    parent: str


class Source(Protocol):
    """Read-only sight of the customer's rows. There is no write on it."""

    def row(self, kind: ObjectType, key: Mapping[str, str]) -> dict[str, Any] | None: ...

    def children(self, link: SourceLink, parent_key: str) -> list[dict[str, str]]: ...


@dataclass(frozen=True)
class Catalog:
    types: Mapping[str, ObjectType]
    links: Sequence[SourceLink] = ()

    def find(self, title: str) -> ObjectType:
        want = str(title or "").strip().casefold()
        for kind in self.types.values():
            if kind.title.casefold() == want:
                return kind
        raise ActionRefused("type_not_defined", f"{title!r} is not a confirmed thing here.")


def declare(
    payload: Mapping[str, Any], *, item_id: str, title: str, columns: Sequence[str]
) -> ObjectType:
    """An object type with its own properties and rules, or a refusal naming what is wrong.

    A rule that names something undeclared is refused here, when it is written, not when a
    person is waiting on it.
    """
    key = tuple(str(k) for k in payload.get("key") or ())
    if not key:
        raise ActionRefused("key_required", f"{title} has no key.")
    source = tuple(str(c) for c in columns)
    props: dict[str, Prop] = {}
    for raw in payload.get("own_properties") or []:
        prop = _prop(raw)
        if prop.name in props or prop.name.casefold() in {c.casefold() for c in (*source, *key)}:
            raise ActionRefused("property_taken", f"{title} already has {prop.name}.")
        props[prop.name] = prop
    known = {*props, *source, *key}
    rules: list[Rule] = []
    for raw in payload.get("rules") or []:
        rule = _rule(raw, known)
        if rule.name in {r.name for r in rules}:
            raise ActionRefused("rule_taken", f"There are two rules called {rule.name}.")
        rules.append(rule)
    return ObjectType(
        name=str(payload.get("name") or title),
        title=title,
        key=key,
        source=source,
        own=bool(payload.get("own")),
        props=props,
        rules=tuple(rules),
        item_id=item_id,
    )


def _name(raw: Any, what: str) -> str:
    name = str(raw or "").strip()
    if not name.replace("_", "a").isalnum() or not name[:1].isalpha() or len(name) > 64:
        raise ActionRefused(f"{what}_name_invalid", f"{name!r} is not a usable name.")
    return name


def _prop(raw: Any) -> Prop:
    if not isinstance(raw, Mapping):
        raise ActionRefused("property_invalid", "A property is not readable.")
    extra = set(raw) - set(Prop.__dataclass_fields__)
    kind = str(raw.get("type") or "")
    if extra or kind not in TYPES or (kind == "link") != bool(raw.get("to")):
        raise ActionRefused("property_invalid", f"{raw.get('name')!r} is not a usable property.")
    low, high = raw.get("min"), raw.get("max")
    if any(
        v is not None and (kind != "number" or not isinstance(v, int | float)) for v in (low, high)
    ):
        raise ActionRefused("property_invalid", "Only a number has a lowest and highest value.")
    return Prop(
        name=_name(raw.get("name"), "property"),
        type=kind,
        title=str(raw.get("title") or ""),
        required=bool(raw.get("required")),
        min=low,
        max=high,
        choices=tuple(str(c) for c in raw.get("choices") or ()),
        to=str(raw.get("to") or ""),
        one_to_one=bool(raw.get("one_to_one")),
    )


def _rule(raw: Any, known: set[str]) -> Rule:
    if not isinstance(raw, Mapping) or set(raw) - {"name", "text", "on", "block_when"}:
        raise ActionRefused("rule_invalid", "A rule is not readable.")
    name = _name(raw.get("name"), "rule")
    on = tuple(str(a) for a in raw.get("on") or ACTIONS)
    if set(on) - set(ACTIONS):
        raise ActionRefused("rule_invalid", f"The rule {name} is on an action that does not exist.")
    conds = raw.get("block_when") or []
    if not isinstance(conds, list) or not conds:
        raise ActionRefused("rule_invalid", f"The rule {name} has no condition.")
    for cond in conds:
        if not isinstance(cond, Mapping) or cond.get("op") not in OPS:
            raise ActionRefused("rule_operator_unknown", f"The rule {name} uses an unknown check.")
        empty = cond["op"] in {"is empty", "is not empty"}
        if set(cond) - {"left", "op", "right"} or "left" not in cond or empty == ("right" in cond):
            raise ActionRefused(
                "rule_invalid", f"The rule {name} has a condition that is not whole."
            )
        for side in ("left", "right"):
            _operand(name, cond.get(side), known, literal=side == "right")
    return Rule(name, str(raw.get("text") or ""), on, tuple(dict(c) for c in conds))


def _operand(rule: str, side: Any, known: set[str], *, literal: bool) -> None:
    if side is None:
        return
    if not isinstance(side, Mapping) or len(side) != 1:
        raise ActionRefused("rule_invalid", f"The rule {rule} has a side that is not readable.")
    kind, value = next(iter(side.items()))
    if kind == "value" and literal:
        return
    if kind not in {"property", "before"} or value not in known:
        raise ActionRefused(
            "rule_property_unknown", f"The rule {rule} names {value!r}, which is not declared."
        )


# ---------------------------------------------------------------- the plan
@dataclass(frozen=True)
class Row:
    type: str
    key: dict[str, str]
    props: dict[str, Any]
    version: int
    removed: bool = False


@dataclass(frozen=True)
class Change:
    type: str
    title: str
    key: dict[str, str]
    #: DMS's own values before and after. ``None`` before is "not there yet".
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    version: int

    def public(self) -> dict[str, Any]:
        names = sorted({*(self.before or {}), *(self.after or {})})
        fields = [
            {"name": n, "before": (self.before or {}).get(n), "after": (self.after or {}).get(n)}
            for n in names
        ]
        return {**asdict(self), "fields": [f for f in fields if f["before"] != f["after"]]}


@dataclass(frozen=True)
class Run:
    id: str
    space_id: str
    status: str  # waiting | applied | refused | declined
    request: dict[str, Any]
    changes: list[dict[str, Any]]
    actor: str
    created_at: str
    reason: str = ""
    reason_text: str = ""
    approval_ref: str = ""
    decided_at: str = ""
    entry_id: str = ""
    undo_of: str = ""
    undone_by: str = ""


def key_text(key: Mapping[str, Any]) -> str:
    return json.dumps({k: str(key[k]) for k in sorted(key)}, separators=(",", ":"))


def digest(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


class _Work:
    """The state while a request is walked: a copy, so a refusal leaves no trace."""

    def __init__(self, catalog: Catalog, store: Things, source: Source, space: str) -> None:
        self.catalog, self.store, self.source, self.space = catalog, store, source, space
        self.rows: dict[tuple[str, str], Row | None] = {}
        self.start: dict[tuple[str, str], Row | None] = {}
        self.created: set[tuple[str, str]] = set()

    def key(self, kind: ObjectType, raw: Any) -> dict[str, str]:
        given = raw if isinstance(raw, Mapping) else {}
        if set(given) != set(kind.key) or any(not str(v or "").strip() for v in given.values()):
            raise ActionRefused("key_required", f"{kind.title} needs {', '.join(kind.key)}.")
        key = {k: str(given[k]).strip() for k in kind.key}
        from dms_core.control_plane.action_types import KEY_VALUE_MAX, mask_text

        for value in key.values():
            # DR-0008 item 9: a key is copied to the ledger as it is, so it is never personal.
            if len(value) > KEY_VALUE_MAX or mask_text(value) != value:
                raise ActionRefused("key_value_invalid", "That key cannot be used.")
        return key

    def own(self, kind: ObjectType, key: Mapping[str, str]) -> Row | None:
        at = (kind.name, key_text(key))
        if at not in self.rows:
            self.rows[at] = self.start[at] = self.store.get(self.space, *at)
        return self.rows[at]

    def live(self, kind: ObjectType, key: Mapping[str, str]) -> dict[str, Any] | None:
        """All its values as they stand: the customer's row with DMS's own laid beside it."""
        row = self.own(kind, key)
        mine = dict(row.props) if row is not None and not row.removed else None
        if kind.own:
            return None if mine is None else {**key, **mine}
        theirs = self.source.row(kind, key)
        return None if theirs is None else {**theirs, **(mine or {})}

    def put(self, kind: ObjectType, key: dict[str, str], props: dict[str, Any]) -> None:
        old = self.own(kind, key)
        self.rows[(kind.name, key_text(key))] = Row(
            kind.name, key, props, old.version if old else 0
        )
        if len(self.rows) > MAX_OBJECTS:
            raise ActionRefused("too_many", f"One request may touch at most {MAX_OBJECTS} things.")


def plan(
    request: Mapping[str, Any], catalog: Catalog, store: Things, source: Source, space: str
) -> list[Change]:
    """Every change the request makes, or :class:`ActionRefused`. Writes nothing."""
    steps = request.get("steps")
    if not isinstance(steps, list) or not steps or set(request) - {"steps", "function"}:
        raise ActionRefused("request_invalid", "There is nothing to do in that request.")
    work = _Work(catalog, store, source, space)
    for step in steps:
        if not isinstance(step, Mapping):
            raise ActionRefused("request_invalid", "A step is not readable.")
        _step(work, step)
    changes = []
    for at, row in work.rows.items():
        first = work.start[at]
        before = None if first is None or first.removed else first.props
        after = None if row is None or row.removed else row.props
        if before != after and row is not None:
            kind = catalog.types[row.type]
            changes.append(
                Change(row.type, kind.title, row.key, before, after, first.version if first else 0)
            )
    if not changes:
        raise ActionRefused("nothing_changes", "It is like that already.")
    return changes


_STEP = {
    "create": {"action", "type", "key", "set"},
    "change": {"action", "type", "key", "set"},
    "link": {"action", "type", "key", "link", "to"},
    "unlink": {"action", "type", "key", "link"},
}


def _step(work: _Work, step: Mapping[str, Any]) -> None:
    action = str(step.get("action") or "")
    if action not in _STEP or set(step) - _STEP[action]:
        raise ActionRefused("request_invalid", "A step is not readable.")
    kind = work.catalog.find(str(step.get("type") or ""))
    key = work.key(kind, step.get("key"))
    at = (kind.name, key_text(key))
    now = work.live(kind, key)
    if action == "create":
        if not kind.own:
            raise ActionRefused(
                "source_type_read_only",
                f"{kind.title} comes from your own system. Add it there, and DMS will see it.",
            )
        if now is not None:
            raise ActionRefused("duplicate_key", f"There is already a {kind.title} with that key.")
        props = _values(work, kind, step.get("set") or {}, {})
        missing = [
            p.title or p.name for p in kind.props.values() if p.required and p.name not in props
        ]
        if missing:
            raise ActionRefused("property_required", f"{', '.join(missing)} is needed.")
        work.created.add(at)
        before: dict[str, Any] = {}
    else:
        if at in work.created:
            raise ActionRefused(
                "created_in_same_action", f"Set it when the {kind.title} is created, not after."
            )
        if now is None:
            raise ActionRefused("object_not_found", f"There is no {kind.title} with that key.")
        before = now
        row = work.own(kind, key)
        mine = dict(row.props) if row is not None and not row.removed else {}
        if action == "change":
            props = _values(work, kind, step.get("set") or {}, mine)
        else:
            props = _linked(work, kind, key, mine, step, action)
    work.put(kind, key, props)
    _rules(kind, action, before, work.live(kind, key) or {})


def _values(work: _Work, kind: ObjectType, given: Any, mine: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(given, Mapping):
        raise ActionRefused("request_invalid", "The new values are not readable.")
    out = dict(mine)
    for name, raw in given.items():
        prop = kind.props.get(str(name))
        if prop is None:
            if str(name) in (*kind.source, *kind.key):
                raise ActionRefused(
                    "source_property_read_only",
                    f"{name} comes from your own system, so DMS does not change it.",
                )
            raise ActionRefused("property_not_defined", f"{kind.title} has no {name}.")
        if prop.type == "link":
            raise ActionRefused("use_link", f"{name} is a link. Use link or unlink.")
        value = _value(prop, raw)
        if value is None:
            if prop.required:
                raise ActionRefused("property_required", f"{prop.title or name} is needed.")
            out.pop(prop.name, None)
        else:
            out[prop.name] = value
    return out


def _value(prop: Prop, raw: Any) -> Any:
    name = prop.title or prop.name

    def bad(text: str) -> ActionRefused:
        return ActionRefused("value_invalid", f"{name} {text}")

    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if prop.type == "number":
        try:
            value = Decimal(str(raw).replace(",", "").strip())
        except InvalidOperation:
            raise bad("has to be a number.") from None
        if isinstance(raw, bool) or not value.is_finite():
            raise bad("has to be a number.")
        if prop.min is not None and value < Decimal(str(prop.min)):
            raise bad(f"cannot be below {prop.min:g}.")
        if prop.max is not None and value > Decimal(str(prop.max)):
            raise bad(f"cannot be above {prop.max:g}.")
        return int(value) if value == value.to_integral_value() else float(value)
    if prop.type == "yes_no":
        if not isinstance(raw, bool):
            raise bad("is yes or no.")
        return raw
    text = str(raw).strip()
    if prop.type == "date":
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            raise bad("has to be a date, like 2026-03-31.") from None
    if len(text) > TEXT_MAX:
        raise bad("is too long.")
    if prop.choices and text not in prop.choices:
        raise bad(f"has to be one of {', '.join(prop.choices)}.")
    return text


def _linked(
    work: _Work,
    kind: ObjectType,
    key: dict[str, str],
    mine: dict[str, Any],
    step: Mapping[str, Any],
    action: str,
) -> dict[str, Any]:
    """Set or clear the pointer the child holds, so a child can never have two parents."""
    prop = kind.props.get(str(step.get("link") or ""))
    if prop is None or prop.type != "link":
        raise ActionRefused("link_not_defined", f"{kind.title} has no link {step.get('link')!r}.")
    if action == "unlink":
        if prop.name not in mine:
            raise ActionRefused("not_linked", "It is not linked to anything there.")
        return {k: v for k, v in mine.items() if k != prop.name}
    if prop.name in mine:
        raise ActionRefused(
            "already_linked", f"This {kind.title} is linked already. Unlink it first."
        )
    parent = work.catalog.find(prop.to)
    to = work.key(parent, step.get("to"))
    if work.live(parent, to) is None:
        raise ActionRefused("object_not_found", f"There is no {parent.title} with that key.")
    value = key_text(to)
    if prop.one_to_one:
        held = {
            key_text(r.key)
            for r in work.store.all(work.space, kind.name)
            if (kind.name, key_text(r.key)) not in work.rows and r.props.get(prop.name) == value
        } | {
            k
            for (t, k), r in work.rows.items()
            if t == kind.name
            and r is not None
            and not r.removed
            and r.props.get(prop.name) == value
        }
        if held - {key_text(key)}:
            raise ActionRefused(
                "cardinality", f"That {parent.title} already has a {kind.title}, and may have one."
            )
    return {**mine, prop.name: value}


# ---------------------------------------------------------------- rules (dms#285)
def _rules(
    kind: ObjectType, action: str, before: Mapping[str, Any], after: Mapping[str, Any]
) -> None:
    for rule in kind.rules:
        if action not in rule.on:
            continue
        if all(_holds(rule, cond, before, after) for cond in rule.block_when):
            raise ActionRefused(
                f"rule:{rule.name}", rule.text or f"The rule {rule.name} stops this."
            )


def _holds(
    rule: Rule, cond: Mapping[str, Any], before: Mapping[str, Any], after: Mapping[str, Any]
) -> bool:
    def read(side: Any) -> Any:
        kind, value = next(iter(side.items()))
        return value if kind == "value" else (after if kind == "property" else before).get(value)

    op, left = cond["op"], read(cond["left"])
    if op in {"is empty", "is not empty"}:
        return (left is None or left == "") == (op == "is empty")
    right = read(cond["right"])
    if op in {"in", "not in"}:
        options = [str(x) for x in right] if isinstance(right, list | tuple) else [str(right)]
        return (str(left) in options) == (op == "in")
    if left is None or right is None:
        # A check with a side missing cannot pass, so it stops the request.
        return True
    a, b = _pair(rule, left, right)
    return {
        "=": a == b,
        "<>": a != b,
        "<": a < b,
        "<=": a <= b,
        ">": a > b,
        ">=": a >= b,
    }[op]


def _pair(rule: Rule, left: Any, right: Any) -> tuple[Any, Any]:
    if isinstance(left, bool) or isinstance(right, bool):
        return str(left).lower(), str(right).lower()
    try:
        return Decimal(str(left)), Decimal(str(right))
    except InvalidOperation:
        pass
    texts = [v.isoformat()[:10] if isinstance(v, date) else str(v) for v in (left, right)]
    return texts[0], texts[1]


# ---------------------------------------------------------------- functions (dms#286)
@dataclass(frozen=True)
class Function:
    name: str
    version: str
    title: str
    parameters: tuple[str, ...]
    steps: Callable[[_Work, Mapping[str, Any]], list[dict[str, Any]]]


def _set_with_parts(work: _Work, p: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Set one value on a thing and on every part that points to it."""
    parent = work.catalog.find(str(p["type"]))
    key = work.key(parent, p["key"])
    if work.live(parent, key) is None:
        raise ActionRefused("object_not_found", f"There is no {parent.title} with that key.")
    value = {str(p["property"]): p["value"]}
    steps = [{"action": "change", "type": parent.title, "key": key, "set": value}]
    ref = str(p["link"])
    link = next((x for x in work.catalog.links if x.ref == ref and x.parent == parent.name), None)
    if link is not None:
        child = work.catalog.types.get(link.child)
        if child is None or len(key) != 1:
            raise ActionRefused("link_not_defined", "Its parts are not a confirmed thing.")
        keys = work.source.children(link, next(iter(key.values())))
    else:
        title, _, name = ref.rpartition(".")
        child = work.catalog.find(title)
        prop = child.props.get(name)
        if prop is None or prop.type != "link" or work.catalog.find(prop.to) is not parent:
            raise ActionRefused("link_not_defined", f"{ref} does not lead to {parent.title}.")
        keys = [
            r.key
            for r in work.store.all(work.space, child.name)
            if r.props.get(name) == key_text(key)
        ]
    return steps + [{"action": "change", "type": child.title, "key": k, "set": value} for k in keys]


#: Reviewed code only. A person picks one of these; nobody uploads or types one.
FUNCTIONS: dict[str, Function] = {
    f.name: f
    for f in (
        Function(
            "set_with_parts",
            "1",
            "Set a value on a thing and on all its parts",
            ("type", "key", "property", "value", "link"),
            _set_with_parts,
        ),
    )
}


def expand(
    name: str,
    parameters: Mapping[str, Any],
    catalog: Catalog,
    store: Things,
    source: Source,
    space: str,
) -> dict[str, Any]:
    """A registered function's edits as an ordinary request. The engine applies them."""
    fn = FUNCTIONS.get(name)
    if fn is None:
        raise ActionRefused("function_not_registered", f"There is no function {name!r}.")
    if set(parameters) != set(fn.parameters):
        raise ActionRefused("parameters_invalid", f"{fn.title} needs {', '.join(fn.parameters)}.")
    steps = fn.steps(_Work(catalog, store, source, space), parameters)
    return {
        "steps": steps,
        "function": {"name": fn.name, "version": fn.version, "parameters": dict(parameters)},
    }


# ---------------------------------------------------------------- propose, apply, undo
Append = Callable[[str, dict[str, Any]], str]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def propose(
    request: Mapping[str, Any],
    catalog: Catalog,
    store: Things,
    source: Source,
    *,
    space: str,
    actor: str,
) -> Run:
    """Store a look at before and after. A rule's refusal is kept on the list; nothing else is."""
    run = Run(str(uuid4()), space, "waiting", dict(request), [], actor, _now())
    try:
        body = dict(request)
        if "function" in body and "steps" not in body:
            call = body["function"] if isinstance(body["function"], Mapping) else {}
            body = expand(
                str(call.get("name") or ""),
                call.get("parameters") or {},
                catalog,
                store,
                source,
                space,
            )
        elif "function" in body:
            raise ActionRefused("request_invalid", "Give steps or a function, not both.")
        changes = plan(body, catalog, store, source, space)
    except ActionRefused as why:
        if why.code.startswith("rule:"):
            store.save(replace(run, status="refused", reason=why.code, reason_text=str(why)))
        raise
    run = replace(run, request=body, changes=[c.public() for c in changes])
    store.save(run)
    return run


def apply(
    run_id: str,
    catalog: Catalog,
    store: Things,
    source: Source,
    *,
    space: str,
    actor: str,
    approval_ref: str,
    append: Append,
) -> Run:
    """Check again on today's state, then write everything or nothing."""
    run = _waiting(store, space, run_id)
    try:
        if run.undo_of:
            changes = _way_back(store, space, run.undo_of)
        else:
            changes = plan(run.request, catalog, store, source, space)
    except ActionRefused as why:
        if why.code.startswith("rule:"):
            store.save(replace(run, status="refused", reason=why.code, reason_text=str(why)))
        raise
    if digest([c.public() for c in changes]) != digest(run.changes):
        raise ActionRefused(
            "changed_since", "Something changed after this was drawn up. Look at it again."
        )
    done = replace(run, status="applied", actor=actor, approval_ref=approval_ref, decided_at=_now())
    event = {
        "schema": "dms.onto_action/1",
        "run_id": run.id,
        "space_id": space,
        "undo_of": run.undo_of,
        "approval_ref": approval_ref,
        "function": (run.request.get("function") or {}).get("name", ""),
        "function_version": (run.request.get("function") or {}).get("version", ""),
        # Names and digests. The values stay in DMS: a note can hold anything.
        "objects": [
            {
                "type": c.title,
                "key": c.key,
                "fields": [f["name"] for f in c.public()["fields"]],
                "before": digest(c.before),
                "after": digest(c.after),
            }
            for c in changes
        ],
    }
    return store.commit(done, changes, lambda: append("onto_action.apply", event), event)


def decline(run_id: str, store: Things, *, space: str, actor: str) -> Run:
    run = replace(_waiting(store, space, run_id), status="declined", actor=actor, decided_at=_now())
    store.save(run)
    return run


def undo(run_id: str, store: Things, *, space: str, actor: str) -> Run:
    """Draw up the way back from one applied run. It waits for approval like any other."""
    changes = _way_back(store, space, run_id)
    run = Run(
        str(uuid4()),
        space,
        "waiting",
        {},
        [c.public() for c in changes],
        actor,
        _now(),
        undo_of=run_id,
    )
    store.save(run)
    return run


def _waiting(store: Things, space: str, run_id: str) -> Run:
    run = store.run(space, run_id)
    if run is None:
        raise ActionRefused("run_not_found", "That change is not in this Space.")
    if run.status != "waiting":
        raise ActionRefused("already_decided", f"This was already {run.status}.")
    return run


def _way_back(store: Things, space: str, run_id: str) -> list[Change]:
    first = store.run(space, run_id)
    if first is None:
        raise ActionRefused("run_not_found", "That change is not in this Space.")
    if first.status != "applied" or first.undo_of:
        raise ActionRefused("cannot_undo", "Only a change that was made can be undone, once.")
    if first.undone_by:
        raise ActionRefused("already_undone", "This was undone already.")
    out = []
    for c in first.changes:
        now = store.get(space, c["type"], key_text(c["key"]))
        # Version, not value: set to 5, to 6 and back to 5 is still two changes since.
        if now is None or now.version != c["version"] + 1:
            raise ActionRefused(
                "changed_since", f"This {c['title']} was changed again after that. Undo that first."
            )
        out.append(Change(c["type"], c["title"], c["key"], c["after"], c["before"], now.version))
    return out


# ---------------------------------------------------------------- stores
class Things(Protocol):
    def get(self, space: str, kind: str, key: str) -> Row | None: ...

    def all(self, space: str, kind: str) -> list[Row]: ...

    def run(self, space: str, run_id: str) -> Run | None: ...

    def runs(self, space: str) -> list[Run]: ...

    def save(self, run: Run) -> None: ...

    def commit(
        self, run: Run, changes: Sequence[Change], append: Callable[[], str], audit: dict[str, Any]
    ) -> Run: ...


class MemoryThings:
    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str], Row] = {}
        self._runs: dict[str, Run] = {}
        self.audit: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def get(self, space: str, kind: str, key: str) -> Row | None:
        return copy.deepcopy(self._rows.get((space, kind, key)))

    def all(self, space: str, kind: str) -> list[Row]:
        return [
            copy.deepcopy(r)
            for (s, k, _), r in self._rows.items()
            if s == space and k == kind and not r.removed
        ]

    def run(self, space: str, run_id: str) -> Run | None:
        run = self._runs.get(run_id)
        return copy.deepcopy(run) if run is not None and run.space_id == space else None

    def runs(self, space: str) -> list[Run]:
        mine = [r for r in self._runs.values() if r.space_id == space]
        return sorted(mine, key=lambda r: r.created_at, reverse=True)

    def save(self, run: Run) -> None:
        self._runs[run.id] = copy.deepcopy(run)

    def commit(
        self, run: Run, changes: Sequence[Change], append: Callable[[], str], audit: dict[str, Any]
    ) -> Run:
        with self._lock:
            held = self._runs.get(run.id)
            if held is None or held.status != "waiting":
                raise ActionRefused("already_decided", "This was decided already.")
            rows = dict(self._rows)
            for c in changes:
                at = (run.space_id, c.type, key_text(c.key))
                old = rows.get(at)
                if (old.version if old else 0) != c.version:
                    raise ActionRefused("changed_since", "Something changed just now. Look again.")
                rows[at] = Row(
                    c.type, dict(c.key), dict(c.after or {}), c.version + 1, c.after is None
                )
            done = replace(run, entry_id=append())
            # Nothing after this line can fail, so the write is whole.
            self._rows = rows
            self._runs[run.id] = copy.deepcopy(done)
            if run.undo_of:
                self._runs[run.undo_of] = replace(self._runs[run.undo_of], undone_by=run.id)
            self.audit.append({"action_type": "onto_action.apply", "inputs": audit})
            return done


class PostgresThings:
    """``dms.onto_things`` and ``dms.onto_runs`` under RLS, one ``dms.onto_audit`` row a commit."""

    def __init__(self, conninfo: str, *, tenant_id: str) -> None:
        self._conninfo, self._tenant = conninfo, str(UUID(str(tenant_id)))

    def _conn(self) -> Any:
        import psycopg

        from dms_core.control_plane.onto_data import store_connect_timeout_s
        from dms_core.control_plane.session import set_tenant_context

        conn = psycopg.connect(self._conninfo, connect_timeout=store_connect_timeout_s())
        set_tenant_context(conn, self._tenant, role="steward")
        return conn

    _ROW = "object_type, key, props, row_version, removed"

    def get(self, space: str, kind: str, key: str) -> Row | None:
        with self._conn() as conn:
            got = conn.execute(
                f"SELECT {self._ROW} FROM dms.onto_things "
                "WHERE space_id = %s AND object_type = %s AND key_text = %s",
                (space, kind, key),
            ).fetchone()
        return None if got is None else Row(*got)

    def all(self, space: str, kind: str) -> list[Row]:
        with self._conn() as conn:
            got = conn.execute(
                f"SELECT {self._ROW} FROM dms.onto_things "
                "WHERE space_id = %s AND object_type = %s AND NOT removed ORDER BY key_text",
                (space, kind),
            ).fetchall()
        return [Row(*r) for r in got]

    def run(self, space: str, run_id: str) -> Run | None:
        try:
            wanted = str(UUID(run_id))
        except ValueError:
            return None
        with self._conn() as conn:
            got = conn.execute(
                "SELECT body FROM dms.onto_runs WHERE space_id = %s AND id = %s", (space, wanted)
            ).fetchone()
        return None if got is None else Run(**got[0])

    def runs(self, space: str) -> list[Run]:
        with self._conn() as conn:
            got = conn.execute(
                "SELECT body FROM dms.onto_runs WHERE space_id = %s "
                "ORDER BY created_at DESC LIMIT 200",
                (space,),
            ).fetchall()
        return [Run(**r[0]) for r in got]

    def save(self, run: Run) -> None:
        from dms_core.control_plane.onto_data import ensure_tenant_row

        with self._conn() as conn:
            conn.execute("RESET ROLE")
            ensure_tenant_row(conn, self._tenant)
        with self._conn() as conn:
            self._save(conn, run)

    def _save(self, conn: Any, run: Run) -> None:
        conn.execute(
            """
            INSERT INTO dms.onto_runs (id, tenant_id, space_id, status, body, created_at)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s)
            ON CONFLICT (id) DO UPDATE SET status = EXCLUDED.status, body = EXCLUDED.body
            """,
            (
                run.id,
                self._tenant,
                run.space_id,
                run.status,
                json.dumps(asdict(run)),
                run.created_at,
            ),
        )

    def commit(
        self, run: Run, changes: Sequence[Change], append: Callable[[], str], audit: dict[str, Any]
    ) -> Run:
        conn = self._conn()
        try:
            held = conn.execute(
                "SELECT status FROM dms.onto_runs WHERE space_id = %s AND id = %s FOR UPDATE",
                (run.space_id, run.id),
            ).fetchone()
            if held is None or held[0] != "waiting":
                raise ActionRefused("already_decided", "This was decided already.")
            for c in sorted(changes, key=lambda x: (x.type, key_text(x.key))):
                wrote = conn.execute(
                    """
                    INSERT INTO dms.onto_things AS t
                      (tenant_id, space_id, object_type, key_text, key, props, row_version, removed)
                    VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, 1, %s)
                    ON CONFLICT (tenant_id, space_id, object_type, key_text) DO UPDATE
                      SET props = EXCLUDED.props, removed = EXCLUDED.removed,
                          row_version = t.row_version + 1, updated_at = now()
                      WHERE t.row_version = %s
                    RETURNING row_version
                    """,
                    (
                        self._tenant,
                        run.space_id,
                        c.type,
                        key_text(c.key),
                        json.dumps(c.key),
                        json.dumps(c.after or {}),
                        c.after is None,
                        c.version,
                    ),
                ).fetchone()
                if wrote is None or wrote[0] != c.version + 1:
                    raise ActionRefused("changed_since", "Something changed just now. Look again.")
            if run.undo_of:
                conn.execute(
                    "UPDATE dms.onto_runs SET body = body || %s::jsonb "
                    "WHERE space_id = %s AND id = %s",
                    (json.dumps({"undone_by": run.id}), run.space_id, run.undo_of),
                )
            conn.execute(
                "INSERT INTO dms.onto_audit (tenant_id, action_type, inputs, result) "
                "VALUES (%s, 'onto_action.apply', %s::jsonb, %s::jsonb)",
                (self._tenant, json.dumps(audit), json.dumps({"actor": run.actor})),
            )
            # Last: a ledger that will not take the entry leaves nothing written.
            done = replace(run, entry_id=append())
            self._save(conn, done)
            conn.commit()
            return done
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


_MEMORY = MemoryThings()


def things_store() -> Things:
    """Memory, or Postgres on the same switch as the ontology items (``DMS_ONTO_PG``)."""
    from dms_core.control_plane.onto_data import _DEFAULT_TENANT, onto_pg_enabled

    url = os.environ.get("DATABASE_URL", "").strip()
    if not onto_pg_enabled() or not url:
        return _MEMORY
    return PostgresThings(
        url, tenant_id=os.environ.get("DMS_TENANT_ID", "").strip() or _DEFAULT_TENANT
    )


def reset_things_store() -> None:
    global _MEMORY
    _MEMORY = MemoryThings()
