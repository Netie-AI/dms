#!/usr/bin/env python3
"""OpenAI-compatible shim CLI adapter for Cloud Agent VMs and headless CI.

Speaks the exact `-p [prompt]` CLI contract expected by `tools/cli_shim/server.py`:
1. Live agent queue mode (`CLI_SHIM_AGENT_QUEUE=/path/to/queue` with `worker.ready`):
   Writes each prompt atomically to `pending/<id>.json` and waits for an isolated
   coding-agent worker to write `done/<id>.json`. Zero API keys, zero Anthropic API.
2. Native CLI passthrough: if `cursor-agent` or `claude` is on PATH (and not pointing
   back to this script), delegates directly to it.
3. Explicit offline test fallback (`CLI_SHIM_DETERMINISTIC=1`): clearly labelled
   non-AI test backend (`served_provider="deterministic-test"`) for environments
   with zero model access so ingest, SQL pushdown, joins, and permissions can still
   be smoke-tested without pretending an AI answered.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

DEFAULT_WAIT_S = 115.0
POLL_INTERVAL_S = 0.05
_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])-?\d+(?:,\d{3})*(?:\.\d+)?(?![A-Za-z0-9_])")


def _read_prompt(argv: list[str]) -> tuple[str, str | None]:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("-p", "--print", dest="prompt", nargs="?", default=None)
    parser.add_argument("--output-format", dest="output_format", default=None)
    parser.add_argument("--resume", dest="resume", default=None)
    known, extra = parser.parse_known_args(argv)
    prompt = known.prompt
    if prompt is None and extra:
        prompt = extra[-1]
    if prompt is None:
        prompt = sys.stdin.read()
    return str(prompt or ""), known.resume


def _queue_turn(queue_dir: Path, prompt: str, timeout_s: float) -> dict[str, Any]:
    pending = queue_dir / "pending"
    done = queue_dir / "done"
    pending.mkdir(parents=True, exist_ok=True)
    done.mkdir(parents=True, exist_ok=True)

    req_id = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:10]}"
    tmp_path = pending / f".{req_id}.tmp"
    req_path = pending / f"{req_id}.json"
    resp_path = done / f"{req_id}.json"

    payload = {
        "id": req_id,
        "created_at": time.time(),
        "prompt": prompt,
    }
    tmp_path.write_text(json.dumps(payload, ensure_ascii=True), encoding="utf-8")
    tmp_path.replace(req_path)

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if resp_path.is_file():
            raw = resp_path.read_text(encoding="utf-8")
            try:
                resp_path.unlink(missing_ok=True)
            except OSError:
                pass
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
            return {"content": str(parsed)}
        time.sleep(POLL_INTERVAL_S)

    try:
        req_path.unlink(missing_ok=True)
    except OSError:
        pass
    raise TimeoutError(f"agent queue timed out after {timeout_s:.1f}s waiting for {req_id}")


def _find_real_cli() -> tuple[str, list[str]] | None:
    self_path = Path(__file__).resolve()
    for name in ("cursor-agent", "claude"):
        found = shutil.which(name)
        if not found:
            continue
        try:
            if Path(found).resolve() == self_path:
                continue
        except OSError:
            continue
        extra = ["--output-format", "json"] if name == "claude" else []
        return found, extra
    return None


def _extract_tag(text: str, tag: str) -> str:
    m = re.search(rf"<{tag}>(.*?)</{tag}>", text, flags=re.DOTALL)
    return m.group(1).strip() if m else ""


def _unescape_xml(text: str) -> str:
    return (
        text.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#x27;", "'")
        .replace("&amp;", "&")
    )


def _deterministic_compose_from_rows(prompt: str) -> dict[str, Any]:
    rows_raw = _unescape_xml(_extract_tag(prompt, "rows"))
    stats_raw = _unescape_xml(_extract_tag(prompt, "summary_stats"))
    try:
        rows = json.loads(rows_raw) if rows_raw else []
    except json.JSONDecodeError:
        rows = []
    try:
        stats = json.loads(stats_raw) if stats_raw else {}
    except json.JSONDecodeError:
        stats = {}

    row_count_s = _extract_tag(prompt, "row_count")
    total_rows = int(row_count_s) if row_count_s.isdigit() else len(rows)

    figures: list[float] = []

    def _cite(val: float) -> str:
        figures.append(float(val))
        return f"{{f{len(figures)}}}"

    if not rows:
        return {
            "tool_calls": [
                {
                    "id": "call_det_ans",
                    "name": "return_answer",
                    "arguments": {
                        "direct_answer": "No matching records were found.",
                        "explanation": "none",
                        "chart_hint": "none",
                        "caveats": "none",
                        "figures": [],
                    },
                }
            ]
        }

    if len(rows) == 1 and isinstance(rows[0], dict):
        parts: list[str] = []
        for k, v in rows[0].items():
            if isinstance(v, bool) or v is None:
                parts.append(f"{k} is {v}")
            elif isinstance(v, (int, float)):
                parts.append(f"{k} is {_cite(float(v))}")
            else:
                try:
                    fv = float(str(v).replace(",", ""))
                    parts.append(f"{k} is {_cite(fv)}")
                except ValueError:
                    parts.append(f"{k} is {v}")
        sentence = "From the executed query, " + ", ".join(parts) + "."
    elif len(rows) <= 5:
        row_bits: list[str] = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            kv: list[str] = []
            for k, v in list(r.items())[:5]:
                if isinstance(v, bool) or v is None:
                    kv.append(f"{k}={v}")
                elif isinstance(v, (int, float)):
                    kv.append(f"{k}={_cite(float(v))}")
                else:
                    kv.append(f"{k}={v}")
            if kv:
                row_bits.append(", ".join(kv))
        cited = _cite(float(total_rows))
        sentence = f"The query returned {cited} rows: " + "; ".join(row_bits) + "."
    else:
        head_bits: list[str] = []
        for r in rows[:3]:
            if not isinstance(r, dict):
                continue
            kv = []
            for k, v in list(r.items())[:3]:
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    kv.append(f"{k}={_cite(float(v))}")
                else:
                    kv.append(f"{k}={v}")
            if kv:
                head_bits.append("(" + ", ".join(kv) + ")")
        stat_bits: list[str] = []
        cols_meta = stats.get("columns") if isinstance(stats, dict) else None
        if isinstance(cols_meta, dict):
            for cname, cmeta in list(cols_meta.items())[:2]:
                if isinstance(cmeta, dict) and isinstance(cmeta.get("sum"), (int, float)):
                    stat_bits.append(f"total {cname} is {_cite(float(cmeta['sum']))}")
        extra = (", with " + " and ".join(stat_bits)) if stat_bits else ""
        sentence = (
            f"The query returned {_cite(float(total_rows))} full rows including "
            + ", ".join(head_bits)
            + extra
            + "."
        )

    return {
        "tool_calls": [
            {
                "id": "call_det_ans",
                "name": "return_answer",
                "arguments": {
                    "direct_answer": sentence,
                    "explanation": "none",
                    "chart_hint": "none",
                    "caveats": "none",
                    "figures": figures,
                },
            }
        ]
    }


def _deterministic_quantities(prompt: str) -> dict[str, Any]:
    ans = _unescape_xml(_extract_tag(prompt, "answer"))
    if not ans and "User:\n" in prompt:
        ans = prompt.rsplit("User:\n", 1)[-1]
    # Remove ISO dates and hyphenated IDs (SKU-101, ORD-1001, 2026-10-05) before scanning numbers
    cleaned = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", ans)
    cleaned = re.sub(r"\b[A-Za-z]+-\d+(?:-\d+)*\b", " ", cleaned)
    cleaned = re.sub(r"#[A-Za-z0-9_-]+", " ", cleaned)
    nums: list[float] = []
    for m in _NUM_RE.finditer(cleaned):
        raw = m.group(0).replace(",", "")
        try:
            val = float(raw)
        except ValueError:
            continue
        if val.is_integer() and 1900 <= int(val) <= 2100:
            continue
        nums.append(val)
    return {
        "tool_calls": [
            {
                "id": "call_det_qty",
                "name": "list_quantities",
                "arguments": {"quantities": nums},
            }
        ]
    }


def _deterministic_turn(prompt: str) -> dict[str, Any]:
    """Clearly labelled non-AI test responder using explicit SQL registry if provided."""
    if '"name": "list_quantities"' in prompt or '"name":"list_quantities"' in prompt:
        return _deterministic_quantities(prompt)
    if (
        ('"name": "return_answer"' in prompt or '"name":"return_answer"' in prompt)
        and '"name": "run_sql"' not in prompt
        and '"name":"run_sql"' not in prompt
    ):
        return _deterministic_compose_from_rows(prompt)

    # Check if restricted source matches question in deterministic test mode
    restricted = _unescape_xml(_extract_tag(prompt, "restricted_sources"))
    q_text = _unescape_xml(_extract_tag(prompt, "question"))
    if not q_text and "User:\n" in prompt:
        q_text = prompt.rsplit("User:\n", 1)[-1]
    q_low = q_text.lower()

    if restricted and restricted != "none":
        for line in restricted.splitlines():
            sid_m = re.search(r"source_id=(\S+)", line)
            name_m = re.search(r"name=(.+?)\s+kind=", line)
            loc_m = re.search(r"location=(\S+)", line)
            if not sid_m:
                continue
            sid = sid_m.group(1)
            sname = (name_m.group(1) if name_m else "").lower()
            sloc = (loc_m.group(1) if loc_m else "").lower()
            if (
                ("finance" in q_low and "finance" in sname)
                or ("rebate" in q_low and "rebate" in sname)
                or (
                    sloc
                    and sloc not in {"space", "malaysia"}
                    and sloc in q_low
                    and "stock" in q_low
                )
            ):
                return {
                    "tool_calls": [
                        {
                            "id": "call_det_den",
                            "name": "report_access_denied",
                            "arguments": {"source_id": sid},
                        }
                    ]
                }

    sql_map_path = os.environ.get("CLI_SHIM_DETERMINISTIC_SQL_MAP", "").strip()
    if sql_map_path and Path(sql_map_path).is_file():
        mapping = json.loads(Path(sql_map_path).read_text(encoding="utf-8"))
        for q_key, sql in mapping.items():
            if q_key.strip().lower() in q_low:
                return {
                    "tool_calls": [
                        {
                            "id": "call_det_sql",
                            "name": "run_sql",
                            "arguments": {"sql": sql},
                        }
                    ]
                }

    # Generic fallback: count rows on first table in <schema>
    schema = _unescape_xml(_extract_tag(prompt, "schema"))
    first_tbl = ""
    for line in schema.splitlines():
        s = line.strip()
        if s and not line.startswith(" ") and not s.startswith("<"):
            first_tbl = s.split()[0]
            break
    if first_tbl:
        return {
            "tool_calls": [
                {
                    "id": "call_det_sql",
                    "name": "run_sql",
                    "arguments": {"sql": f"SELECT COUNT(*) AS row_count FROM {first_tbl}"},
                }
            ]
        }
    return {"content": "Deterministic test backend has no SQL mapping for this question."}


def main() -> int:
    if "ANTHROPIC_API_KEY" in os.environ:
        sys.stderr.write("vm_agent_cli: ANTHROPIC_API_KEY is forbidden.\n")
        return 2

    prompt, _resume = _read_prompt(sys.argv[1:])
    timeout_s = float(os.environ.get("CLI_SHIM_AGENT_TIMEOUT_S", str(DEFAULT_WAIT_S)))

    queue_raw = os.environ.get("CLI_SHIM_AGENT_QUEUE", "").strip()
    if queue_raw:
        qdir = Path(queue_raw)
        if (qdir / "worker.ready").is_file():
            try:
                reply = _queue_turn(qdir, prompt, timeout_s=timeout_s)
                sys.stdout.write(json.dumps(reply, ensure_ascii=True) + "\n")
                sys.stdout.flush()
                return 0
            except Exception as exc:
                sys.stderr.write(f"vm_agent_cli queue error: {exc}\n")
                return 1

    real_cli = _find_real_cli()
    if real_cli is not None and os.environ.get("CLI_SHIM_DETERMINISTIC", "0").strip() != "1":
        binary, extra = real_cli
        env = dict(os.environ)
        env.pop("ANTHROPIC_API_KEY", None)
        env.pop("ANTHROPIC_AUTH_TOKEN", None)
        proc = subprocess.run(
            [binary, "-p", *extra],
            input=prompt,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
            check=False,
        )
        if proc.stdout:
            sys.stdout.write(proc.stdout)
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        return proc.returncode

    if os.environ.get("CLI_SHIM_DETERMINISTIC", "0").strip() == "1":
        reply = _deterministic_turn(prompt)
        sys.stdout.write(json.dumps(reply, ensure_ascii=True) + "\n")
        sys.stdout.flush()
        return 0

    sys.stderr.write(
        "vm_agent_cli: no live model CLI (claude/cursor-agent) "
        "or active CLI_SHIM_AGENT_QUEUE found.\n"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
