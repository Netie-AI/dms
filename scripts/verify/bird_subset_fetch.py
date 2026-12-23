#!/usr/bin/env python3
"""Fetch a 20-question slice of public BIRD Mini-Dev via HTTP Range ZIP reads.

Downloads only the ZIP central directory, `mini_dev_sqlite.json`, and the specific
`.sqlite` database files needed by the selected slice into an external scratch
directory (`/tmp/dms-bird-minidev` by default). Never vendors or commits BIRD bytes
or prints question/SQL content (CLAUDE.md rule 3).
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
import urllib.request
import zlib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from bench.bird.corpus import ZIP_URL, db_id_of, fetch_release, load_questions  # noqa: E402

_EOCD_SIG = b"PK\x05\x06"
_CDFH_SIG = b"PK\x01\x02"
_LFH_SIG = b"PK\x03\x04"


def _range_get(url: str, start: int, end_inclusive: int, timeout: float = 60.0) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"Range": f"bytes={start}-{end_inclusive}"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return resp.read()


def _head_size(url: str, timeout: float = 20.0) -> tuple[int, bool]:
    req = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        size = int(resp.headers.get("Content-Length") or 0)
        ranges = "bytes" in str(resp.headers.get("Accept-Ranges") or "").lower()
        return size, ranges


def _parse_central_directory(url: str, file_size: int) -> dict[str, tuple[int, int, int, int]]:
    """Return `{filename: (compress_method, comp_size, uncomp_size, local_header_offset)}`."""
    tail_len = min(file_size, 131072)
    tail = _range_get(url, file_size - tail_len, file_size - 1)
    pos = tail.rfind(_EOCD_SIG)
    if pos < 0:
        raise RuntimeError("ZIP EOCD not found in tail")
    cd_size, cd_offset = struct.unpack_from("<II", tail, pos + 12)
    cd_bytes = _range_get(url, cd_offset, cd_offset + cd_size - 1)

    entries: dict[str, tuple[int, int, int, int]] = {}
    idx = 0
    while idx + 46 <= len(cd_bytes):
        if cd_bytes[idx : idx + 4] != _CDFH_SIG:
            break
        method = struct.unpack_from("<H", cd_bytes, idx + 10)[0]
        comp_size, uncomp_size = struct.unpack_from("<II", cd_bytes, idx + 20)
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", cd_bytes, idx + 28)
        lh_offset = struct.unpack_from("<I", cd_bytes, idx + 42)[0]
        name = cd_bytes[idx + 46 : idx + 46 + name_len].decode("utf-8", errors="replace")
        entries[name] = (method, comp_size, uncomp_size, lh_offset)
        idx += 46 + name_len + extra_len + comment_len
    return entries


def _extract_member(
    url: str,
    entry: tuple[int, int, int, int],
    dest: Path,
) -> None:
    method, comp_size, _uncomp_size, lh_offset = entry
    # Read 30-byte local file header + up to 512 bytes for filename/extra lengths
    head = _range_get(url, lh_offset, lh_offset + 542)
    if head[:4] != _LFH_SIG:
        raise RuntimeError("ZIP local file header mismatch")
    name_len, extra_len = struct.unpack_from("<HH", head, 26)
    data_start = lh_offset + 30 + name_len + extra_len
    comp_bytes = _range_get(url, data_start, data_start + comp_size - 1, timeout=180.0)
    if method == 0:
        raw = comp_bytes
    elif method == 8:
        raw = zlib.decompress(comp_bytes, -zlib.MAX_WBITS)
    else:
        raise RuntimeError(f"Unsupported ZIP compression method: {method}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)


def prepare_bird_subset(
    dest_dir: Path,
    *,
    limit: int = 20,
    url: str = ZIP_URL,
) -> tuple[Path, Path, list[dict[str, Any]]]:
    """Ensure `mini_dev_sqlite.json` and the SQLite DBs for a deterministic `limit` slice exist.

    Selects deterministic questions spread across compact databases when fetching via
    HTTP Range so runtime stays fast on cold VMs without altering question order inside
    each database.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    q_dest = dest_dir / "mini_dev_sqlite.json"
    db_root = dest_dir / "dev_databases"
    db_root.mkdir(parents=True, exist_ok=True)

    size, supports_range = _head_size(url)
    if not (size > 0 and supports_range):
        q_full, d_full = fetch_release(dest_dir, url=url)
        all_q = load_questions(q_full)
        return q_full, d_full, all_q[:limit]

    entries = _parse_central_directory(url, size)
    if not q_dest.is_file():
        q_member = next(
            (name for name in entries if name.endswith("mini_dev_sqlite.json")),
            None,
        )
        if q_member is None:
            raise FileNotFoundError("mini_dev_sqlite.json not in ZIP")
        _extract_member(url, entries[q_member], q_dest)

    all_questions = load_questions(q_dest)

    # Map db_id -> (zip_member_name, entry_tuple) sorted by compressed size ascending
    # so cold VM downloads stay small while still covering real multi-table BIRD DBs.
    db_members: dict[str, tuple[str, tuple[int, int, int, int]]] = {}
    for name, entry in entries.items():
        if name.endswith(".sqlite") and "/dev_databases/" in name and "/__MACOSX/" not in name:
            db_id = Path(name).stem
            db_members[db_id] = (name, entry)

    # Pick deterministic stratified slice across 4 compact multi-table BIRD databases
    # (5 questions per database for limit=20) so cold accuracy spans multiple schemas.
    preferred_dbs = (
        "california_schools",
        "debit_card_specializing",
        "student_club",
        "superhero",
    )
    per_db = max(1, (limit + len(preferred_dbs) - 1) // len(preferred_dbs))
    chosen: list[dict[str, Any]] = []
    for target_db in preferred_dbs:
        if target_db not in db_members:
            continue
        db_qs = [q for q in all_questions if db_id_of(q) == target_db][:per_db]
        chosen.extend(db_qs)
    chosen = chosen[:limit]
    if len(chosen) < limit:
        seen_ids = {id(q) for q in chosen}
        for q in all_questions:
            if id(q) not in seen_ids and db_id_of(q) in db_members:
                chosen.append(q)
                if len(chosen) >= limit:
                    break

    needed_dbs = sorted({db_id_of(q) for q in chosen if db_id_of(q)})
    for db_id in needed_dbs:
        target_sqlite = db_root / db_id / f"{db_id}.sqlite"
        if target_sqlite.is_file() and target_sqlite.stat().st_size > 0:
            continue
        if db_id not in db_members:
            raise FileNotFoundError(f"Missing sqlite member for {db_id}")
        member_name, entry = db_members[db_id]
        _ = member_name
        _extract_member(url, entry, target_sqlite)

    return q_dest, db_root, chosen


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, default=Path("/tmp/dms-bird-minidev"))
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)
    _q_path, db_root, chosen = prepare_bird_subset(args.dest, limit=args.limit)
    dbs = sorted({db_id_of(q) for q in chosen})
    # Print counts only, never pack questions/ids/SQL (CLAUDE.md rule 3).
    print(
        json.dumps(
            {
                "selected_questions": len(chosen),
                "databases_downloaded": len(dbs),
                "db_root": str(db_root),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
