"""Amazon S3 (and servers that speak it, such as MinIO), read-only, behind DMS_CONNECT_S3.

CSV and Parquet files, and folders of them, are tables (``object_store``). This
module is the wire: it lists page by page, reads parts of an object, and streams
one to disk.

``user`` is the access key. ``password`` is the secret key. Both come from
the OpenVault JSON the connect book already resolves. They are not stored.
``database`` is ``bucket`` or ``bucket/folder``.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from dms_executor.drivers import DriverError, flag_on, object_store
from dms_executor.drivers.guard import refuse
from dms_executor.drivers.http_cap import download, exchange
from dms_executor.drivers.limits import CONNECT_TIMEOUT_S, STATEMENT_TIMEOUT_S
from dms_executor.drivers.object_store import Session, StoredFile, split_place
from dms_executor.drivers.s3_sign import signed_url
from dms_executor.drivers.schema_map import prompt_lines

KIND = "s3"
DIALECT = "postgres"
DEFAULT_PORT = 443
FLAG = "DMS_CONNECT_S3"
_AUTH_CODES = frozenset({"InvalidAccessKeyId", "SignatureDoesNotMatch", "AccessDenied"})
_REGION_CODES = frozenset(
    {"AuthorizationHeaderMalformed", "PermanentRedirect", "IllegalLocationConstraintException"}
)
_LIST_CAP_BYTES = 4_000_000
_AWS_HOST = re.compile(r"(?:^|\.)s3[.-](?:dualstack\.)?([a-z]{2}(?:-[a-z]+)+-\d)\.amazonaws\.com")


def enabled() -> bool:
    return flag_on(FLAG)


def region_of(host: str) -> str:
    """The region in an AWS address. Another server is signed as us-east-1, its default."""
    found = _AWS_HOST.search(host.lower())
    return found.group(1) if found else "us-east-1"


def open_store(
    *, host: str, port: int, database: str, user: str, password: str, tls: bool, timeout: int
) -> tuple[S3Store, str]:
    bucket, prefix = split_place(database)
    return S3Store(host, int(port), bucket, prefix, user, password, tls, timeout), prefix


def connect_login(
    *,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    timeout: int,
    tls: bool = False,
) -> Session:
    if not enabled():
        raise DriverError("network")
    store, prefix = open_store(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        tls=tls,
        timeout=int(timeout),
    )
    found = object_store.listing(store, prefix=prefix)
    return Session("s3", object_store.schema_of(store, found, dialect=DIALECT))


def inspect(con: Session) -> dict[str, str]:
    return {"version": con.version, "mode": "", "product": "s3", "dialect": DIALECT}


def server_version(con: Session) -> str:
    return con.version


def visible_tables(con: Session, _database: str) -> list[str]:
    return list(con.tables)


def keys_payload(_con: Session) -> dict[str, Any]:
    return {"primary_keys": {}, "foreign_keys": []}


def schema_map(con: Session) -> dict[str, Any]:
    return con.schema


def prompt(tables: list[str], schema: dict[str, Any] | None = None) -> str:
    return prompt_lines(DIALECT, tables, schema)


def governed_ask(
    *,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    sql: str,
    grantable: set[str],
    tls: bool = False,
    offset: int = 0,
    page_size: int = object_store.PAGE_ROWS,
    **_extra: Any,
) -> dict[str, Any]:
    if not enabled():
        raise DriverError("network")
    refuse(KIND, sql, grantable)
    store, prefix = open_store(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        tls=tls,
        timeout=CONNECT_TIMEOUT_S,
    )
    return object_store.ask(
        store,
        prefix,
        sql,
        grantable,
        dialect=DIALECT,
        offset=offset,
        page_size=page_size,
        timeout_s=STATEMENT_TIMEOUT_S,
    )


def governed_export(
    *,
    host: str,
    port: int,
    database: str,
    user: str,
    password: str,
    sql: str,
    grantable: set[str],
    tls: bool = False,
    **_extra: Any,
) -> Iterator[dict[str, Any]]:
    if not enabled():
        raise DriverError("network")
    refuse(KIND, sql, grantable)
    store, prefix = open_store(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        tls=tls,
        timeout=CONNECT_TIMEOUT_S,
    )
    return object_store.export(store, prefix, sql, grantable, dialect=DIALECT)


class S3Store:
    def __init__(
        self,
        host: str,
        port: int,
        bucket: str,
        prefix: str,
        access_key: str,
        secret_key: str,
        tls: bool,
        timeout: int,
    ) -> None:
        self._endpoint = host if port in {80, 443} else f"{host}:{port}"
        self._bucket = bucket
        self._prefix = prefix
        self._access = access_key
        self._secret = secret_key
        self._tls = tls or port == 443
        self._timeout = timeout
        self._region = region_of(host)
        self.label = f"s3://{self._endpoint}/{bucket}/{prefix}"

    def _signed(
        self, key: str, query: str = "", extra: dict[str, str] | None = None
    ) -> tuple[str, dict[str, str]]:
        path = f"/{self._bucket}" + (f"/{quote(key, safe='/')}" if key else "")
        return signed_url(
            "GET",
            self._endpoint,
            path,
            query,
            access_key=self._access,
            secret_key=self._secret,
            extra_headers=extra,
            tls=self._tls,
            region=self._region,
        )

    def page(self, token: str) -> tuple[list[StoredFile], str]:
        fields = {"list-type": "2", "max-keys": "1000"}
        if self._prefix:
            fields["prefix"] = self._prefix
        if token:
            fields["continuation-token"] = token
        url, headers = self._signed("", urlencode(fields, quote_via=quote))
        status, _headers, body = exchange(
            "GET", url, headers, timeout=self._timeout, cap=_LIST_CAP_BYTES, follow_code=True
        )
        _raise_for_status(status, body)
        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            raise DriverError("network") from None
        files: list[StoredFile] = []
        more, following = False, ""
        for node in root:
            tag = node.tag.rsplit("}", 1)[-1]
            if tag == "IsTruncated":
                more = (node.text or "").strip().lower() == "true"
            elif tag == "NextContinuationToken":
                following = (node.text or "").strip()
            elif tag == "Contents":
                got = {c.tag.rsplit("}", 1)[-1]: c.text or "" for c in node}
                if got.get("Key") and got.get("Size", "").isdigit():
                    etag = got.get("ETag", "").strip('"')
                    files.append(StoredFile(got["Key"], int(got["Size"]), etag))
        if more and not following:
            raise DriverError("network")  # more was promised and cannot be asked for
        return files, following if more else ""

    def head(self, key: str, *, first: int = 0, last: int = 0) -> bytes:
        wanted = f"bytes=0-{first - 1}" if first else f"bytes=-{last}"
        url, headers = self._signed(key, extra={"Range": wanted})
        status, _headers, body = exchange(
            "GET", url, headers, timeout=self._timeout, cap=max(first, last)
        )
        _raise_for_status(status, body)
        return body[: first or last]

    def fetch(self, file: StoredFile, path: Path, *, limit: int) -> None:
        extra = {"If-Match": f'"{file.version}"'} if file.version else None
        url, headers = self._signed(file.key, extra=extra)
        status = download(url, headers, path, expect=limit)
        if status in {404, 412}:
            raise DriverError("changed_while_reading")
        if status != 200:
            _raise_for_status(status, b"")


def _raise_for_status(status: int, body: bytes) -> None:
    if status < 300:
        return
    code = _xml_code(body)
    if code in _REGION_CODES or status in {301, 307}:
        raise DriverError("wrong_region")
    if code == "NoSuchBucket":
        raise DriverError("bucket_not_found")
    if status in {401, 403} or code in _AUTH_CODES:
        raise DriverError("permission" if code in {"AccessDenied", ""} else "auth")
    raise DriverError("network")


def _xml_code(body: bytes) -> str:
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return ""
    for node in root.iter():
        if node.tag.endswith("Code") and node.text:
            return node.text.strip()
    return ""
