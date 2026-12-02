"""Download an official held-out file and keep it only when the sha256 matches."""

from __future__ import annotations

import hashlib
import json
import tarfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from evals.heldout.guard import refuse_runtime_import

refuse_runtime_import()

ROOT = Path(__file__).resolve().parents[2]
PINS = Path(__file__).with_name("pins.json")


class FetchError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def pins() -> dict[str, Any]:
    return json.loads(PINS.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def seal(path: Path, expected: str) -> None:
    """Delete ``path`` unless its sha256 is the pinned hex. Empty pin refuses first."""
    if len(expected) != 64 or any(ch not in "0123456789abcdef" for ch in expected):
        path.unlink(missing_ok=True)
        raise FetchError("hash_unpinned")
    actual = sha256_file(path)
    if actual != expected:
        path.unlink(missing_ok=True)
        raise FetchError("hash_mismatch")


def download(url: str, dest: Path, expected: str) -> Path:
    """Stream ``url`` to ``dest``. A mismatch leaves nothing on disk."""
    if len(expected) != 64:
        raise FetchError("hash_unpinned")
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(dest.suffix + ".partial")
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=None) as response, partial.open("wb") as out:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    try:
        seal(partial, expected)
    except FetchError:
        raise
    partial.replace(dest)
    return dest


def safe_zip(zip_path: Path, dest: Path) -> None:
    root = dest.resolve()
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            target = (dest / info.filename).resolve()
            if target != root and root not in target.parents:
                raise FetchError("zip_path")
        archive.extractall(dest)


def safe_tar(tar_path: Path, dest: Path) -> None:
    root = dest.resolve()
    with tarfile.open(tar_path) as archive:
        for member in archive.getmembers():
            target = (dest / member.name).resolve()
            if target != root and root not in target.parents:
                raise FetchError("tar_path")
        archive.extractall(dest)


def fetch_pinned(name: str, dest: Path) -> Path:
    """Download one named pin. ``spider2_sqlite`` is refused until its hash is set."""
    spec = pins()[name]
    expected = str(spec.get("sha256") or "")
    url = str(spec["url"])
    filename = "minidev.zip" if name == "bird_minidev" else dest.name
    target = dest if dest.suffix else dest / filename
    return download(url, target, expected)
