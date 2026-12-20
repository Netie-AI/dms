"""Pluggable write targets. In-memory and SQLite adapters for tests."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from dms_core.writeback.models import (
    Operation,
    OperationKind,
    TargetSchema,
    WritebackError,
    canonical_dumps,
    matches,
    record_key,
    sha256_hex,
)

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@runtime_checkable
class WriteTarget(Protocol):
    """One writable collection. Adapters implement this; the engine does not."""

    @property
    def name(self) -> str: ...

    @property
    def schema(self) -> TargetSchema: ...

    @property
    def write_count(self) -> int: ...

    def records(self) -> list[dict[str, Any]]: ...

    def select(self, selector: Mapping[str, Any]) -> list[dict[str, Any]]: ...

    def apply(self, operations: Sequence[Operation]) -> None: ...

    def replace_all(self, rows: Sequence[Mapping[str, Any]]) -> None: ...

    def clone(self) -> WriteTarget: ...

    def etag(self, record: Mapping[str, Any]) -> str: ...

    def state_hash(self) -> str: ...


def validate_ident(name: str) -> str:
    if not _IDENT.fullmatch(name):
        raise WritebackError("target_ident_invalid", 422)
    return name


def _quote(name: str) -> str:
    return '"' + validate_ident(name).replace('"', "") + '"'


def hash_records(rows: Sequence[Mapping[str, Any]], pk_names: tuple[str, ...]) -> str:
    ordered = sorted(
        (dict(row) for row in rows),
        key=lambda row: canonical_dumps(record_key(pk_names, row)),
    )
    return sha256_hex(canonical_dumps(ordered))


def apply_operations(
    rows: list[dict[str, Any]],
    operations: Sequence[Operation],
    pk_names: tuple[str, ...],
) -> list[dict[str, Any]]:
    """Pure apply on a copied row list. Used by dry-run, sandbox, and targets."""
    working = [dict(row) for row in rows]
    for op in operations:
        if op.kind is OperationKind.INSERT:
            working.append(_insert_row(op, pk_names, working))
            continue
        matched_idx = [i for i, row in enumerate(working) if matches(row, op.selector)]
        if op.kind is OperationKind.DELETE:
            drop = set(matched_idx)
            working = [row for i, row in enumerate(working) if i not in drop]
            continue
        if op.kind is OperationKind.UPDATE:
            if not matched_idx:
                raise WritebackError("update_matched_none", 422)
            for i in matched_idx:
                working[i] = {**working[i], **op.changes}
            continue
        if matched_idx:
            for i in matched_idx:
                working[i] = {**working[i], **op.changes}
        else:
            working.append(_insert_row(op, pk_names, working))
    return working


def _insert_row(
    op: Operation,
    pk_names: tuple[str, ...],
    working: list[dict[str, Any]],
) -> dict[str, Any]:
    row = {**op.selector, **op.changes}
    for name in pk_names:
        if name in row:
            continue
        row[name] = _next_int_pk(name, working)
    return row


def _next_int_pk(name: str, working: list[dict[str, Any]]) -> int:
    nums: list[int] = []
    for row in working:
        value = row.get(name)
        if isinstance(value, int) and not isinstance(value, bool):
            nums.append(value)
    return (max(nums) + 1) if nums else 1


class InMemoryTarget:
    """Dict-backed target. Swap: any WriteTarget adapter."""

    def __init__(
        self,
        name: str,
        schema: TargetSchema,
        rows: Sequence[Mapping[str, Any]] | None = None,
    ) -> None:
        self._name = validate_ident(name)
        self._schema = schema
        self._rows = [dict(row) for row in rows or []]
        self._write_count = 0

    @property
    def name(self) -> str:
        return self._name

    @property
    def schema(self) -> TargetSchema:
        return self._schema

    @property
    def write_count(self) -> int:
        return self._write_count

    def records(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self._rows]

    def select(self, selector: Mapping[str, Any]) -> list[dict[str, Any]]:
        return [dict(row) for row in self._rows if matches(row, selector)]

    def apply(self, operations: Sequence[Operation]) -> None:
        self._rows = apply_operations(self._rows, operations, self._schema.pk_names)
        self._write_count += 1

    def replace_all(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self._rows = [dict(row) for row in rows]
        self._write_count += 1

    def clone(self) -> InMemoryTarget:
        return InMemoryTarget(self._name, self._schema, self.records())

    def etag(self, record: Mapping[str, Any]) -> str:
        return sha256_hex(canonical_dumps(dict(record)))

    def state_hash(self) -> str:
        return hash_records(self._rows, self._schema.pk_names)


_SQLITE_TYPES = {
    "string": "TEXT",
    "int": "INTEGER",
    "integer": "INTEGER",
    "number": "REAL",
    "bool": "INTEGER",
    "boolean": "INTEGER",
}


class SQLiteTarget:
    """File-backed SQLite target. Path is local; credentials are never stored."""

    def __init__(
        self,
        name: str,
        schema: TargetSchema,
        path: str,
        rows: Sequence[Mapping[str, Any]] | None = None,
    ) -> None:
        self._name = validate_ident(name)
        self._schema = schema
        self._path = path
        self._write_count = 0
        self._conn = sqlite3.connect(self._path)
        self._conn.row_factory = sqlite3.Row
        self._ensure_table()
        if rows:
            self.replace_all(rows)
            self._write_count = 0

    @property
    def name(self) -> str:
        return self._name

    @property
    def schema(self) -> TargetSchema:
        return self._schema

    @property
    def write_count(self) -> int:
        return self._write_count

    def close(self) -> None:
        self._conn.close()

    def records(self) -> list[dict[str, Any]]:
        cur = self._conn.execute(f"SELECT * FROM {_quote(self._name)}")
        return [_row_dict(row) for row in cur.fetchall()]

    def select(self, selector: Mapping[str, Any]) -> list[dict[str, Any]]:
        if not selector:
            return self.records()
        names = [validate_ident(str(k)) for k in selector]
        clause = " AND ".join(f"{_quote(n)} = ?" for n in names)
        sql = f"SELECT * FROM {_quote(self._name)} WHERE {clause}"
        cur = self._conn.execute(sql, [selector[n] for n in names])
        return [_row_dict(row) for row in cur.fetchall()]

    def apply(self, operations: Sequence[Operation]) -> None:
        working = apply_operations(self.records(), operations, self._schema.pk_names)
        self.replace_all(working)

    def replace_all(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self._conn.execute(f"DELETE FROM {_quote(self._name)}")
        cols = [col.name for col in self._schema.columns]
        placeholders = ", ".join("?" for _ in cols)
        col_sql = ", ".join(_quote(c) for c in cols)
        sql = f"INSERT INTO {_quote(self._name)} ({col_sql}) VALUES ({placeholders})"
        for row in rows:
            self._conn.execute(sql, [_cell(row.get(c)) for c in cols])
        self._conn.commit()
        self._write_count += 1

    def clone(self) -> SQLiteTarget:
        self._conn.commit()
        fd, dest = tempfile.mkstemp(suffix=".sqlite")
        os.close(fd)
        shutil.copy2(self._path, dest)
        return SQLiteTarget(self._name, self._schema, dest)

    def etag(self, record: Mapping[str, Any]) -> str:
        return sha256_hex(canonical_dumps(dict(record)))

    def state_hash(self) -> str:
        return hash_records(self.records(), self._schema.pk_names)

    def _ensure_table(self) -> None:
        cols = []
        pk = []
        for col in self._schema.columns:
            sql_type = _SQLITE_TYPES.get(col.type.lower(), "TEXT")
            cols.append(f"{_quote(col.name)} {sql_type}")
            if col.primary_key:
                pk.append(_quote(col.name))
        pk_sql = f", PRIMARY KEY ({', '.join(pk)})" if pk else ""
        self._conn.execute(
            f"CREATE TABLE IF NOT EXISTS {_quote(self._name)} ({', '.join(cols)}{pk_sql})"
        )
        self._conn.commit()


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def _cell(value: Any) -> Any:
    if isinstance(value, bool):
        return int(value)
    return value
