"""S3 and Azure Blob files as tables, over the wire, against stand-ins for both.

S3 is moto's server: real HTTP, real paging, real ranges and ETags, no signature check.
The signature is compared with botocore's own. Azure is Azurite when
``DMS_TEST_AZURITE_PORT`` names one: it does check the signature. No real AWS or Azure
account was used. ``DMS_TEST_OBJECTS_BIG=1`` adds files up to 200 MB.
"""

from __future__ import annotations

import http.server
import io
import json
import os
import random
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from dms_executor.connectors import (
    ConnectProbeError,
    ConnectQueryError,
    governed_ask,
    iter_governed_export,
    probe_source,
)
from dms_executor.drivers import DriverError, http_cap, object_store, s3
from dms_executor.drivers.object_store import StoredFile, group_files, text_type
from dms_executor.drivers.s3_sign import signed_url

ACCESS, SECRET = "AKIDTEST", "secret-" + uuid4().hex
#: Azurite's published development account. Not a secret.
AZURE_ACCOUNT = "devstoreaccount1"
AZURE_KEY = (
    "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=="
)


class Bucket:
    """One bucket or container, and how DMS is pointed at it."""

    def __init__(self, kind: str, port: int, name: str, put: Callable[[str, bytes], None]) -> None:
        self.kind, self.port, self.name, self.put = kind, port, name, put

    def where(self, **over: Any) -> dict[str, Any]:
        login = (AZURE_ACCOUNT, AZURE_KEY) if self.kind == "azure_blob" else (ACCESS, SECRET)
        base = {
            "kind": self.kind,
            "host": "127.0.0.1",
            "port": self.port,
            "database": self.name,
            "user": login[0],
            "password": login[1],
        }
        return {**base, **over}

    def ask(self, sql: str, *tables: str, **over: Any) -> dict[str, Any]:
        return governed_ask(**self.where(), sql=sql, grantable=set(tables), **over)


@pytest.fixture(scope="module")
def s3_client() -> Iterator[Any]:
    pytest.importorskip("moto")
    boto3 = pytest.importorskip("boto3")
    from moto.server import ThreadedMotoServer

    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    _host, port = server.get_host_and_port()
    client = boto3.client(
        "s3",
        endpoint_url=f"http://127.0.0.1:{port}",
        aws_access_key_id=ACCESS,
        aws_secret_access_key=SECRET,
        region_name="us-east-1",
    )
    client.dms_port = port
    yield client
    server.stop()


@pytest.fixture(params=["s3", "azure_blob"])
def bucket(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    monkeypatch.setenv("DMS_CONNECT_S3", "1")
    monkeypatch.setenv("DMS_CONNECT_AZURE", "1")
    object_store.reset_cache()
    name = f"b{uuid4().hex[:12]}"
    if request.param == "s3":
        client = request.getfixturevalue("s3_client")
        client.create_bucket(Bucket=name)

        def put(key: str, body: bytes) -> None:
            client.put_object(Bucket=name, Key=key, Body=body)

        yield Bucket("s3", client.dms_port, name, put)
    else:
        port = int(os.environ.get("DMS_TEST_AZURITE_PORT", "0"))
        if not port:
            pytest.skip("DMS_TEST_AZURITE_PORT is not set")
        _azure_put(port, name, "", b"", {"restype": "container"})
        yield Bucket(
            "azure_blob", port, name, lambda key, body: _azure_put(port, name, key, body, {})
        )
    object_store.reset_cache()


def _azure_put(port: int, container: str, key: str, body: bytes, query: dict[str, str]) -> None:
    import urllib.request
    from urllib.parse import quote, urlencode

    from dms_executor.drivers.azure_sign import sign

    url = f"http://127.0.0.1:{port}/{AZURE_ACCOUNT}/{container}"
    url += f"/{quote(key)}" if key else ""
    url += "?" + urlencode(query) if query else ""
    kind = "application/octet-stream"
    url, headers = sign(
        "PUT",
        url,
        account=AZURE_ACCOUNT,
        key_b64=AZURE_KEY,
        query=query,
        extra_headers={"x-ms-blob-type": "BlockBlob"} if key else {},
        payload=body,
        content_type=kind,
    )
    req = urllib.request.Request(url, data=body, headers=headers, method="PUT")
    urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=60).read()


def _csv(rows: list[tuple[Any, ...]], *header: str) -> bytes:
    lines = [",".join(header), *(",".join(str(v) for v in row) for row in rows)]
    return ("\n".join(lines) + "\n").encode()


def _parquet(**columns: Any) -> bytes:
    import pyarrow as pa
    import pyarrow.parquet as pq

    out = io.BytesIO()
    pq.write_table(pa.table(columns), out)
    return out.getvalue()


# ---------------------------------------------------------------- listing
def test_every_page_of_a_long_listing_is_read(bucket: Bucket) -> None:
    n = 2_300 if bucket.kind == "s3" else 5_100  # over one page of each server
    rng = random.Random(7)
    amounts = [rng.randrange(1, 10_000) for _ in range(n)]
    for i, amount in enumerate(amounts):
        bucket.put(f"sales/part-{i:05d}.csv", _csv([(i, amount)], "id", "amount"))
    bucket.put("zz.csv", _csv([(1,)], "a"))
    probe = probe_source(**bucket.where())
    assert probe["tables"] == ["sales", "zz"]
    assert probe["schema_map"]["listed_objects"] == n + 1
    assert probe["schema_map"]["truncated_catalog"] is False
    got = bucket.ask("SELECT COUNT(*) AS n, SUM(amount) AS t FROM sales", "sales")
    assert got["rows"] == [{"n": n, "t": sum(amounts)}]


def test_a_listing_that_was_cut_answers_nothing_from_the_cut_folder(
    bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    bucket.put("a.csv", _csv([(1,)], "x"))
    for i in range(6):
        bucket.put(f"sales/{i}.csv", _csv([(i, 10)], "id", "amount"))
    whole = object_store.list_files

    def _cut(store: Any) -> Any:
        files, _done = whole(store)
        return files[:4], False

    monkeypatch.setattr(object_store, "list_files", _cut)
    probe = probe_source(**bucket.where())
    assert probe["schema_map"]["truncated_catalog"] is True
    assert bucket.ask("SELECT COUNT(*) AS n FROM a", "a")["rows"] == [{"n": 1}]
    with pytest.raises(ConnectQueryError) as err:
        bucket.ask("SELECT SUM(amount) AS t FROM sales", "sales")
    assert err.value.code == "listing_cut"


def test_what_is_not_a_table_is_named(bucket: Bucket) -> None:
    bucket.put("sales.csv", _csv([(1,)], "x"))
    bucket.put("both.csv", _csv([(1,)], "x"))
    bucket.put("both.parquet", _parquet(x=[1]))
    bucket.put("notes.docx", b"x")
    probe = probe_source(**bucket.where())
    assert probe["tables"] == ["sales"]
    assert probe["tables_left_out"] == ["both.csv", "both.parquet", "notes.docx"]
    why = probe["schema_map"]["left_out"]
    assert why["both.csv"] == "mixed_kinds_in_one_place"
    assert why["notes.docx"] == "not_csv_or_parquet"


# ---------------------------------------------------------------- folders
@pytest.mark.parametrize("suffix", ["csv", "parquet"])
def test_a_partitioned_folder_is_one_table(bucket: Bucket, suffix: str) -> None:
    want: dict[tuple[int, str], int] = {}
    for year in (2024, 2025):
        for month in ("01", "02", "11"):
            amounts = [year, int(month), 7]
            want[(year, month)] = sum(amounts)
            body = (
                _csv([(i, a) for i, a in enumerate(amounts)], "id", "amount")
                if suffix == "csv"
                else _parquet(id=[0, 1, 2], amount=amounts)
            )
            bucket.put(f"jualan harian/year={year}/month={month}/data 1+a.{suffix}", body)
    bucket.put("jualan harian/_SUCCESS", b"")
    probe = probe_source(**bucket.where())
    assert probe["tables"] == ["jualan_harian"]
    kinds = {c["name"]: c["type"] for c in probe["schema_map"]["objects"][0]["columns"]}
    assert (kinds["year"], kinds["month"]) == ("BIGINT", "VARCHAR")  # 01 is not 1
    got = bucket.ask(
        "SELECT year, month, SUM(amount) AS t FROM jualan_harian GROUP BY year, month",
        "jualan_harian",
    )
    assert {(r["year"], r["month"]): r["t"] for r in got["rows"]} == want


def test_files_of_one_folder_with_other_columns_are_refused(bucket: Bucket) -> None:
    bucket.put("in/a.csv", _csv([(1, 2)], "id", "amount"))
    bucket.put("in/b.csv", _csv([(1, 2)], "id", "qty"))
    with pytest.raises(ConnectQueryError) as err:
        bucket.ask("SELECT SUM(amount) AS t FROM in_x", "in_x")
    assert err.value.code == "table_gone"
    bucket.put("mix/a.csv", _csv([(1, 2)], "id", "amount"))
    bucket.put("mix/b.csv", _csv([(1, 2)], "id", "qty"))
    with pytest.raises(ConnectQueryError) as err:
        bucket.ask("SELECT SUM(amount) AS t FROM mix", "mix")
    assert err.value.code == "files_do_not_match"


# ---------------------------------------------------------------- values
def test_plain_text_keeps_its_codes_and_its_cents(bucket: Bucket) -> None:
    body = (
        'code;"nama, 名称";amount;day;when;note\n'
        '00123;"Kedai; ""Ali""";123456789012345.67;2025-01-31;03/04/2025;\n'
        "00007;永发;0.10;2025-02-28;13/04/2025;x\n"
    ).encode()
    bucket.put("Laporan 2025.csv", body)
    got = bucket.ask("SELECT * FROM laporan_2025 ORDER BY code", "laporan_2025")
    assert [r["code"] for r in got["rows"]] == ["00007", "00123"]
    assert got["rows"][1]["nama, 名称"] == 'Kedai; "Ali"'
    assert got["rows"][1]["when"] == "03/04/2025"  # nobody said which part is the month
    assert got["rows"][1]["day"] == "2025-01-31"
    assert got["rows"][1]["note"] is None
    total = bucket.ask("SELECT SUM(amount) AS t FROM laporan_2025", "laporan_2025")
    assert Decimal(total["rows"][0]["t"]) == Decimal("123456789012345.77")


def test_a_late_odd_value_makes_the_column_text_not_a_gap(bucket: Bucket) -> None:
    rows: list[tuple[Any, ...]] = [(i, i) for i in range(50_000)]
    rows.append((50_000, "N/A"))
    bucket.put("late.csv", _csv(rows, "id", "amount"))
    got = bucket.ask("SELECT COUNT(amount) AS n, MAX(amount) AS m FROM late", "late")
    assert got["rows"] == [{"n": 50_001, "m": "N/A"}]


def test_excel_unicode_is_read_and_a_code_page_is_refused(bucket: Bucket) -> None:
    bucket.put("uni.csv", "nama,qty\n槟城,3\n".encode("utf-16"))
    assert bucket.ask("SELECT nama, qty FROM uni", "uni")["rows"] == [{"nama": "槟城", "qty": 3}]
    bucket.put("gbk.csv", "nama,qty\n槟城,3\n".encode("gbk"))
    with pytest.raises(ConnectQueryError) as err:
        bucket.ask("SELECT nama FROM gbk", "gbk")
    assert err.value.code == "not_utf8"


# ---------------------------------------------------------------- limits
def test_a_table_over_the_limit_is_refused_and_the_limit_can_be_raised(
    bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [(i, "x" * 80) for i in range(30_000)]  # about 2.6 MB: over the old 1 MB cap
    bucket.put("big.csv", _csv(rows, "id", "pad"))
    monkeypatch.setenv(object_store.TABLE_MB_ENV, "2")
    probe = probe_source(**bucket.where())
    assert probe["schema_map"]["objects"][0]["problem"] == "byte_limit"
    assert probe["schema_map"]["table_limit_bytes"] == 2_000_000
    with pytest.raises(ConnectQueryError) as err:
        bucket.ask("SELECT COUNT(*) AS n FROM big", "big")
    assert err.value.code == "byte_limit"
    monkeypatch.setenv(object_store.TABLE_MB_ENV, "3")
    assert bucket.ask("SELECT COUNT(*) AS n FROM big", "big")["rows"] == [{"n": 30_000}]


def test_pages_and_export_give_every_row(bucket: Bucket) -> None:
    n = 12_345
    bucket.put("moves.csv", _csv([(i, i % 7) for i in range(n)], "id", "wh"))
    sql = "SELECT id, wh FROM moves ORDER BY wh"
    seen: list[int] = []
    offset: int | None = 0
    pages = 0
    while offset is not None:
        page = bucket.ask(sql, "moves", offset=offset)
        assert page["truncated"] is (page["next_offset"] is not None)
        seen += [r["id"] for r in page["rows"]]
        offset, pages = page["next_offset"], pages + 1
    assert pages == 3 and sorted(seen) == list(range(n))
    events = list(iter_governed_export(**bucket.where(), sql=sql, grantable={"moves"}))
    assert sum(e["event"] == "row" for e in events) == n
    assert events[-1]["complete"] is True and events[-1]["truncated"] is False


# ---------------------------------------------------------------- the wire
def test_a_second_question_fetches_nothing_and_a_new_file_is_seen(
    bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched: list[int] = []
    real = http_cap.download

    def _count(url: str, headers: Any, path: Path, *, expect: int) -> int:
        fetched.append(expect)
        return real(url, headers, path, expect=expect)

    for module in ("s3", "azure_blob"):
        monkeypatch.setattr(f"dms_executor.drivers.{module}.download", _count)
    bucket.put("t.csv", _csv([(1,), (2,)], "x"))
    for _ in range(3):
        assert bucket.ask("SELECT SUM(x) AS s FROM t", "t")["rows"] == [{"s": 3}]
    assert len(fetched) == 1
    bucket.put("t.csv", _csv([(1,), (5,)], "x"))  # the same size, another version
    assert bucket.ask("SELECT SUM(x) AS s FROM t", "t")["rows"] == [{"s": 6}]
    assert len(fetched) == 2


def test_a_file_replaced_after_it_was_listed_is_not_read(
    bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    bucket.put("t.csv", _csv([(1,)], "x"))
    real = object_store.listing

    def _then_replaced(store: Any, *, prefix: str = "") -> Any:
        found = real(store, prefix=prefix)
        bucket.put("t.csv", _csv([(9,)], "x"))
        return found

    monkeypatch.setattr(object_store, "listing", _then_replaced)
    with pytest.raises(ConnectQueryError) as err:
        bucket.ask("SELECT SUM(x) AS s FROM t", "t")
    assert err.value.code == "changed_while_reading"


def test_a_source_can_be_one_folder_of_a_bucket(bucket: Bucket) -> None:
    bucket.put("finance/2025/invoices.csv", _csv([(5,)], "x"))
    bucket.put("hr/salaries.csv", _csv([(9_999,)], "x"))
    where = bucket.where(database=f"{bucket.name}/finance/2025")
    assert probe_source(**where)["tables"] == ["invoices"]
    got = governed_ask(**where, sql="SELECT x FROM invoices", grantable={"invoices"})
    assert got["rows"] == [{"x": 5}]


def test_an_ungranted_table_and_a_local_file_stay_shut(bucket: Bucket, tmp_path: Path) -> None:
    bucket.put("t.csv", _csv([(1,)], "x"))
    bucket.put("pay.csv", _csv([(1,)], "x"))
    other = tmp_path / "other.csv"
    other.write_text("secret\nx\n")
    for sql in (
        "SELECT * FROM pay",
        "SELECT * FROM t UNION ALL SELECT * FROM pay",
        f"SELECT * FROM read_csv('{other}')",
        "DELETE FROM t",
        "SELECT 1",
    ):
        with pytest.raises(ConnectQueryError):
            bucket.ask(sql, "t")


def test_the_engine_itself_reads_only_the_fetched_files(bucket: Bucket, tmp_path: Path) -> None:
    """Past the guard: DuckDB holds the fetched folder and nothing else."""
    import duckdb

    bucket.put("t.csv", _csv([(1,)], "x"))
    bucket.ask("SELECT x FROM t", "t")
    (folder,) = [p for p in object_store.cache_root().iterdir()]
    other = tmp_path / "other.csv"
    other.write_text("secret\nx\n")
    with object_store.opened([object_store._load(folder)]) as con:
        assert con.execute("SELECT x FROM t").fetchall() == [(1,)]
        for sql in (
            f"SELECT * FROM read_csv('{other}')",
            f"COPY t TO '{tmp_path / 'out.csv'}'",
            "SET enable_external_access=true",
        ):
            with pytest.raises(duckdb.Error):
                con.execute(sql)


def test_a_wrong_key_and_a_wrong_bucket_say_so(bucket: Bucket) -> None:
    with pytest.raises(ConnectProbeError) as err:
        probe_source(**bucket.where(database="nosuchbucket"))
    assert err.value.code == "bucket_not_found"
    if bucket.kind == "azure_blob":  # moto does not check a signature
        with pytest.raises(ConnectProbeError) as err:
            probe_source(**bucket.where(password="d3Jvbmc="))
        # Azure itself answers AuthenticationFailed ("auth"), Azurite AuthorizationFailure.
        assert err.value.code in {"auth", "permission"}


def test_a_line_that_drops_half_way_is_not_a_short_file(tmp_path: Path) -> None:
    """``read(n)`` gives back what arrived, with no error. The bytes are counted."""

    class _Half(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a: Any) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"x" * 400)
            self.connection.close()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Half)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(DriverError) as err:
            http_cap.download(
                f"http://127.0.0.1:{server.server_address[1]}/x", {}, tmp_path / "x", expect=1000
            )
        assert err.value.code == "network"
    finally:
        server.shutdown()


@pytest.mark.parametrize(
    ("key", "query"),
    [
        ("sales.csv", ""),
        ("jualan harian/year=2025/data 1+a%20b.csv", ""),
        ("报表/槟城.csv", ""),
        ("", "list-type=2&max-keys=1000&prefix=a%20b%2F&continuation-token=1%2Bx%2F%3D%3D"),
    ],
)
def test_the_signature_is_the_one_amazon_computes(key: str, query: str) -> None:
    pytest.importorskip("botocore")
    from urllib.parse import quote

    from botocore.auth import S3SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.credentials import Credentials

    now = datetime(2025, 5, 24, 1, 2, 3, tzinfo=UTC)
    host = "s3.ap-southeast-1.amazonaws.com"
    region = s3.region_of(host)
    assert region == "ap-southeast-1"
    path = "/books" + (f"/{quote(key, safe='/')}" if key else "")
    url, mine = signed_url(
        "GET",
        host,
        path,
        query,
        access_key=ACCESS,
        secret_key=SECRET,
        now=now,
        tls=True,
        region=region,
    )
    request = AWSRequest("GET", url, headers={"x-amz-content-sha256": mine["x-amz-content-sha256"]})
    request.context["timestamp"] = mine["x-amz-date"]
    request.headers["X-Amz-Date"] = mine["x-amz-date"]
    signer = S3SigV4Auth(Credentials(ACCESS, SECRET), "s3", region)
    text = signer.string_to_sign(request, signer.canonical_request(request))
    assert mine["Authorization"].endswith("Signature=" + signer.signature(text, request))


def test_text_types_never_guess() -> None:
    assert text_type(["1", "-20", ""]) == "BIGINT"
    assert text_type(["007", "1"]) == "VARCHAR"
    assert text_type(["1.50", "2"]) == "DECIMAL(38,2)"
    assert text_type(["2025-01-02"]) == "DATE"
    assert text_type(["01/02/2025"]) == "VARCHAR"
    assert text_type(["1e5"]) == "VARCHAR"
    assert text_type([]) == "VARCHAR"


def test_names_that_would_collide_are_named_not_merged() -> None:
    found = group_files(
        [StoredFile("a-b.csv", 1), StoredFile("a b.csv", 1), StoredFile("9.csv", 1)]
    )
    assert [t.name for t in found.tables] == ["a_b", "t_9"]
    assert found.left_out == {"a b.csv": "name_taken_by:a-b.csv"}


# ---------------------------------------------------------------- real sizes
@pytest.mark.skipif(os.environ.get("DMS_TEST_OBJECTS_BIG") != "1", reason="DMS_TEST_OBJECTS_BIG")
def test_files_up_to_200_mb(bucket: Bucket, tmp_path: Path) -> None:
    import resource
    import time

    import pyarrow as pa
    import pyarrow.csv as pc
    import pyarrow.parquet as pq

    rng = random.Random(3)
    rows, block = 0, 200_000
    cents = 0
    csv_path, pq_path = tmp_path / "ledger.csv", tmp_path / "stock.parquet"
    pad = [f"{rng.getrandbits(256):064x}" for _ in range(block)]
    csv_out = pq_out = None
    while not csv_path.exists() or csv_path.stat().st_size < 195_000_000:
        amounts = [rng.randrange(1, 10**9) for _ in range(block)]
        cents += sum(amounts)
        table = pa.table(
            {
                "id": list(range(rows, rows + block)),
                "amount": [f"{a // 100}.{a % 100:02d}" for a in amounts],
                "pad": pad,
            }
        )
        csv_out = csv_out or pc.CSVWriter(csv_path, table.schema)
        pq_out = pq_out or pq.ParquetWriter(
            pq_path, table.schema, compression="none", use_dictionary=False
        )
        csv_out.write_table(table)
        pq_out.write_table(table)
        rows += block
    csv_out.close()
    pq_out.close()
    for path in (csv_path, pq_path):
        bucket.put(path.name, path.read_bytes())
        name = path.stem
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        started = time.perf_counter()
        sql = f"SELECT COUNT(*) AS n, SUM(CAST(amount AS DECIMAL(18,2))) AS t FROM {name}"
        got = bucket.ask(sql, name)
        first = time.perf_counter() - started
        started = time.perf_counter()
        assert bucket.ask(sql, name)["rows"] == got["rows"]
        again = time.perf_counter() - started
        assert got["rows"][0]["n"] == rows
        assert Decimal(got["rows"][0]["t"]) == Decimal(cents) / 100
        grown = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) // 1024
        print(
            json.dumps(
                {
                    "kind": bucket.kind,
                    "file": path.name,
                    "mb": path.stat().st_size // 10**6,
                    "rows": rows,
                    "first_s": round(first, 1),
                    "again_s": round(again, 2),
                    "memory_grew_mb": grown,
                }
            )
        )
