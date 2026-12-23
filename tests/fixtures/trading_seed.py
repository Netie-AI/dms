"""A made-up trading company, loaded into a real PostgreSQL or MariaDB.

Used by ``tests/test_sources_live.py``. Every name and figure is invented. The
rows are the same on both engines and on every run (fixed seed), so a figure
read through DMS can be compared with one worked out by SQL at the source.

On purpose it holds what real books hold: dates kept as text, as an integer and
as epoch seconds, keys that point at nobody, Malay and Chinese text, a reserved
word and a space in a column name, a table name with a space, a Chinese table
name, two tables with the same name in two schemas, integers past 2**53,
amounts with more digits than a float holds, NULLs, a view, and an empty table.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

ORDERS = 40_000
LINES = 160_000
BIG_ID = 9_007_199_254_740_993  # 2**53 + 1: a float cannot hold it
NEGERI = [
    ("SGR", "Selangor", "雪兰莪"),
    ("PNG", "Pulau Pinang", "槟城"),
    ("JHR", "Johor", "柔佛"),
    ("KUL", "Wilayah Persekutuan Kuala Lumpur", "吉隆坡"),
    ("SBH", "Sabah", "沙巴"),
]
_FIRST = [
    "Syarikat Maju",
    "Kedai Runcit Harapan",
    "永发贸易",
    "Perniagaan Jaya",
    "合记五金",
    "Sinar",
]
_LAST = ["Sdn Bhd", "Enterprise", "有限公司", "Trading", "& Anak-Anak"]

# (name, columns). ``{q}`` is not used: names are quoted by the loader.
# type tokens: PG type, MariaDB type
TABLES: list[tuple[str, list[tuple[str, str, str]], str, str]] = [
    (
        "negeri",
        [
            ("kod", "varchar(3)", "varchar(3)"),
            ("nama", "text", "varchar(80)"),
            ("名称", "text", "varchar(80)"),
        ],
        "kod",
        "",
    ),
    (
        "customers",
        [
            ("id", "bigint", "bigint"),
            ("name", "text", "varchar(120)"),
            ("negeri", "varchar(3)", "varchar(3)"),
            ("Credit Limit", "numeric(18,2)", "decimal(18,2)"),
            ("created_at", "timestamptz", "timestamp null"),
            ("active", "boolean", "tinyint(1)"),
        ],
        "id",
        "negeri>negeri.kod",
    ),
    (
        "suppliers",
        [
            ("id", "integer", "int"),
            ("name", "text", "varchar(120)"),
            ("country", "char(2)", "char(2)"),
        ],
        "id",
        "",
    ),
    (
        "products",
        [
            ("sku", "varchar(12)", "varchar(12)"),
            ("nama", "text", "varchar(120)"),
            ("group", "text", "varchar(40)"),
            ("supplier_id", "integer", "int"),
            ("cost", "numeric(18,4)", "decimal(18,4)"),
        ],
        "sku",
        "supplier_id>suppliers.id",
    ),
    (
        "warehouses",
        [
            ("code", "varchar(4)", "varchar(4)"),
            ("nama", "text", "varchar(80)"),
            ("negeri", "varchar(3)", "varchar(3)"),
        ],
        "code",
        "negeri>negeri.kod",
    ),
    (
        "employees",
        [
            ("id", "integer", "int"),
            ("name", "text", "varchar(80)"),
            ("manager_id", "integer", "int"),
            ("salary", "numeric(12,2)", "decimal(12,2)"),
            ("profile", "json", "json"),
        ],
        "id",
        "manager_id>employees.id",
    ),
    (
        "orders",
        [
            ("id", "bigint", "bigint"),
            ("customer_id", "bigint", "bigint"),
            ("Order Date", "text", "varchar(10)"),
            ("placed_at", "timestamptz", "datetime(6)"),
            ("status", "text", "varchar(20)"),
            ("wh", "varchar(4)", "varchar(4)"),
        ],
        "id",
        "customer_id>customers.id;wh>warehouses.code",
    ),
    (
        "order_lines",
        [
            ("order_id", "bigint", "bigint"),
            ("line_no", "smallint", "smallint"),
            ("sku", "varchar(12)", "varchar(12)"),
            ("qty", "integer", "int"),
            ("unit_price", "numeric(18,4)", "decimal(18,4)"),
            ("amount", "numeric(28,6)", "decimal(28,6)"),
        ],
        "order_id,line_no",
        "order_id>orders.id;sku>products.sku",
    ),
    (
        "invoices",
        [
            ("no", "varchar(16)", "varchar(16)"),
            ("order_id", "bigint", "bigint"),
            ("inv_date", "integer", "int"),
            ("total", "numeric(28,2)", "decimal(28,2)"),
            ("catatan", "text", "text"),
        ],
        "no",
        "order_id>orders.id",
    ),
    # No declared key: invoice_no may name an invoice that does not exist.
    (
        "payments",
        [
            ("ref", "varchar(20)", "varchar(20)"),
            ("invoice_no", "varchar(16)", "varchar(16)"),
            ("paid_epoch", "bigint", "bigint"),
            ("amount", "numeric(28,2)", "decimal(28,2)"),
        ],
        "",
        "",
    ),
    (
        "stock_moves",
        [
            ("id", "bigint", "bigint"),
            ("sku", "varchar(12)", "varchar(12)"),
            ("wh", "varchar(4)", "varchar(4)"),
            ("qty", "numeric(12,3)", "decimal(12,3)"),
            ("moved_on", "date", "date"),
        ],
        "id",
        "sku>products.sku;wh>warehouses.code",
    ),
    (
        "Purchase Orders",
        [
            ("po no", "varchar(10)", "varchar(10)"),
            ("supplier_id", "integer", "int"),
            ("select", "integer", "int"),
            ("nilai", "numeric(18,2)", "decimal(18,2)"),
        ],
        "po no",
        "supplier_id>suppliers.id",
    ),
    ("订单备注", [("id", "integer", "int"), ("备注", "text", "varchar(200)")], "id", ""),
    ("returns", [("id", "integer", "int"), ("reason", "text", "varchar(80)")], "id", ""),
    (
        "odd_types",
        [
            ("n", "integer", "int"),
            ("big", "numeric(38,10)", "decimal(38,10)"),
            ("bin", "bytea", "varbinary(16)"),
            ("clock", "time", "time"),
            ("ratio", "double precision", "double"),
            ("huge", "numeric(20,0)", "bigint unsigned"),
        ],
        "",
        "",
    ),
]
VIEW = "v_sales_by_status"


def rows(table: str) -> Iterator[tuple[Any, ...]]:
    """The rows of one table. The same on every call."""
    rnd = random.Random(f"trading:{table}")
    start = datetime(2025, 1, 1, tzinfo=UTC)
    if table == "negeri":
        yield from NEGERI
    elif table == "customers":
        for i in range(1, 801):
            name = f"{rnd.choice(_FIRST)} {i} {rnd.choice(_LAST)}"
            limit = None if i % 11 == 0 else Decimal(rnd.randrange(0, 90_000_000)) / 100
            yield (
                BIG_ID + i,
                name,
                rnd.choice(NEGERI)[0],
                limit,
                start + timedelta(minutes=i * 37),
                i % 7 != 0,
            )
    elif table == "suppliers":
        for i in range(1, 41):
            yield (i, f"Pembekal {i}" if i % 2 else f"供应商{i}", rnd.choice(["MY", "CN", "SG"]))
    elif table == "products":
        for i in range(1, 501):
            yield (
                f"SKU-{i:05d}",
                f"Barang {i}" if i % 3 else f"货品{i}",
                rnd.choice(["Besi", "Paip", "五金", "Cat"]),
                rnd.randint(1, 40),
                Decimal(rnd.randrange(1000, 9_999_999)) / 10_000,
            )
    elif table == "warehouses":
        for i, neg in enumerate(["SGR", "PNG", "JHR"], 1):
            yield (f"WH{i:02d}", f"Gudang {neg}", neg)
    elif table == "employees":
        for i in range(1, 61):
            yield (
                i,
                f"Staf {i}",
                None if i == 1 else max(1, i // 5),
                Decimal(3000 + i * 25),
                '{"lang": "ms"}',
            )
    elif table == "orders":
        for i in range(1, ORDERS + 1):
            day = date(2025, 1, 1) + timedelta(days=rnd.randrange(0, 360))
            text = day.strftime("%d/%m/%Y") if i % 97 else rnd.choice(["", "tiada", "31/02/2025"])
            stamp = start + timedelta(seconds=rnd.randrange(0, 360 * 86_400), microseconds=i % 1000)
            yield (
                i,
                BIG_ID + rnd.randint(1, 800),
                text,
                stamp,
                rnd.choice(["Dihantar", "Belum Bayar", "已取消", "dihantar ", None]),
                rnd.choice(["WH01", "WH02", "WH03"]),
            )
    elif table == "order_lines":
        for i in range(LINES):
            qty = rnd.randint(1, 500)
            price = Decimal(rnd.randrange(1, 99_999_999)) / 10_000
            amount = qty * price + (Decimal("123456789012345.678901") if i % 40_000 == 0 else 0)
            yield (i // 4 + 1, i % 4 + 1, f"SKU-{rnd.randint(1, 500):05d}", qty, price, amount)
    elif table == "invoices":
        for i in range(1, 36_001):
            day = date(2025, 1, 1) + timedelta(days=rnd.randrange(0, 360))
            yield (
                f"INV-{i:06d}",
                i,
                int(day.strftime("%Y%m%d")) if i % 53 else 0,
                Decimal(rnd.randrange(100, 99_999_999)) / 100,
                None if i % 5 else 'Bayaran lewat, 逾期 "30" hari\nsila hubungi',
            )
    elif table == "payments":
        for i in range(1, 30_001):
            inv = f"INV-{rnd.randint(1, 36_000):06d}" if i % 71 else f"INV-X{i}"
            yield (
                f"RCP-{i}",
                inv,
                int(start.timestamp()) + rnd.randrange(0, 360 * 86_400),
                Decimal(rnd.randrange(100, 9_999_999)) / 100,
            )
    elif table == "stock_moves":
        for i in range(1, 20_001):
            yield (
                i,
                f"SKU-{rnd.randint(1, 500):05d}",
                rnd.choice(["WH01", "WH02", "WH03"]),
                Decimal(rnd.randrange(-900_000, 1_000_000)) / 1000,
                date(2025, 1, 1) + timedelta(days=rnd.randrange(0, 360)),
            )
    elif table == "Purchase Orders":
        for i in range(1, 301):
            yield (f"PO{i}", rnd.randint(1, 40), i % 9, Decimal(rnd.randrange(1, 9_999_999)) / 100)
    elif table == "订单备注":
        for i in range(1, 51):
            yield (i, f"客户要求 {i} 号前送到")
    elif table == "odd_types":
        yield (
            1,
            Decimal("1234567890123456789012345678.0123456789"),
            b"\x00\xff\x10",
            "23:59:58",
            0.1,
            18_446_744_073_709_551_615,
        )
        yield (2, Decimal("-0.0000000001"), None, "00:00:00", -1e-300, 0)
        yield (3, None, b"", None, None, None)
        yield (3, None, b"", None, None, None)


def _q(kind: str, name: str) -> str:
    return f"`{name}`" if kind == "mysql" else f'"{name}"'


def load(con: Any, kind: str) -> int:
    """Create and fill the company in the open admin connection. Returns the row count."""
    my = kind == "mysql"
    cur = con.cursor()
    if my:
        cur.execute("SET time_zone = '+00:00'")
    total = 0
    for name, cols, pk, fks in TABLES:
        parts = [f"{_q(kind, c)} {m if my else p}" for c, p, m in cols]
        if pk:
            parts.append("PRIMARY KEY (" + ", ".join(_q(kind, c) for c in pk.split(",")) + ")")
        for fk in filter(None, fks.split(";")):
            col, _, target = fk.partition(">")
            parent, _, pcol = target.partition(".")
            parts.append(
                f"FOREIGN KEY ({_q(kind, col)}) REFERENCES {_q(kind, parent)} ({_q(kind, pcol)})"
            )
        cur.execute(f"CREATE TABLE {_q(kind, name)} ({', '.join(parts)})")
        batch: list[tuple[Any, ...]] = []
        names = ", ".join(_q(kind, c) for c, _p, _m in cols)
        if my:
            marks = ", ".join(["%s"] * len(cols))
            sql = f"INSERT INTO {_q(kind, name)} ({names}) VALUES ({marks})"
            for row in rows(name):
                batch.append(
                    tuple(v.replace(tzinfo=None) if isinstance(v, datetime) else v for v in row)
                )
                if len(batch) == 5000:
                    cur.executemany(sql, batch)
                    total += len(batch)
                    batch = []
            if batch:
                cur.executemany(sql, batch)
                total += len(batch)
        else:
            with cur.copy(f"COPY {_q(kind, name)} ({names}) FROM STDIN") as copy:
                for row in rows(name):
                    copy.write_row(row)
                    total += 1
    cur.execute(
        f"CREATE VIEW {VIEW} AS SELECT o.status, COUNT(*) AS n_lines, SUM(l.amount) AS amount "
        "FROM orders o JOIN order_lines l ON l.order_id = o.id GROUP BY o.status"
    )
    if not my:
        # The same bare name in a second schema, with other rows.
        cur.execute("CREATE SCHEMA gudang")
        cur.execute(
            "CREATE TABLE gudang.orders (id integer PRIMARY KEY, sku varchar(12) "
            "REFERENCES public.products (sku), kuantiti numeric(12,3) NOT NULL)"
        )
        cur.execute(
            "INSERT INTO gudang.orders SELECT g, 'SKU-' || lpad((g % 500 + 1)::text, 5, '0'), "
            "g * 1.125 FROM generate_series(1, 777) g"
        )
        total += 777
    con.commit()
    return total
