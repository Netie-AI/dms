"""Registered results: one immutable file per result, with a manifest.

DMS-PYSBX-01. The analysis sandbox reads registered Parquet results and its
outputs (tables, metrics, charts) come back as new registered results, so
every figure an answer cites has a stable ``result_id``, an exact row count
and a sha256.

Layout: ``<root>/<result_id>/data.<ext>`` plus ``manifest.json``. The data
file is made read-only on registration. Nothing is ever cut: a table result
is the whole file, and ``row_count`` is read from the Parquet footer.

ponytail: files on disk under ``DMS_RESULTS_DIR``. Swap: the result store of
DMS-FULLRES-01 (the same record, one row per result in the ``dms`` schema)
once it lands; this module is then its file backend.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

RESULTS_DIR_ENV = "DMS_RESULTS_DIR"

#: Output suffix -> (kind, media type). Anything else is not a result.
KINDS: dict[str, tuple[str, str]] = {
    ".parquet": ("table", "application/vnd.apache.parquet"),
    ".json": ("metrics", "application/json"),
    ".png": ("chart", "image/png"),
    ".svg": ("chart", "image/svg+xml"),
}


@dataclass(frozen=True)
class ResultRecord:
    result_id: str
    kind: str
    media_type: str
    path: str
    bytes: int
    sha256: str
    created_at: str
    name: str
    row_count: int | None = None
    columns: list[dict[str, str]] = field(default_factory=list)
    source: dict[str, Any] = field(default_factory=dict)

    def public(self) -> dict[str, Any]:
        """The record without the host path. Safe to hand to a model."""
        body = asdict(self)
        body.pop("path")
        return body


def default_root() -> Path:
    raw = os.environ.get(RESULTS_DIR_ENV, "").strip()
    return Path(raw) if raw else Path(tempfile.gettempdir()) / "dms-results"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _parquet_shape(path: Path) -> tuple[int, list[dict[str, str]]]:
    import pyarrow.parquet as pq

    meta = pq.ParquetFile(path)
    schema = meta.schema_arrow
    cols = [{"name": f.name, "type": str(f.type)} for f in schema]
    return int(meta.metadata.num_rows), cols


class ResultRegistry:
    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else default_root()
        self.root.mkdir(parents=True, exist_ok=True)

    def register_file(
        self,
        src: Path,
        *,
        name: str | None = None,
        source: dict[str, Any] | None = None,
        move: bool = False,
    ) -> ResultRecord:
        """Register ``src`` as a new result. ``move`` renames instead of copying.

        Raises ``ValueError`` for a suffix outside ``KINDS``, a symlink, or a
        Parquet file that does not read.
        """
        src = Path(src)
        if src.is_symlink() or not src.is_file():
            raise ValueError(f"not a regular file: {src.name}")
        suffix = src.suffix.lower()
        if suffix not in KINDS:
            raise ValueError(f"unsupported result type: {suffix or src.name}")
        kind, media = KINDS[suffix]
        result_id = "res_" + uuid.uuid4().hex
        home = self.root / result_id
        home.mkdir(parents=True)
        dest = home / ("data" + suffix)
        try:
            if move:
                try:
                    os.replace(src, dest)
                except OSError:
                    shutil.copyfile(src, dest)
                    src.unlink()
            else:
                shutil.copyfile(src, dest)
            row_count: int | None = None
            columns: list[dict[str, str]] = []
            if kind == "table":
                row_count, columns = _parquet_shape(dest)
            elif media == "application/json":
                json.loads(dest.read_text(encoding="utf-8"))
            dest.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            record = ResultRecord(
                result_id=result_id,
                kind=kind,
                media_type=media,
                path=str(dest),
                bytes=dest.stat().st_size,
                sha256=_sha256(dest),
                created_at=datetime.now(UTC).isoformat(),
                name=name or src.stem,
                row_count=row_count,
                columns=columns,
                source=dict(source or {}),
            )
        except Exception as exc:
            shutil.rmtree(home, ignore_errors=True)
            if isinstance(exc, ValueError):
                raise
            raise ValueError(f"unreadable {kind} result {src.name}: {exc}") from exc
        manifest = home / "manifest.json"
        manifest.write_text(json.dumps(asdict(record), sort_keys=True, indent=2), encoding="utf-8")
        manifest.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        # No rename over the data file, no new file beside it.
        home.chmod(0o555)
        return record

    def get(self, result_id: str) -> ResultRecord | None:
        if not result_id.startswith("res_") or not result_id[4:].isalnum():
            return None
        manifest = self.root / result_id / "manifest.json"
        if not manifest.is_file():
            return None
        return ResultRecord(**json.loads(manifest.read_text(encoding="utf-8")))

    def discard(self, result_id: str) -> None:
        """Remove a result registered by a run that then failed."""
        if self.get(result_id) is not None:
            home = self.root / result_id
            home.chmod(0o755)
            shutil.rmtree(home, ignore_errors=True)

    def list(self) -> list[ResultRecord]:
        found = [self.get(p.name) for p in sorted(self.root.iterdir()) if p.is_dir()]
        return [r for r in found if r is not None]
