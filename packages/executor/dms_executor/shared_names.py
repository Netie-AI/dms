"""SHARED-NAME-01: a grouped result that splits one name over several records.

A company keyed in twice has two ids and one name, often written two ways. Grouped by
the id, or by the name as stored, its total is split and a ranking is wrong. The data
alone does not say whether two records are one thing, so nothing is refused or merged
here. The writer is told once and decides; what stays separate is said beside the answer.

Only columns that are nearly one value per record are read as names, and a table needs
a column that identifies its records. No list of column names or business words.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dms_executor.demo_warehouse import SERVING_DIALECT, connect_serving
from dms_executor.stated_values import (
    _STRING_TYPES,
    _base_column,
    _granted,
    _lake_relations,
    _resolve,
    column_classed_personal,
    people_in,
    quote_ident,
)

#: A name column has at least this many different names per row. Below it, a category.
NAME_SHARE = 0.8


@dataclass(frozen=True)
class SharedName:
    column: str
    count: int
    #: Empty when the column is personal: the count is said, the names are not.
    examples: tuple[str, ...] = ()

    def _which(self) -> str:
        shown = ", ".join(f"'{v}'" for v in self.examples)
        return f" (for example {shown})" if shown else ""

    def hint(self) -> str:
        return (
            f"shared_name: {self.count} name(s) in {self.column} are held by more than one "
            f"record{self._which()}, counting differences of case and punctuation. This "
            "statement keeps those records apart. If the question means one company or "
            "person per name, group by a registration number or the normalised name. If "
            "it means accounts, send the same SQL again. If you cannot tell, call ask_person."
        )

    def line(self) -> str:
        return (
            f"Counted apart, though {self.count} name(s) in {self.column} are on more than "
            f"one record{self._which()}."
        )


def split_names(
    sql: str, warehouse: Path | None, *, grantable: Iterable[str] | None, dialect: str | None
) -> list[SharedName]:
    """Names a grouped ``sql`` splits. A read error says nothing: this never decides to serve."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.optimizer.scope import traverse_scope

    if warehouse is None or not Path(warehouse).is_file():
        return []
    if (dialect or SERVING_DIALECT) != SERVING_DIALECT:
        return []
    out: dict[str, SharedName] = {}
    con: Any = None
    try:
        con = connect_serving(Path(warehouse))
        lake = _lake_relations(con)
        for root in sqlglot.parse(sql, read=SERVING_DIALECT):
            for scope in traverse_scope(root) if root is not None else []:
                select = scope.expression
                if not isinstance(select, exp.Select) or not select.args.get("group"):
                    continue

                def based(node: Any, scope: Any = scope) -> tuple[str, str, str] | None:
                    if not isinstance(node, exp.Column):
                        return None
                    got = _base_column(node, scope)
                    found = _resolve(got[0], lake) if got else None
                    if not got or not found or not _granted(*found, grantable):
                        return None
                    return (*found, got[1])

                shown = [based(e.unalias()) for e in select.expressions]
                grouped: list[tuple[str, str, str] | None] = []
                for item in select.args["group"].expressions:
                    if isinstance(item, exp.Literal) and not item.is_string:
                        index = int(item.this) - 1
                        ok = 0 <= index < len(shown)
                        grouped.append(shown[index] if ok else None)
                    else:
                        grouped.append(based(item))
                keys = {g for g in grouped if g}
                # A group column joined equal to another stands for it.
                for eq in select.find_all(exp.EQ):
                    a, b = based(eq.this), based(eq.expression)
                    if a and b:
                        if a in keys:
                            keys.add(b)
                        elif b in keys:
                            keys.add(a)
                for column in {c for c in [*shown, *grouped] if c}:
                    found = _probe(con, column, keys, column in grouped)
                    if found:
                        out[found.column] = found
    except Exception:  # noqa: BLE001 - a check that cannot read adds nothing
        return []
    finally:
        if con is not None:
            con.close()
    return list(out.values())


def _probe(
    con: Any,
    column: tuple[str, str, str],
    keys: set[tuple[str, str, str]],
    by_name: bool,
) -> SharedName | None:
    schema, table, name = column
    rel, col = f"{quote_ident(schema)}.{quote_ident(table)}", quote_ident(name)
    kinds = {str(r[0]): str(r[1]).upper() for r in con.execute(f"DESCRIBE {rel}").fetchall()}
    kind = next((v for k, v in kinds.items() if k.lower() == name.lower()), "")
    if not any(t in kind for t in _STRING_TYPES):
        return None
    fold = f"lower(regexp_replace({col}, '[^\\p{{L}}\\p{{N}}]', '', 'g'))"
    rows, names = con.execute(f"SELECT COUNT({col}), COUNT(DISTINCT {fold}) FROM {rel}").fetchone()
    if not rows or names == rows:
        return None
    ids = [
        g[2]
        for g in keys
        if g[:2] == (schema, table)
        and g[2].lower() != name.lower()
        and con.execute(
            f"SELECT COUNT(*) = COUNT(DISTINCT {quote_ident(g[2])}) FROM {rel}"
        ).fetchone()[0]
    ]
    if ids:
        # Grouped by the record's id: one name on two ids is two groups.
        if names < NAME_SHARE * rows:
            return None
        having = "COUNT(*) > 1"
    elif by_name:
        # Grouped by the name as stored: two writings of it are two groups.
        raw = con.execute(f"SELECT COUNT(DISTINCT {col}) FROM {rel}").fetchone()[0]
        if names < NAME_SHARE * raw:
            return None
        having = f"COUNT(DISTINCT {col}) > 1"
    else:
        return None
    shared = con.execute(
        f"SELECT min({col}) FROM {rel} WHERE {col} IS NOT NULL GROUP BY {fold} "
        f"HAVING {having} ORDER BY 1"
    ).fetchall()
    if not shared:
        return None
    values = [str(r[0]) for r in shared[:3]]
    every = [
        str(r[0])
        for r in con.execute(f"SELECT DISTINCT {col} FROM {rel} WHERE {col} IS NOT NULL").fetchmany(
            200
        )
    ]
    whole, people = people_in(every)
    hidden = column_classed_personal(f"{schema}.{table}", name, values) or whole
    if not hidden:
        values = [v for v in values if v not in people]
    return SharedName(f"{table}.{name}", len(shared), () if hidden else tuple(values))
