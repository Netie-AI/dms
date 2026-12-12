"""Small durable store for answer-log rows and full results.

DMS-ANSWERLOG-01 / DMS-CACHE-01. The Protocol is four methods so the
learned-memory work (DMS-MEM-01) can sit on the same surface without a
second file format. The log never holds raw rows. Full results live
behind ``result_id``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import duckdb
from dms_core.ids import mint_id

from dms_executor.skills_quarantine import item_result_hash

_LOCK = threading.Lock()


@dataclass(frozen=True)
class StoredResult:
    result_id: str
    sha256: str
    sql: str
    rows: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True)
class LogRecord:
    log_id: str
    space_id: str
    question: str
    normalized_question: str
    embedding: tuple[float, ...]
    sql: str
    sql_fingerprint: str
    result_id: str
    result_sha256: str
    row_count: int
    data_version: str
    grants_hash: str
    asked_at: str
    served_at: str
    latency_ms: int
    eval_pack: bool


class AnswerStore(Protocol):
    """Four methods. MEM-01 should not grow this without a shared ticket."""

    def put_result(self, *, sql: str, rows: Sequence[Mapping[str, Any]]) -> StoredResult: ...

    def get_result(self, result_id: str) -> StoredResult | None: ...

    def append(self, record: LogRecord) -> None: ...

    def records(
        self,
        *,
        space_id: str,
        grants_hash: str | None = None,
        eval_pack: bool = False,
    ) -> list[LogRecord]: ...


def _json_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        item: dict[str, Any] = {}
        for key, val in row.items():
            if hasattr(val, "isoformat"):
                try:
                    item[str(key)] = val.isoformat()
                    continue
                except Exception:
                    pass
            item[str(key)] = val
        out.append(item)
    return out


class DuckAnswerStore:
    """Per-Space DuckDB index plus daily Parquet files. Full results as JSON."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "results").mkdir(parents=True, exist_ok=True)
        (self.root / "parquet").mkdir(parents=True, exist_ok=True)
        self._db = self.root / "index.duckdb"
        # :memory: plus ATTACH: lake_registry owns warehouse files, not this sidecar.
        self._con = duckdb.connect(":memory:")
        dest = self._db.as_posix().replace("'", "''")
        self._con.execute(f"ATTACH '{dest}' AS ans (READ_WRITE)")
        self._con.execute("USE ans")
        self._ensure()

    def _ensure(self) -> None:
        self._con.execute(
            """
            CREATE TABLE IF NOT EXISTS answer_log (
              log_id VARCHAR PRIMARY KEY,
              space_id VARCHAR,
              question VARCHAR,
              normalized_question VARCHAR,
              embedding VARCHAR,
              sql VARCHAR,
              sql_fingerprint VARCHAR,
              result_id VARCHAR,
              result_sha256 VARCHAR,
              row_count BIGINT,
              data_version VARCHAR,
              grants_hash VARCHAR,
              asked_at VARCHAR,
              served_at VARCHAR,
              latency_ms INTEGER,
              eval_pack BOOLEAN
            )
            """
        )

    def put_result(self, *, sql: str, rows: Sequence[Mapping[str, Any]]) -> StoredResult:
        payload = _json_rows(rows)
        digest = item_result_hash(payload)
        result_id = mint_id("res")
        path = self.root / "results" / f"{result_id}.json"
        path.write_text(
            json.dumps({"sql": sql, "sha256": digest, "rows": payload}, default=str),
            encoding="utf-8",
        )
        return StoredResult(
            result_id=result_id,
            sha256=digest,
            sql=sql,
            rows=tuple(payload),
        )

    def get_result(self, result_id: str) -> StoredResult | None:
        token = (result_id or "").strip()
        if not token:
            return None
        path = self.root / "results" / f"{token}.json"
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict):
            return None
        rows = raw.get("rows")
        if not isinstance(rows, list):
            return None
        kept = tuple(row for row in rows if isinstance(row, dict))
        return StoredResult(
            result_id=token,
            sha256=str(raw.get("sha256") or ""),
            sql=str(raw.get("sql") or ""),
            rows=kept,
        )

    def append(self, record: LogRecord) -> None:
        embed = json.dumps(list(record.embedding))
        with _LOCK:
            self._con.execute(
                """
                INSERT INTO answer_log VALUES (
                  ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                [
                    record.log_id,
                    record.space_id,
                    record.question,
                    record.normalized_question,
                    embed,
                    record.sql,
                    record.sql_fingerprint,
                    record.result_id,
                    record.result_sha256,
                    int(record.row_count),
                    record.data_version,
                    record.grants_hash,
                    record.asked_at,
                    record.served_at,
                    int(record.latency_ms),
                    bool(record.eval_pack),
                ],
            )
            self._write_daily(record)

    def _write_daily(self, record: LogRecord) -> None:
        day = (record.asked_at or "")[:10] or datetime.now(UTC).strftime("%Y-%m-%d")
        folder = self.root / "parquet" / f"dt={day}"
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / "part.parquet"
        day_sql = day.replace("'", "''")
        sql = (
            "COPY (SELECT * FROM answer_log WHERE asked_at LIKE '"
            + day_sql
            + "%') TO '"
            + dest.as_posix().replace("'", "''")
            + "' (FORMAT PARQUET)"
        )
        self._con.execute(sql)

    def records(
        self,
        *,
        space_id: str,
        grants_hash: str | None = None,
        eval_pack: bool = False,
    ) -> list[LogRecord]:
        if grants_hash is None:
            rows = self._con.execute(
                """
                SELECT log_id, space_id, question, normalized_question, embedding,
                       sql, sql_fingerprint, result_id, result_sha256, row_count,
                       data_version, grants_hash, asked_at, served_at, latency_ms,
                       eval_pack
                FROM answer_log
                WHERE space_id = ? AND eval_pack = ?
                ORDER BY asked_at
                """,
                [space_id, eval_pack],
            ).fetchall()
        else:
            rows = self._con.execute(
                """
                SELECT log_id, space_id, question, normalized_question, embedding,
                       sql, sql_fingerprint, result_id, result_sha256, row_count,
                       data_version, grants_hash, asked_at, served_at, latency_ms,
                       eval_pack
                FROM answer_log
                WHERE space_id = ? AND grants_hash = ? AND eval_pack = ?
                ORDER BY asked_at
                """,
                [space_id, grants_hash, eval_pack],
            ).fetchall()
        out: list[LogRecord] = []
        for row in rows:
            vec = _vec(row[4])
            out.append(
                LogRecord(
                    log_id=str(row[0]),
                    space_id=str(row[1]),
                    question=str(row[2]),
                    normalized_question=str(row[3]),
                    embedding=vec,
                    sql=str(row[5]),
                    sql_fingerprint=str(row[6]),
                    result_id=str(row[7]),
                    result_sha256=str(row[8]),
                    row_count=int(row[9] or 0),
                    data_version=str(row[10]),
                    grants_hash=str(row[11]),
                    asked_at=str(row[12]),
                    served_at=str(row[13]),
                    latency_ms=int(row[14] or 0),
                    eval_pack=bool(row[15]),
                )
            )
        return out


def _vec(raw: Any) -> tuple[float, ...]:
    if isinstance(raw, (list, tuple)):
        try:
            return tuple(float(x) for x in raw)
        except (TypeError, ValueError):
            return ()
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return ()
        if isinstance(parsed, list):
            try:
                return tuple(float(x) for x in parsed)
            except (TypeError, ValueError):
                return ()
    return ()
