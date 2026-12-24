"""K13 handover: prove every record of the old system arrived before it is switched off.

    DMS_FDE_KIT=1 python scripts/fde/kit.py handover --engagement acme/ [--show-values]

Read-only on both systems. No AI model, no write to either side, no data moved
between them. Each side is either a landed DuckDB file (``landed: path``) or a
live source read through ``dms_executor.db_connector`` (``kind: sqlserver`` and
the rest), which lands a copy under ``runs/<stamp>-handover/work/`` first.

engagement.yaml::

    handover:
      mapping: handover_map.yaml        # approved_by / approved_at inside
      old: {landed: old.duckdb}         # or {kind, host, port, database, user, password_env}
      new: {kind: postgresql, host: 10.0.0.5, database: erp, user: ro, password_env: NEW_PW}
      max_rows: 5000000                 # a longer table is cut, and then BLOCKED
      memory_limit: 2GB

An unapproved or incomplete mapping is refused before any row is read: the
report lists what is unmapped on both sides. A table that was cut, could not be
read or has no key is BLOCKED. Nothing here defaults to PASS.

Outputs: ``report.json``, ``report.md``, and ``findings/<table>.csv`` per
mapped table. Values in findings appear only with ``--show-values``; a column
``dms_core.pii`` reads as personal stays masked even then.
"""

from __future__ import annotations

import os
import sys

_FDE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _FDE not in sys.path:
    sys.path.insert(0, _FDE)

import argparse  # noqa: E402
import time  # noqa: E402
from datetime import datetime  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

import handover_compare as hc  # noqa: E402
import report  # noqa: E402

from kits._boot import boot  # noqa: E402

boot()

KIT, STAGE = "handover", "K13"
SOURCE = "scripts/fde/kits/handover.py"
FLAG = "DMS_FDE_KIT"
DEFAULT_MAPPING = "handover_map.yaml"

CATALOGUE: tuple[tuple[str, str, str], ...] = (
    ("K13.01", "Mapping approved by a named person", "critical"),
    ("K13.02", "Mapping complete on both sides", "critical"),
    ("K13.03", "Every mapped table read in full", "critical"),
    ("K13.10", "Rows match by key, per table", "critical"),
    ("K13.20", "Totals match per unit, per table", "high"),
    ("K13.30", "Declared links still resolve", "high"),
    ("K13.40", "Merged tables hold no unexplained rows", "high"),
)
_SEV = {cid: sev for cid, _t, sev in CATALOGUE}
_TITLE = {cid: title for cid, title, _s in CATALOGUE}


class ConfigError(Exception):
    pass


def _check(
    cid: str, status: str, evidence: dict[str, Any], fix: str = "", title: str = ""
) -> dict[str, Any]:
    base = cid if cid in _SEV else cid.rsplit(".", 1)[0]
    return report.make_check(
        id=cid,
        title=title or _TITLE[base],
        severity=_SEV[base],
        status=status,
        evidence=evidence,
        fix=fix,
        source=SOURCE,
    )


# --------------------------------------------------------------------------- sides


class Side:
    """One system. ``file`` is the DuckDB copy compared; a live side lands it first."""

    def __init__(self, label: str, spec: Any, directory: Path, work: Path) -> None:
        if not isinstance(spec, dict) or not spec:
            raise ConfigError(f"handover.{label} is missing: give landed: <file> or a source")
        self.label = label
        self.spec = spec
        self.schema = str(spec["schema"]) if spec.get("schema") else None
        self.live = "landed" not in spec
        self.names: hc.Catalog = {}
        self.cfg: Any = None
        if self.live:
            self.cfg = self._config(spec)
            self.file = work / f"{label}.duckdb"
        else:
            path = Path(str(spec["landed"]))
            self.file = path if path.is_absolute() else directory / path
            if not self.file.is_file():
                raise ConfigError(f"handover.{label}.landed: {self.file.name} not found")

    @staticmethod
    def _config(spec: dict[str, Any]) -> Any:
        from dms_executor.db_connector import DEFAULT_ODBC_DRIVER, SourceConfig

        env = str(spec.get("password_env") or "FDE_SOURCE_PASSWORD")
        try:
            return SourceConfig(
                kind=str(spec.get("kind") or ""),  # type: ignore[arg-type]
                host=str(spec.get("host") or ""),
                port=int(spec["port"]) if spec.get("port") else None,
                database=str(spec.get("database") or ""),
                user=str(spec.get("user") or ""),
                password=os.environ.get(env, ""),
                encrypt=bool(spec.get("encrypt", True)),
                trust_server_certificate=bool(spec.get("trust_server_certificate", False)),
                odbc_driver=str(spec.get("odbc_driver") or DEFAULT_ODBC_DRIVER),
            )
        except ValueError as exc:
            raise ConfigError(f"source: {exc}") from None

    def password_env(self) -> str:
        return str(self.spec.get("password_env") or "FDE_SOURCE_PASSWORD") if self.live else ""

    def read_names(self) -> hc.Catalog:
        """Table and column names, before any row is read."""
        if not self.live:
            import duckdb

            con = duckdb.connect(":memory:")
            try:
                con.execute(f"ATTACH {hc.lit(str(self.file))} AS s (READ_ONLY)")
                self.names = hc.catalog_duckdb(con, "s", self.schema)
            finally:
                con.close()
            return self.names
        from dms_executor.db_connector import (
            connect,
            list_source_column_types,
            list_source_tables,
            preview_source_table,
        )

        out: hc.Catalog = {}
        bare: list[Any] = []
        with connect(self.cfg) as con:
            for t in list_source_tables(self.cfg, con=con):
                declared = list_source_column_types(self.cfg, con, t, None)
                if declared is None:
                    bare.append(t)
                    continue
                out[t.qualified] = hc.TableInfo(t.qualified, columns=dict.fromkeys(declared, ""))
        for t in bare:
            cols, _rows = preview_source_table(self.cfg, t.name, schema=t.schema, limit=1)
            out[t.qualified] = hc.TableInfo(t.qualified, columns=dict.fromkeys(cols, ""))
        self.names = dict(sorted(out.items()))
        return self.names

    def land(self, wanted: list[str], max_rows: int) -> dict[str, Any]:
        """Copy the mapped tables of a live side into ``self.file``. Returns pulls and errors."""
        if not self.live:
            return {}
        from dms_executor.db_connector import (
            SourceConnectionError,
            ingest_source_database,
            ingest_source_table,
        )

        if self.file.exists():
            self.file.unlink()
        self.file.parent.mkdir(parents=True, exist_ok=True)
        pulls: dict[str, Any] = {}
        errors: dict[str, str] = {}
        try:
            extract = ingest_source_database(
                self.cfg, tables=wanted, max_rows=max_rows, path=self.file
            )
            for p in extract.pulls:
                pulls[p.source.split("#", 1)[1]] = p
            for name in extract.skipped:
                errors[name] = "not readable by this login"
        except Exception:  # noqa: BLE001 - find the table that broke, one at a time
            for name in wanted:
                schema, _, table = name.rpartition(".")
                try:
                    p = ingest_source_table(
                        self.cfg, table, schema=schema or None, max_rows=max_rows, path=self.file
                    )
                    pulls[p.source.split("#", 1)[1]] = p
                except SourceConnectionError as exc:
                    errors[name] = str(exc)
                except Exception as exc:  # noqa: BLE001 - the driver text is not echoed
                    errors[name] = type(exc).__name__
        return {"pulls": pulls, "errors": errors}

    def catalog(self, con: Any, alias: str, landed: dict[str, Any]) -> hc.Catalog:
        """The relations compared, read from the attached copy."""
        if not self.live:
            return hc.catalog_duckdb(con, alias, self.schema)
        files = hc.catalog_duckdb(con, alias, "bronze")
        out: hc.Catalog = {}
        for name, info in self.names.items():
            if name in landed.get("errors", {}):
                out[name] = hc.TableInfo(name, columns=info.columns, error=landed["errors"][name])
                continue
            pull = landed.get("pulls", {}).get(name)
            if pull is None:
                out[name] = info  # not mapped, not landed, never compared
                continue
            bronze = pull.bronze_table.split(".", 1)[-1]
            got = files.get(bronze)
            if got is None:
                out[name] = hc.TableInfo(name, columns=info.columns, error="landed copy missing")
                continue
            error = ""
            if {c.casefold() for c in got.columns} != {c.casefold() for c in info.columns}:
                error = "column names changed on landing (" + (pull.note or "renamed") + ")"
            out[name] = hc.TableInfo(
                name,
                relation=got.relation,
                columns=got.columns,
                truncated=bool(pull.truncated or got.truncated),
                error=error,
            )
        return out


# --------------------------------------------------------------------------- run


def _mapping_path(directory: Path, section: dict[str, Any]) -> Path:
    path = Path(str(section.get("mapping") or DEFAULT_MAPPING))
    return path if path.is_absolute() else directory / path


def _engagement_report(data: dict[str, Any], directory: Path, show_values: bool) -> dict[str, Any]:
    doc = report.new_report(
        kit=KIT,
        stage=STAGE,
        engagement=str(data.get("name") or directory.name),
        tenant_id=str(data.get("tenant_id") or ""),
        flags={FLAG: "1" if os.environ.get(FLAG) == "1" else "off"},
    )
    doc["metrics"] = {"show_values": bool(show_values)}
    return doc


def _wanted(side: Side, mapping: hc.Mapping, attr: str) -> list[str]:
    names = []
    for t in mapping.tables:
        hit = hc.resolve(getattr(t, attr), side.names)
        if hit and hit not in names:
            names.append(hit)
    return names


def run(
    directory: Path,
    data: dict[str, Any],
    run_dir: Path,
    *,
    show_values: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """One handover report. Writes ``findings/*.csv`` (and live copies) under ``run_dir``."""
    started = time.perf_counter()
    doc = _engagement_report(data, directory, show_values)
    section = data.get(KIT) if isinstance(data.get(KIT), dict) else {}
    assert isinstance(section, dict)
    path = _mapping_path(directory, section)
    if not path.is_file():
        report.add_check(
            doc,
            _check(
                "K13.01",
                "BLOCKED",
                {"mapping": path.name, "problems": ["mapping file not found"]},
                f"Write {path.name}: old table and column to new table and column, signed with "
                "approved_by and approved_at. See docs/handover-check.md.",
            ),
        )
        return report.finish(doc)
    try:
        mapping = hc.load_mapping(path)
    except hc.MappingError as exc:
        report.add_check(
            doc,
            _check(
                "K13.01",
                "BLOCKED",
                {"mapping": path.name, "problems": exc.problems},
                "Fix the mapping file, have the steward approve it again, then rerun.",
            ),
        )
        return report.finish(doc)
    work = run_dir / "work"
    try:
        old = Side("old", section.get("old"), directory, work)
        new = Side("new", section.get("new"), directory, work)
        max_rows = int(section.get("max_rows") or _default_max_rows())
        memory = str(section.get("memory_limit") or "2GB")
        threads = int(section.get("threads") or 2)
    except (ConfigError, ValueError, TypeError) as exc:
        report.add_check(
            doc,
            _check(
                "K13.03",
                "BLOCKED",
                {"reason": str(exc) if isinstance(exc, ConfigError) else type(exc).__name__},
                "Set handover.old and handover.new in engagement.yaml.",
            ),
        )
        return report.finish(doc)
    doc["metrics"]["mapping_sha256"] = mapping.sha256
    doc["metrics"]["max_rows"] = max_rows

    unreadable: dict[str, str] = {}
    for side in (old, new):
        try:
            side.read_names()
        except Exception as exc:  # noqa: BLE001 - a side that cannot list its tables
            msg = str(exc) if type(exc).__name__ == "SourceConnectionError" else ""
            unreadable[side.label] = msg or type(exc).__name__
    if unreadable:
        report.add_check(
            doc,
            _check(
                "K13.03",
                "BLOCKED",
                {"unreadable_sides": unreadable},
                "Check the login, the network path and the driver, then rerun.",
            ),
        )
        return report.finish(doc)

    approval = hc.approval_problems(mapping, now)
    report.add_check(
        doc,
        _check(
            "K13.01",
            "BLOCKED" if approval else "PASS",
            {
                "mapping": path.name,
                "sha256": mapping.sha256,
                "approved_by": mapping.approved_by,
                "approved_at": mapping.approved_at,
                "problems": approval,
            },
            ""
            if not approval
            else "The steward who checked the mapping fills in approved_by "
            "and approved_at. The kit does not run on an unsigned mapping.",
        ),
    )
    gaps = hc.completeness(mapping, old.names, new.names)
    complete = hc.is_complete(gaps)
    report.add_check(
        doc,
        _check(
            "K13.02",
            "PASS" if complete else "BLOCKED",
            {k: v for k, v in gaps.items() if v} or {"unmapped": "none"},
            ""
            if complete
            else "Map every table and column, or list it under not_moved / new_only "
            "(not_moved_tables / new_only_tables) with a reason. Then approve again.",
        ),
    )
    if approval or not complete:
        return report.finish(doc)

    try:
        landed = {
            "old": old.land(_wanted(old, mapping, "old"), max_rows),
            "new": new.land(_wanted(new, mapping, "new"), max_rows),
        }
        spill = Path(str(section["temp_dir"])) if section.get("temp_dir") else work / "spill"
        con = hc.open_sides(
            old.file, new.file, memory_limit=memory, threads=threads, temp_dir=spill
        )
        try:
            cats = {
                "old": old.catalog(con, "o", landed["old"]),
                "new": new.catalog(con, "n", landed["new"]),
            }
            result = hc.compare(
                con, mapping, cats["old"], cats["new"], run_dir, show_values=show_values
            )
        finally:
            con.close()
    except Exception as exc:  # noqa: BLE001 - a run that broke proves nothing
        msg = str(exc) if type(exc).__name__ == "SourceConnectionError" else ""
        report.add_check(
            doc,
            _check(
                "K13.03",
                "BLOCKED",
                {"error": msg or type(exc).__name__},
                "The copies could not be landed, opened or compared. The driver text is "
                "not stored. Fix the cause and rerun.",
            ),
        )
        return report.finish(doc)
    _add_results(doc, mapping, cats, result, max_rows)
    doc["metrics"]["seconds"] = round(time.perf_counter() - started, 3)
    if any(s.live for s in (old, new)):
        doc["artifacts"].append("work/ holds the landed copies; delete it after the sign-off")
    return report.finish(doc)


def _default_max_rows() -> int:
    from dms_executor.db_connector import COPY_MAX_ROWS

    return int(COPY_MAX_ROWS)


def _add_results(
    doc: dict[str, Any],
    mapping: hc.Mapping,
    cats: dict[str, hc.Catalog],
    result: dict[str, Any],
    max_rows: int,
) -> None:
    cut: list[str] = []
    bad: dict[str, str] = {}
    for t in mapping.tables:
        for side, attr in (("old", "old"), ("new", "new")):
            name = hc.resolve(getattr(t, attr), cats[side])
            info = cats[side].get(name or "")
            if info is None:
                bad[f"{side}:{getattr(t, attr)}"] = "not found"
            elif info.error:
                bad[f"{side}:{name}"] = info.error
            elif info.truncated:
                cut.append(f"{side}:{name}")
    reads_ok = not cut and not bad
    report.add_check(
        doc,
        _check(
            "K13.03",
            "PASS" if reads_ok else "BLOCKED",
            {"truncated": sorted(set(cut)), "unreadable": bad, "max_rows": max_rows},
            ""
            if reads_ok
            else "A cut or unread table proves nothing. Raise handover.max_rows or fix the "
            "read, then rerun. Those tables are BLOCKED and claim no missing or extra row.",
        ),
    )
    totals: dict[str, int] = {}
    rule_rows = 0
    for i, res in enumerate(result["tables"], start=1):
        body = res.to_dict()
        for kind, n in res.counts.items():
            totals[kind] = totals.get(kind, 0) + n
        rule_rows += sum(res.matched_by_rule.values())
        fix = ""
        if res.status == "BLOCKED":
            fix = "This table was not compared: " + "; ".join(res.blocked)
        elif res.status == "FAIL":
            fix = f"Read {res.csv}. Each row names the key and the column. Fix the move and rerun."
        rows_ev = {k: v for k, v in body.items() if k not in ("totals", "totals_status")}
        report.add_check(
            doc,
            _check(
                f"K13.10.{i:02d}", res.status, rows_ev, fix, title=f"Rows match: {res.entry.label}"
            ),
        )
        if res.totals_status:
            report.add_check(
                doc,
                _check(
                    f"K13.20.{i:02d}",
                    res.totals_status,
                    {"totals": res.totals, "not_totalled": res.not_totalled},
                    ""
                    if res.totals_status == "PASS"
                    else "A total differs, or the table was not read in full. Find the rows "
                    "in the findings file; a total alone does not say which row.",
                    title=f"Totals match: {res.entry.label}",
                ),
            )
    links = result.get("links")
    if links is not None:
        report.add_check(
            doc,
            _check(
                "K13.30",
                links["status"],
                links,
                "" if links["status"] == "PASS" else f"Read {links['findings_csv']}.",
            ),
        )
    merges = result.get("merges") or {}
    if merges:
        status = "PASS"
        if any(m["status"] == "FAIL" for m in merges.values()):
            status = "FAIL"
        elif any(m["status"] == "BLOCKED" for m in merges.values()):
            status = "BLOCKED"
        report.add_check(
            doc,
            _check(
                "K13.40",
                status,
                {"merged": merges},
                ""
                if status == "PASS"
                else "Rows in a merged table match no declared "
                "discriminator value. Declare the source, or find where they came from.",
            ),
        )
    doc["metrics"].update(
        {
            "tables": len(result["tables"]),
            "blocked_tables": [r.entry.label for r in result["tables"] if r.status == "BLOCKED"],
            "findings": totals,
            "rows_matched_only_by_a_rule": rule_rows,
            "rows_old": sum(int(r.rows.get("old_read", 0)) for r in result["tables"]),
            "rows_new": sum(int(r.rows.get("new_read", 0)) for r in result["tables"]),
        }
    )


def run_ctx(ctx: Any) -> dict[str, Any]:
    """Registry entry: ``ctx`` carries ``engagement_dir``, ``engagement`` and ``run_dir``."""
    return run(Path(ctx.engagement_dir), dict(ctx.engagement), Path(ctx.run_dir))


def register() -> None:
    from kits import KitSpec
    from kits import register as add

    add(KitSpec(name=KIT, stage=STAGE, run=run_ctx, catalogue=CATALOGUE, pipeline=False))


register()


def _secrets(data: dict[str, Any]) -> list[str]:
    section = data.get(KIT) if isinstance(data.get(KIT), dict) else {}
    names = []
    for label in ("old", "new"):
        spec = (section or {}).get(label)
        if isinstance(spec, dict) and "landed" not in spec:
            names.append(str(spec.get("password_env") or "FDE_SOURCE_PASSWORD"))
    return report.secret_values(names)


def _run_dir(directory: Path) -> Path:
    from datetime import UTC

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dest = directory / "runs" / f"{stamp}-{KIT}"
    suffix = 2
    while dest.exists():
        dest = directory / "runs" / f"{stamp}-{KIT}-{suffix}"
        suffix += 1
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fde-handover", description="K13 handover record check")
    ap.add_argument("--engagement", required=True)
    ap.add_argument(
        "--show-values",
        action="store_true",
        help="write old and new values into findings; personal-data columns stay masked",
    )
    args = ap.parse_args(argv)
    if os.environ.get(FLAG) != "1":
        print("fde_kit_disabled", file=sys.stderr)
        return 2
    from kits.engage import EngageError, load

    try:
        directory, data = load(Path(args.engagement))
    except EngageError as exc:
        print(exc.code, file=sys.stderr)
        return 2
    run_dir = _run_dir(directory)
    doc = run(directory, data, run_dir, show_values=args.show_values)
    secrets = _secrets(data)
    report.write_report(run_dir, doc, secrets)
    report.scrub_tree(run_dir, secrets)
    print(f"[{doc['status']}] {run_dir}")
    return {"PASS": 0, "BLOCKED": 3}.get(str(doc["status"]), 1)


if __name__ == "__main__":
    raise SystemExit(main())
