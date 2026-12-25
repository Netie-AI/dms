"""Azure Blob and ADLS Gen2 files, read-only, behind DMS_CONNECT_AZURE.

``user`` is the storage account. ``password`` is the account key from
OpenVault. ``database`` is the container (or filesystem), or ``container/folder``.
A host containing ``.dfs.`` uses the Data Lake list API. Anything else, including
Azurite, uses the Blob REST API. What a file or a folder becomes, the limits and
the query are the ones S3 has (``object_store``).
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from dms_executor.drivers import DriverError, flag_on, object_store
from dms_executor.drivers.azure_sign import sign
from dms_executor.drivers.guard import refuse
from dms_executor.drivers.http_cap import download, exchange
from dms_executor.drivers.limits import CONNECT_TIMEOUT_S, STATEMENT_TIMEOUT_S
from dms_executor.drivers.object_store import Session, StoredFile, split_place
from dms_executor.drivers.schema_map import prompt_lines

KIND = "azure_blob"
DIALECT = "postgres"
DEFAULT_PORT = 443
FLAG = "DMS_CONNECT_AZURE"
_LIST_CAP_BYTES = 16_000_000


def enabled() -> bool:
    return flag_on(FLAG)


def open_store(
    *, host: str, port: int, database: str, user: str, password: str, tls: bool, timeout: int
) -> tuple[BlobStore, str]:
    container, prefix = split_place(database)
    return BlobStore(host, int(port), container, prefix, user, password, tls, timeout), prefix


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
    return Session(
        "adls" if store.dfs else "azure-blob", object_store.schema_of(store, found, dialect=DIALECT)
    )


def inspect(con: Session) -> dict[str, str]:
    return {"version": con.version, "mode": "", "product": con.version, "dialect": DIALECT}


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


class BlobStore:
    def __init__(
        self,
        host: str,
        port: int,
        container: str,
        prefix: str,
        account: str,
        key_b64: str,
        tls: bool,
        timeout: int,
    ) -> None:
        self._host = host
        self._port = int(port)
        self._container = container
        self._prefix = prefix
        self._account = account
        self._key = key_b64
        self._tls = tls or int(port) == 443
        self._timeout = timeout
        self.dfs = ".dfs." in host.lower()
        self.label = f"azure://{host}:{port}/{account}/{container}/{prefix}"

    def _root(self) -> str:
        scheme = "https" if self._tls else "http"
        netloc = self._host if self._port in {80, 443} else f"{self._host}:{self._port}"
        if self._path_style():
            return f"{scheme}://{netloc}/{self._account}"
        return f"{scheme}://{netloc}"

    def _path_style(self) -> bool:
        if self._port not in {80, 443}:
            return True
        host = self._host.lower()
        if host in {"localhost", "azurite"}:
            return True
        return host.replace(".", "").isdigit()

    def _signed(
        self, key: str, query: dict[str, str], extra: dict[str, str] | None = None
    ) -> tuple[str, dict[str, str]]:
        path = f"/{self._container}" + (f"/{quote(key, safe='/')}" if key else "")
        url = self._root() + path + (("?" + urlencode(query, quote_via=quote)) if query else "")
        try:
            return sign(
                "GET",
                url,
                account=self._account,
                key_b64=self._key,
                query=query,
                extra_headers=extra,
            )
        except ValueError:
            raise DriverError("auth") from None  # the account key is not base64

    def page(self, token: str) -> tuple[list[StoredFile], str]:
        if self.dfs:
            query = {"resource": "filesystem", "recursive": "true", "maxResults": "5000"}
            if self._prefix:
                query["directory"] = self._prefix.rstrip("/")
            if token:
                query["continuation"] = token
        else:
            query = {"restype": "container", "comp": "list", "maxresults": "5000"}
            if self._prefix:
                query["prefix"] = self._prefix
            if token:
                query["marker"] = token
        url, headers = self._signed("", query)
        status, got, body = exchange(
            "GET", url, headers, timeout=self._timeout, cap=_LIST_CAP_BYTES
        )
        _raise_for_status(status, body)
        if self.dfs:
            return _dfs_files(body), got.get("x-ms-continuation", "").strip()
        return _blob_files(body)

    def head(self, key: str, *, first: int = 0, last: int = 0) -> bytes:
        if last:
            # Azure has no "last n bytes". The size comes with a one-byte read.
            _url_status, headers, _b = self._range(key, "bytes=0-0", 1)
            total = headers.get("content-range", "").rpartition("/")[2]
            if not total.isdigit():
                raise DriverError("network")
            wanted = f"bytes={max(0, int(total) - last)}-{int(total) - 1}"
        else:
            wanted = f"bytes=0-{first - 1}"
        return self._range(key, wanted, first or last)[2]

    def _range(self, key: str, wanted: str, cap: int) -> tuple[int, dict[str, str], bytes]:
        url, headers = self._signed(key, {}, {"Range": wanted})
        status, got, body = exchange("GET", url, headers, timeout=self._timeout, cap=cap)
        _raise_for_status(status, body)
        return status, got, body[:cap]

    def fetch(self, file: StoredFile, path: Path, *, limit: int) -> None:
        extra = {"If-Match": file.version} if file.version else None
        url, headers = self._signed(file.key, {}, extra)
        status = download(url, headers, path, expect=limit)
        if status in {404, 412}:
            raise DriverError("changed_while_reading")
        if status != 200:
            _raise_for_status(status, b"")


def _raise_for_status(status: int, body: bytes) -> None:
    if status < 400:
        return
    code = _xml_code(body)
    if code == "ContainerNotFound":
        raise DriverError("bucket_not_found")
    if status in {401, 403} or code in {"AuthenticationFailed", "AuthorizationFailure"}:
        if code.startswith("Authorization"):
            raise DriverError("permission")
        raise DriverError("auth")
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


def _dfs_files(body: bytes) -> list[StoredFile]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise DriverError("network") from None
    found: list[StoredFile] = []
    for item in payload.get("paths") or []:
        if not isinstance(item, dict) or str(item.get("isDirectory", "")).lower() == "true":
            continue
        name, raw = item.get("name"), str(item.get("contentLength", "0"))
        if isinstance(name, str) and raw.isdigit():
            etag = str(item.get("etag") or "")
            # The Data Lake list gives the ETag bare, and If-Match wants it quoted.
            found.append(StoredFile(name, int(raw), f'"{etag.strip(chr(34))}"' if etag else ""))
    return found


def _blob_files(body: bytes) -> tuple[list[StoredFile], str]:
    try:
        root = ET.fromstring(body.lstrip(b"\xef\xbb\xbf"))
    except ET.ParseError:
        raise DriverError("network") from None
    found: list[StoredFile] = []
    for node in root.iter("Blob"):
        name, size = node.findtext("Name"), node.findtext("Properties/Content-Length", "")
        etag = node.findtext("Properties/Etag", "")
        if name and size.isdigit():
            quoted = f'"{etag.strip(chr(34))}"' if etag else ""
            found.append(StoredFile(name, int(size), quoted))
    return found, (root.findtext("NextMarker") or "").strip()
