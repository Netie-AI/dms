"""Microsoft SQL Server catalog connector. pyodbc/pymssql imported only in the driver."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from dms_core.universal_connectors.base import (
    ConnectorError,
    Transport,
    TransportResult,
    empty_catalog,
    note_call,
    sha256_payload,
    source_info,
)
from dms_core.universal_connectors.models import (
    Entity,
    EntityKey,
    ExtractionProvenance,
    FieldSpec,
    IndexSpec,
    Relationship,
    UniversalSourceCatalog,
)

KIND = "mssql"

SQL_TABLES = (
    "SELECT TABLE_SCHEMA, TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
    "WHERE TABLE_TYPE = 'BASE TABLE'"
)
SQL_COLUMNS = (
    "SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE, IS_NULLABLE, "
    "ORDINAL_POSITION FROM INFORMATION_SCHEMA.COLUMNS"
)
SQL_PK = (
    "SELECT ku.TABLE_SCHEMA, ku.TABLE_NAME, ku.COLUMN_NAME, ku.ORDINAL_POSITION "
    "FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS AS tc "
    "INNER JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE AS ku "
    "ON tc.CONSTRAINT_NAME = ku.CONSTRAINT_NAME AND tc.TABLE_SCHEMA = ku.TABLE_SCHEMA "
    "WHERE tc.CONSTRAINT_TYPE = 'PRIMARY KEY'"
)
SQL_FK = (
    "SELECT fk.TABLE_SCHEMA AS from_schema, fk.TABLE_NAME AS from_table, "
    "fk.COLUMN_NAME AS from_column, pk.TABLE_SCHEMA AS to_schema, "
    "pk.TABLE_NAME AS to_table, pk.COLUMN_NAME AS to_column "
    "FROM INFORMATION_SCHEMA.REFERENTIAL_CONSTRAINTS rc "
    "INNER JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE fk "
    "ON rc.CONSTRAINT_NAME = fk.CONSTRAINT_NAME AND rc.CONSTRAINT_SCHEMA = fk.CONSTRAINT_SCHEMA "
    "INNER JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE pk "
    "ON rc.UNIQUE_CONSTRAINT_NAME = pk.CONSTRAINT_NAME "
    "AND rc.UNIQUE_CONSTRAINT_SCHEMA = pk.CONSTRAINT_SCHEMA "
    "AND fk.ORDINAL_POSITION = pk.ORDINAL_POSITION"
)
SQL_INDEXES = (
    "SELECT OBJECT_SCHEMA_NAME(i.object_id) AS table_schema, "
    "OBJECT_NAME(i.object_id) AS table_name, i.name AS index_name, "
    "i.is_unique, COL_NAME(ic.object_id, ic.column_id) AS column_name, ic.key_ordinal "
    "FROM sys.indexes i "
    "INNER JOIN sys.index_columns ic ON i.object_id = ic.object_id AND i.index_id = ic.index_id "
    "WHERE i.is_hypothetical = 0 AND i.type_desc <> 'HEAP'"
)
SQL_COUNTS = (
    "SELECT OBJECT_SCHEMA_NAME(p.object_id) AS table_schema, "
    "OBJECT_NAME(p.object_id) AS table_name, SUM(p.rows) AS row_count "
    "FROM sys.partitions p WHERE p.index_id IN (0, 1) "
    "GROUP BY p.object_id"
)


def _load_driver() -> tuple[str, Any]:
    try:
        import pyodbc  # type: ignore[import-untyped]

        return "pyodbc", pyodbc
    except ImportError:
        pass
    try:
        import pymssql  # type: ignore[import-untyped]

        return "pymssql", pymssql
    except ImportError as exc:
        raise ConnectorError("driver_missing:pyodbc") from exc


class MssqlDriverTransport:
    def __init__(self, connection: Mapping[str, Any]) -> None:
        from dms_core.universal_connectors.base import require_ref, resolve_ref

        self._connection = dict(connection)
        self._conn: Any = None
        self._require = require_ref
        self._resolve = resolve_ref

    def _conn_or_raise(self) -> Any:
        if self._conn is not None:
            return self._conn
        kind, driver = _load_driver()
        dsn = self._resolve(self._connection, "dsn") or self._resolve(
            self._connection, "connection_string"
        )
        if kind == "pyodbc":
            if dsn:
                self._conn = driver.connect(dsn, timeout=10, autocommit=True)
            else:
                host = self._require(self._connection, "host")
                database = self._require(self._connection, "database")
                user = self._resolve(self._connection, "user")
                password = self._resolve(self._connection, "password")
                self._conn = driver.connect(
                    driver=str(
                        self._connection.get("odbc_driver")
                        or "ODBC Driver 18 for SQL Server"
                    ),
                    server=host,
                    database=database,
                    uid=user,
                    pwd=password,
                    TrustServerCertificate="yes",
                    timeout=10,
                )
        else:
            host = self._require(self._connection, "host")
            database = self._require(self._connection, "database")
            user = self._resolve(self._connection, "user")
            password = self._resolve(self._connection, "password")
            self._conn = driver.connect(
                server=host, user=user, password=password, database=database, login_timeout=10
            )
        return self._conn

    def call(self, operation: str, **kwargs: Any) -> TransportResult:
        query = str(kwargs.get("query") or "")
        catalog_ops = {
            "sql",
            "tables",
            "columns",
            "primary_keys",
            "foreign_keys",
            "indexes",
            "row_counts",
        }
        if operation not in catalog_ops:
            return TransportResult(ok=False, error="unsupported_operation")
        canned = {
            "tables": SQL_TABLES,
            "columns": SQL_COLUMNS,
            "primary_keys": SQL_PK,
            "foreign_keys": SQL_FK,
            "indexes": SQL_INDEXES,
            "row_counts": SQL_COUNTS,
        }
        sql = canned.get(operation, query)
        if not _read_only_sql(sql):
            raise ConnectorError("write_refused")
        try:
            conn = self._conn_or_raise()
            cur = conn.cursor()
            cur.execute(sql)
            cols = [d[0] for d in (cur.description or [])]
            rows = [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]
            return TransportResult(ok=True, payload={"columns": cols, "rows": rows})
        except ConnectorError:
            raise
        except Exception as exc:
            return TransportResult(ok=False, error=type(exc).__name__)


class MssqlConnector:
    kind = KIND

    def extract(
        self,
        connection: Mapping[str, Any],
        options: Mapping[str, Any] | None = None,
        transport: Transport | None = None,
    ) -> UniversalSourceCatalog:
        bus = transport or MssqlDriverTransport(connection)
        catalog = empty_catalog(KIND, connection)
        catalog.source = source_info(KIND, connection)
        prov = ExtractionProvenance()
        raw: list[Any] = []

        def fetch(op: str) -> list[Mapping[str, Any]]:
            result = bus.call(op)
            note_call(prov, op, result)
            if not result.ok:
                catalog.warnings.append(f"{op}_failed")
                return []
            raw.append({op: result.payload})
            payload = result.payload
            if isinstance(payload, Mapping) and isinstance(payload.get("rows"), list):
                return [r for r in payload["rows"] if isinstance(r, Mapping)]
            if isinstance(payload, list):
                return [r for r in payload if isinstance(r, Mapping)]
            return []

        tables = fetch("tables")
        columns = fetch("columns")
        pks = fetch("primary_keys")
        fks = fetch("foreign_keys")
        indexes = fetch("indexes")
        counts = fetch("row_counts")

        pk_map: dict[str, list[str]] = {}
        for row in pks:
            ent = _row_entity(row)
            col = str(row.get("COLUMN_NAME") or row.get("column_name") or "")
            if ent and col:
                pk_map.setdefault(ent, []).append(col)

        col_map: dict[str, list[FieldSpec]] = {}
        for row in columns:
            ent = _row_entity(row)
            col = str(row.get("COLUMN_NAME") or row.get("column_name") or "")
            if not ent or not col:
                continue
            nullable_raw = row.get("IS_NULLABLE") or row.get("is_nullable") or "YES"
            nullable = str(nullable_raw).upper() != "NO"
            keys = set(pk_map.get(ent, []))
            col_map.setdefault(ent, []).append(
                FieldSpec(
                    name=col,
                    native_type=str(row.get("DATA_TYPE") or row.get("data_type") or ""),
                    nullable=nullable and col not in keys,
                    is_key=col in keys,
                    description="",
                )
            )

        idx_map: dict[str, list[IndexSpec]] = {}
        grouped: dict[tuple[str, str], list[str]] = {}
        unique_of: dict[tuple[str, str], bool] = {}
        for row in indexes:
            ent = _row_entity(row)
            iname = str(row.get("index_name") or row.get("name") or "")
            col = str(row.get("column_name") or row.get("COLUMN_NAME") or "")
            if not ent or not iname:
                continue
            grouped.setdefault((ent, iname), []).append(col)
            unique_of[(ent, iname)] = bool(row.get("is_unique") or row.get("IS_UNIQUE"))
        for (ent, iname), cols in grouped.items():
            idx_map.setdefault(ent, []).append(
                IndexSpec(
                    name=iname,
                    fields=[c for c in cols if c],
                    unique=unique_of[(ent, iname)],
                    kind="index",
                )
            )

        count_map: dict[str, int] = {}
        for row in counts:
            ent = _row_entity(row)
            n = row.get("row_count") or row.get("rows")
            if ent and isinstance(n, int):
                count_map[ent] = n

        entities: list[Entity] = []
        for row in tables:
            schema = row.get("TABLE_SCHEMA") or row.get("table_schema")
            name = row.get("TABLE_NAME") or row.get("table_name")
            ent = _qname(schema, name)
            if not ent:
                continue
            pk_cols = pk_map.get(ent, [])
            entities.append(
                Entity(
                    name=ent,
                    native_kind="table",
                    fields=col_map.get(ent, []),
                    key=EntityKey(primary=pk_cols),
                    estimated_count=count_map.get(ent),
                    indexes=idx_map.get(ent, []),
                )
            )

        relationships: list[Relationship] = []
        for row in fks:
            src = _qname(row.get("from_schema"), row.get("from_table"))
            dst = _qname(row.get("to_schema"), row.get("to_table"))
            src_col = str(row.get("from_column") or "")
            dst_col = str(row.get("to_column") or "")
            if not src or not dst or not src_col:
                continue
            relationships.append(
                Relationship(
                    from_entity=src,
                    from_fields=[src_col],
                    to_entity=dst,
                    to_fields=[dst_col] if dst_col else [],
                    kind="declared_fk",
                    evidence="information_schema.referential_constraints",
                )
            )

        catalog.entities = entities
        catalog.relationships = relationships
        catalog.extraction = prov
        catalog.raw_metadata_sha256 = sha256_payload(raw)
        if prov.partial:
            catalog.warnings.append("partial")
        if not tables:
            catalog.warnings.append("no_tables")
        return catalog


def _row_entity(row: Mapping[str, Any]) -> str:
    schema = (
        row.get("TABLE_SCHEMA")
        or row.get("table_schema")
        or row.get("from_schema")
        or row.get("to_schema")
    )
    name = (
        row.get("TABLE_NAME")
        or row.get("table_name")
        or row.get("from_table")
        or row.get("to_table")
    )
    return _qname(schema, name)


def _qname(schema: Any, name: Any) -> str:
    table = str(name or "").strip()
    sch = str(schema or "").strip()
    if not table:
        return ""
    if sch and sch not in {"dbo", ""}:
        return f"{sch}.{table}"
    return table


def _read_only_sql(sql: str) -> bool:
    text = sql.strip().lstrip("(").strip()
    if not text:
        return False
    verb = text.split(None, 1)[0].upper()
    if verb != "SELECT":
        return False
    if ";" in text.rstrip().rstrip(";"):
        return False
    return True
