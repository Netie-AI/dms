"""Seeded synthetic Excel dump with row-level truth (DMS-INGEST-01 accept fixture).

Writes ``n_files`` workbooks and CSVs into a folder and returns the truth for
every sheet: how many rows the sheet holds, how many are data rows, and the
named reason for every other row. The lander's receipts must equal this truth
row for row, and landed plus named drops must equal the rows written.

Mess it carries, each a real export habit: header spelling and column order
vary per file (``Order ID``, `` order_id``, ``ORDER-ID``), a title row above the
header, blank rows, a repeated header at a page break, a total row, a trailing
note, a second table under the first, a stray cell past the last column,
multi-sheet workbooks, prose notes sheets, headerless number grids, byte-identical
duplicate files, CSV exports, and one corrupt workbook.

Workbooks are written with the stdlib OOXML writer (``dms_core.xlsx_ooxml``):
Excel is source-only (hard rule 5), so no openpyxl or xlsxwriter write is used.
A seed fixes the truth and every cell. Workbook bytes can still differ between
runs, because each zip entry carries the time it was written.

BENCH-02 owns the full benchmark generator (questions, answers, links). This one
only proves landing.

  python scripts/gen_excel_dump.py OUT_DIR [--files 1000] [--seed 20261212]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
_CORE = str(ROOT / "packages" / "core")
if _CORE not in sys.path:
    sys.path.insert(0, _CORE)

from dms_core.xlsx_ooxml import xlsx_workbook_bytes  # noqa: E402

DEFAULT_SEED = 20261212

#: Entity -> columns. Every entity has a numeric column, so no data row can
#: read as a header, and one ``measure`` column whose total the test re-sums.
ENTITIES: dict[str, dict[str, Any]] = {
    "orders": {
        "columns": [
            "order_id",
            "customer_id",
            "product_sku",
            "order_date",
            "qty",
            "unit_price_myr",
            "region",
        ],
        "measure": "qty",
    },
    "customers": {
        "columns": ["customer_id", "customer_name", "city", "segment", "credit_limit_myr"],
        "measure": "credit_limit_myr",
    },
    "products": {
        "columns": ["product_sku", "product_name", "category", "list_price_myr"],
        "measure": "list_price_myr",
    },
    "inventory": {
        "columns": ["warehouse", "product_sku", "on_hand", "as_of"],
        "measure": "on_hand",
    },
    "staff": {
        "columns": ["staff_id", "staff_name", "department", "hire_date", "salary_myr"],
        "measure": "salary_myr",
    },
    "payments": {
        "columns": ["payment_id", "order_id", "paid_on", "amount_myr", "method"],
        "measure": "amount_myr",
    },
}

_CITIES = ["Kuala Lumpur", "Penang", "Johor Bahru", "Ipoh", "Kuching", "Kota Kinabalu"]
_REGIONS = ["North", "South", "East", "West", "Central"]
_SEGMENTS = ["SME", "Enterprise", "Retail", "Public"]
_DEPTS = ["Finance", "Sales", "Ops", "HR", "IT"]
_CATS = ["Hardware", "Software", "Services", "Spares"]
_METHODS = ["FPX", "Card", "Cash", "Transfer"]
_FIRST = ["Aisyah", "Wei Ming", "Ravi", "Nurul", "Jason", "Mei Ling", "Hafiz", "Priya"]
_LAST = ["Tan", "Lim", "Abdullah", "Kumar", "Wong", "Ismail", "Lee", "Raj"]

_NOTE = (
    "Prepared by the regional finance team from the monthly ERP export; "
    "figures are unaudited and subject to revision."
)


def _header_variant(col: str, rng: random.Random) -> str:
    words = col.split("_")
    style = rng.randrange(5)
    if style == 0:
        return col
    if style == 1:
        return " ".join(w.capitalize() for w in words)
    if style == 2:
        return "-".join(w.upper() for w in words)
    if style == 3:
        return f"  {' '.join(words)} "
    return " ".join(w.capitalize() for w in words).replace(" Myr", " (MYR)")


def _value(col: str, i: int, rng: random.Random) -> Any:
    if col.endswith("_id"):
        return f"{col[0].upper()}{rng.randrange(1, 99999):05d}"
    if col == "product_sku":
        return f"PRD-{rng.randrange(1, 4000):04d}"
    if col in ("order_date", "hire_date", "as_of", "paid_on"):
        return f"2026-{rng.randrange(1, 13):02d}-{rng.randrange(1, 29):02d}"
    if col in ("qty", "on_hand"):
        return rng.randrange(1, 500)
    if col.endswith("_myr"):
        return round(rng.uniform(5, 50000), 2)
    if col == "region":
        return rng.choice(_REGIONS)
    if col == "city":
        return rng.choice(_CITIES)
    if col == "segment":
        return rng.choice(_SEGMENTS)
    if col == "department":
        return rng.choice(_DEPTS)
    if col == "category":
        return rng.choice(_CATS)
    if col == "method":
        return rng.choice(_METHODS)
    if col == "warehouse":
        return f"WH {rng.choice(_CITIES)}"
    if col.endswith("_name"):
        return f"{rng.choice(_FIRST)} {rng.choice(_LAST)}"
    return f"v{i}"


@dataclass
class SheetTruth:
    file: str
    sheet: str | None
    kind: str  # entity name, "notes", "headerless"
    rows_total: int
    data_rows: int
    drops: dict[str, int] = field(default_factory=dict)
    measure_sum: float = 0.0
    duplicate_of: str | None = None

    def drop(self, reason: str, n: int = 1) -> None:
        if n:
            self.drops[reason] = self.drops.get(reason, 0) + n


def _entity_sheet(entity: str, rng: random.Random, n_rows: int) -> tuple[list[list[Any]], dict]:
    """One entity table with mess. Returns the grid and its expected fates."""
    spec = ENTITIES[entity]
    cols = list(spec["columns"])
    rng.shuffle(cols)
    header = [_header_variant(c, rng) for c in cols]
    width = len(cols)
    grid: list[list[Any]] = []
    drops: dict[str, int] = {}
    measure_sum = 0.0
    data_rows = 0

    def add_drop(reason: str, n: int = 1) -> None:
        drops[reason] = drops.get(reason, 0) + n

    if rng.random() < 0.25:  # title row and a blank row above the header
        grid.append([f"{entity.capitalize()} export"])
        grid.append([None] * width)
        add_drop("above_header", 2)
    grid.append(header)
    add_drop("header_row")
    page = rng.random() < 0.15
    blank = rng.random() < 0.2
    stray = rng.random() < 0.1
    for i in range(n_rows):
        if page and i == n_rows // 2:
            grid.append(list(header))
            add_drop("duplicate_header")
        if blank and i == n_rows // 3:
            grid.append([None] * width)
            add_drop("blank_row")
        row = [_value(c, i, rng) for c in cols]
        if stray and i == n_rows - 1:
            grid.append([*row, "checked"])
            add_drop("cells_beyond_header")
            continue
        grid.append(row)
        data_rows += 1
        measure_sum += float(row[cols.index(spec["measure"])])
    tail = rng.random()
    if tail < 0.15:  # a total row, then everything after it is not data
        # The label is the first cell. A total whose label is not the first
        # non-empty cell is not caught by the trim rule (see the PR notes).
        total = [None] * width
        at = cols.index(spec["measure"])
        total[at if at else 1] = round(measure_sum, 2)
        total[0] = "Total"
        grid.append(total)
        grid.append([_NOTE])
        add_drop("total_row", 2)
    elif tail < 0.25:
        grid.append([_NOTE])
        add_drop("trailing_note")
    elif tail < 0.32:  # a second table under the first
        grid.append([None] * width)
        add_drop("blank_row")
        grid.append(["note_id", "note_type", "remark_code"])
        extra = rng.randrange(2, 6)
        for k in range(extra):
            grid.append([f"N{k}", "audit", rng.randrange(1, 9)])
        add_drop("second_table", 1 + extra)
    return grid, {"drops": drops, "data_rows": data_rows, "measure_sum": measure_sum}


def _notes_sheet(rng: random.Random) -> list[list[Any]]:
    return [[f"{_NOTE} Line {k + 1}."] for k in range(rng.randrange(3, 7))]


def _headerless_sheet(rng: random.Random) -> list[list[Any]]:
    return [[rng.randrange(1, 999) for _ in range(4)] for _ in range(rng.randrange(5, 25))]


def _csv_bytes(grid: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    for row in grid:
        w.writerow(["" if v is None else v for v in row])
    return buf.getvalue().encode("utf-8")


def generate_dump(
    out: Path,
    *,
    n_files: int = 1000,
    seed: int = DEFAULT_SEED,
    rows: tuple[int, int] = (20, 400),
    big_every: int = 0,
    big_rows: int = 20_000,
) -> dict[str, Any]:
    """Write the dump into ``out`` and return its truth (also ``out/../truth``).

    ``big_every``: every N-th file gets one ``big_rows`` orders sheet, so row
    groups and part roll-over are exercised. 0 turns it off.
    """
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    sheets: list[SheetTruth] = []
    written: dict[str, list[SheetTruth]] = {}
    names = list(ENTITIES)
    corrupt_at = n_files // 2
    for f in range(n_files):
        sub = f"batch_{f // 100:02d}"
        if f == corrupt_at:
            rel = f"{sub}/corrupt_{f:04d}.xlsx"
            (out / sub).mkdir(parents=True, exist_ok=True)
            (out / rel).write_bytes(b"PK\x03\x04 not really a workbook " + bytes(64))
            sheets.append(SheetTruth(rel, None, "corrupt", 0, 0))
            continue
        if written and rng.random() < 0.03:  # byte-identical copy of an earlier file
            src = rng.choice(sorted(written))
            # Named to sort after its original, so walk order meets it second.
            rel = f"{sub}/{Path(src).stem}_copy{f:04d}{Path(src).suffix}"
            (out / sub).mkdir(parents=True, exist_ok=True)
            (out / rel).write_bytes((out / src).read_bytes())
            for t in written[src]:
                dup = SheetTruth(rel, t.sheet, t.kind, t.rows_total, 0, duplicate_of=src)
                dup.drop("duplicate_file", t.rows_total)
                sheets.append(dup)
            continue
        as_csv = rng.random() < 0.1
        n_sheets = 1 if as_csv else rng.choice([1, 1, 1, 2, 3])
        book: list[tuple[str, list[list[Any]]]] = []
        truths: list[SheetTruth] = []
        stem = f"export_{f:04d}"
        rel = f"{sub}/{stem}.{'csv' if as_csv else 'xlsx'}"
        for s in range(n_sheets):
            roll = rng.random()
            if not as_csv and s > 0 and roll < 0.25:
                kind = "notes"
                grid = _notes_sheet(rng)
                t = SheetTruth(rel, None, kind, len(grid), 0)
                t.drop("unstructured:prose_or_notes_not_tabular", len(grid))
            elif not as_csv and s > 0 and roll < 0.35:
                kind = "headerless"
                grid = _headerless_sheet(rng)
                t = SheetTruth(rel, None, kind, len(grid), 0)
                t.drop("headerless:no_header_row_scored", len(grid))
            else:
                kind = rng.choice(names)
                n = rng.randrange(*rows)
                if big_every and f % big_every == 0 and s == 0:
                    kind, n = "orders", big_rows
                grid, fx = _entity_sheet(kind, rng, n)
                t = SheetTruth(
                    rel, None, kind, len(grid), fx["data_rows"], measure_sum=fx["measure_sum"]
                )
                for reason, k in fx["drops"].items():
                    t.drop(reason, k)
            sheet_name = None if as_csv else f"{kind.capitalize()}{s + 1}"
            t.sheet = sheet_name
            book.append((sheet_name or stem, grid))
            truths.append(t)
        (out / sub).mkdir(parents=True, exist_ok=True)
        if as_csv:
            (out / rel).write_bytes(_csv_bytes(book[0][1]))
        else:
            (out / rel).write_bytes(xlsx_workbook_bytes(book))
        written[rel] = truths
        sheets.extend(truths)

    rows_total = sum(t.rows_total for t in sheets)
    measure: dict[str, float] = {}
    for t in sheets:
        if t.kind in ENTITIES and t.duplicate_of is None:
            measure[t.kind] = measure.get(t.kind, 0.0) + t.measure_sum
    return {
        "seed": seed,
        "n_files": n_files,
        "rows_total": rows_total,
        "data_rows": sum(t.data_rows for t in sheets),
        "measure_sum": measure,
        "sheets": [t.__dict__ for t in sheets],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("out", type=Path)
    ap.add_argument("--files", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--big-every", type=int, default=0)
    ap.add_argument("--truth", type=Path, help="write the truth JSON here")
    args = ap.parse_args(argv)
    truth = generate_dump(args.out, n_files=args.files, seed=args.seed, big_every=args.big_every)
    if args.truth:
        args.truth.write_text(json.dumps(truth, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: truth[k] for k in ("seed", "n_files", "rows_total", "data_rows")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
