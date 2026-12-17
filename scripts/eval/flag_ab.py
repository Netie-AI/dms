#!/usr/bin/env python3
"""FLAG-AB-HARNESS: one accuracy flag, off then on, each arm cold.

    python scripts/eval/flag_ab.py --flag DMS_VALUE_LINK --pack bird \
        --bird-dir /path/to/bird --limit 100 --port 18191 --out /tmp/flag_ab

Per arm (``off`` first, then ``on``) the harness:

  1. makes a fresh work dir (warehouse file, people map, stores, logs),
  2. starts its own API (``uvicorn dms_api.app:app`` on loopback) from this
     checkout with a scrubbed environment: every known accuracy flag unset,
     learned memory forced off (``DMS_LEARNED_MEMORY=0``), eval isolation on
     (``DMS_EVAL_MODE=1``), then the one flag under test set to the digit 1
     in the ``on`` arm only,
  3. runs the named pack over HTTP, the way a customer app calls DMS,
  4. stops the API.

It prints correct, wrong, abstain and error per arm, the outcome transitions,
and the per-question diff. Question ids are positional (``bird_007_<db>``).
Question text, gold SQL and rows are never written (CLAUDE.md, Claude Code
sessions rule 3).

Grading (BIRD): an abstained envelope is ``abstain``; a non-200 reply or a
transport failure is ``error``; an envelope that fails
``assert_envelope_valid`` or says ``truncated`` is ``wrong``; otherwise the
envelope rows are compared to the gold SQL result with ``bench.bird.ex``
(set equality, then the normalised cell form). Nothing else is ``correct``.

Packs: ``bird`` runs here. ``straits``, ``pharma`` and ``acme`` run through
the e2e API proof runner (``--e2e-runner PATH``, not part of this checkout);
without it they are reported as not run, with the reason.

The ask path itself is not changed by this file. No model is called from
here: the API under test calls whatever hop its environment names.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
PACKAGE_ROOTS = (
    ROOT / "apps" / "api",
    ROOT / "packages" / "core",
    ROOT / "packages" / "cortex_client",
    ROOT / "packages" / "executor",
    ROOT / "packages" / "ledger",
)
for _entry in (SCRIPTS, *PACKAGE_ROOTS):
    if str(_entry) not in sys.path:
        sys.path.insert(0, str(_entry))

from bench.bird.corpus import asked_text, db_id_of, gold_sql_of, load_questions  # noqa: E402
from bench.bird.ex import calculate_ex, calculate_ex_normalised, result_tuples  # noqa: E402
from bench.bird.gold import execute_readonly, locate_db  # noqa: E402

TICKET = "FLAG-AB-HARNESS"
OUTCOMES = ("correct", "wrong", "abstain", "error")
PACKS = ("bird", "straits", "pharma", "acme")
EXTERNAL_PACKS = ("straits", "pharma", "acme")
# The e2e API proof slice: the first questions of each of four compact BIRD
# databases, in file order, an equal share per database.
BIRD_SAMPLE_DBS = (
    "california_schools",
    "debit_card_specializing",
    "student_club",
    "superhero",
)
ALIASES = {
    "vq-rag": "DMS_VQ_RAG",
    "value-link": "DMS_VALUE_LINK",
    "ai-clarify": "DMS_AI_CLARIFY",
    "voting": "DMS_SELF_CONSISTENCY",
    "self-consistency": "DMS_SELF_CONSISTENCY",
    "explain-repair": "DMS_EXPLAIN_REPAIR_TRACE",
}
# Scrubbed from both arms so an ambient shell cannot turn one on. The flag
# under test is then set in the on arm only.
ACCURACY_FLAGS = (
    "DMS_VQ_RAG",
    "DMS_VALUE_LINK",
    "DMS_AI_CLARIFY",
    "DMS_SELF_CONSISTENCY",
    "DMS_EXPLAIN_REPAIR_TRACE",
    "DMS_GROUND_DEFS",
    "DMS_FEEDBACK_LOOP",
    "DMS_AI_ARBITER",
    "DMS_SHAPE_CHECK",
    "DMS_AI_FIRST",
    "DMS_AI_FLOOR",
    "DMS_SCHEMA_CONTEXT",
    "DMS_QUALIFIER_AI",
    "DMS_PICK_MEMORY",
    "DMS_ASKBACK_CARDS",
    "DMS_ASKBACK_CHOICES",
    "DMS_RECONFIRM_RUN_HELD",
    "DMS_HELDOUT_MEMORY",
)
# Fixed for both arms. Learned memory and eval isolation can never be the
# flag under test or an override: a cold run is the point.
COLD_ENV = {
    "DMS_PLAIN_PATH": "1",
    "DMS_ASK_MODE": "live",
    "DMS_DEMO_FALLBACK": "0",
    "DMS_RULES_LEGACY": "0",
    "DMS_LEARNED_MEMORY": "0",
    "DMS_EVAL_MODE": "1",
}
LOCKED = ("DMS_LEARNED_MEMORY", "DMS_EVAL_MODE", "DMS_HELDOUT_MEMORY")
# The e2e API proof serving settings (scripts/e2e_api_proof.sh on the e2e
# branch). A CLI shim's first reply can take longer than the 3 s plain-path
# default, and a timed-out first hop falls through to the older lanes, so
# both arms wait as long as that runner does. ``--set`` may change them.
SERVING_DEFAULTS = {
    "DMS_PLAIN_FIRST_CALL_S": "115",
    "DMS_SERVING_DEADLINE_S": "120",
    "DMS_DEADLINE_ADAPTIVE": "1",
}
# Provider keys never reach the API child. The shim hop needs none.
SCRUB_SECRETS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY")
_FLAG_NAME = re.compile(r"^DMS_[A-Z0-9_]+$")
_ENV_PAIR = re.compile(r"^(DMS_[A-Z0-9_]+)=(.*)$")


class HarnessConfigError(ValueError):
    """A named refusal before the first ask."""


# --------------------------------------------------------------------- flags
def resolve_flag(name: str) -> str:
    """An env name from a flag name or alias. Refuses learned memory."""
    raw = (name or "").strip()
    flag = ALIASES.get(raw.lower(), raw.upper())
    if not _FLAG_NAME.match(flag):
        raise HarnessConfigError(f"flag_name_invalid: {raw!r}")
    if flag in LOCKED or flag in COLD_ENV:
        raise HarnessConfigError(f"flag_locked: {flag} is fixed for a cold run")
    return flag


def parse_overrides(pairs: Iterable[str]) -> dict[str, str]:
    """``--set DMS_X=V`` pairs for both arms. Locked names refuse."""
    out: dict[str, str] = {}
    for pair in pairs:
        match = _ENV_PAIR.match(pair.strip())
        if not match:
            raise HarnessConfigError(f"override_invalid: {pair!r} (want DMS_NAME=value)")
        name, value = match.group(1), match.group(2)
        if name in LOCKED:
            raise HarnessConfigError(f"override_locked: {name} is fixed for a cold run")
        out[name] = value
    return out


def arm_env(
    base: Mapping[str, str],
    *,
    flag: str,
    on: bool,
    work: Path,
    overrides: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The API child environment for one arm. Only ``flag`` differs by arm."""
    env = {k: v for k, v in base.items() if k not in SCRUB_SECRETS}
    for name in (*ACCURACY_FLAGS, flag):
        env.pop(name, None)
    env.update(SERVING_DEFAULTS)
    env.update(overrides or {})
    env.update(COLD_ENV)
    if on:
        env[flag] = "1"
    else:
        env.pop(flag, None)
    work = Path(work)
    env.update(
        {
            "DMS_WAREHOUSE_DB": str(work / "warehouse.duckdb"),
            "DMS_PEOPLE_MAP_DB": str(work / "people_map.sqlite3"),
            "DMS_SKILLS_DIR": str(work / "skills"),
            "DMS_CREATE_STORE": str(work / "create"),
            "DMS_ML_STUDIO_DIR": str(work / "ml_studio"),
            "DMS_SCORE_DIR": str(work / "scores"),
            "DMS_WAREHOUSE_DIR": str(work / "warehouse"),
            "DMS_LAKE_DIR": str(work / "lake"),
            "DMS_INGEST_DIR": str(work / "ingest"),
            "DMS_EXPORT_DIR": str(work / "export"),
            "TMPDIR": str(work / "tmp"),
            "PYTHONPATH": os.pathsep.join(str(p) for p in PACKAGE_ROOTS),
        }
    )
    return env


def env_fingerprint(env: Mapping[str, str]) -> dict[str, str]:
    """DMS_* flags and numbers of an arm, for the report. Paths and URLs are omitted."""
    return {
        k: v
        for k, v in sorted(env.items())
        if k.startswith("DMS_") and re.fullmatch(r"[0-9.]+|live|demo|test", v or "")
    }


def make_work_dir(root: Path, pack: str, arm: str) -> Path:
    """A fresh dir per arm. An existing one refuses: cold means empty."""
    work = Path(root) / pack / arm
    if work.exists() and any(work.iterdir()):
        raise HarnessConfigError(f"work_dir_not_empty: {work}")
    for sub in ("warehouse", "lake", "ingest", "export", "tmp", "skills", "create"):
        (work / sub).mkdir(parents=True, exist_ok=True)
    return work


# ---------------------------------------------------------------------- HTTP
class Http:
    """Stdlib JSON client against the API under test."""

    def __init__(self, base_url: str, timeout: float = 300.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def request(
        self, method: str, path: str, body: Mapping[str, Any] | None = None
    ) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            self.base_url + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                raw, code = resp.read(), int(resp.status)
        except urllib.error.HTTPError as exc:
            raw, code = exc.read(), int(exc.code)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            return 0, {"error": f"transport:{type(exc).__name__}"}
        if not raw:
            return code, {}
        try:
            return code, json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return code, {"error": "non_json"}


class _Proc:
    """One loopback child process that answers ``GET /health`` when ready."""

    def __init__(
        self, argv: Sequence[str], env: Mapping[str, str], *, port: int, work: Path,
        log_name: str, boot_s: float,
    ) -> None:
        self.argv = list(argv)
        self.env = dict(env)
        self.port = port
        self.work = Path(work)
        self.log_name = log_name
        self.boot_s = boot_s
        self.proc: subprocess.Popen[bytes] | None = None
        self._log: Any = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        probe = Http(self.base_url, timeout=2.0)
        if probe.request("GET", "/health")[0] != 0:
            raise HarnessConfigError(f"port_busy: {self.port} already answers")
        self._log = open(self.work / self.log_name, "wb")  # noqa: SIM115
        self.proc = subprocess.Popen(  # noqa: S603
            self.argv, env=self.env, cwd=str(self.work), stdout=self._log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + self.boot_s
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                code = self.proc.returncode
                self.stop()
                raise RuntimeError(f"exited: code {code}, see {self.work / self.log_name}")
            if probe.request("GET", "/health")[0] == 200:
                return
            time.sleep(1.0)
        self.stop()
        raise RuntimeError(f"boot_timeout: {self.boot_s}s, see {self.work / self.log_name}")

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        if self._log is not None:
            self._log.close()
            self._log = None


class ApiProcess:
    """``uvicorn dms_api.app:app`` from this checkout, one per arm.

    ``cortex_stub``: a loopback Cortex contract stub script (the e2e proof's
    ``local_cortex_stub.py``) started first on ``cortex_port`` with its ledger
    log in the arm dir, and named to the API as ``CORTEX_URL``. Without it the
    API reads ``CORTEX_URL`` from the environment as given.
    """

    def __init__(
        self,
        env: Mapping[str, str],
        *,
        port: int,
        work: Path,
        python: str = sys.executable,
        boot_s: float = 180.0,
        cortex_stub: Path | None = None,
        cortex_port: int | None = None,
    ) -> None:
        self.work = Path(work)
        api_env = dict(env)
        self.stub: _Proc | None = None
        if cortex_stub is not None:
            cport = cortex_port or port + 10000
            self.stub = _Proc(
                [python, str(cortex_stub), "--port", str(cport),
                 "--log", str(self.work / "cortex_ledger.jsonl")],
                env, port=cport, work=self.work, log_name="cortex_stub.log", boot_s=30.0,
            )
            api_env["CORTEX_URL"] = self.stub.base_url
        self.api = _Proc(
            [python, "-m", "uvicorn", "dms_api.app:app", "--host", "127.0.0.1",
             "--port", str(port), "--log-level", "warning"],
            api_env, port=port, work=self.work, log_name="api.log", boot_s=boot_s,
        )

    @property
    def base_url(self) -> str:
        return self.api.base_url

    def __enter__(self) -> ApiProcess:
        if self.stub is not None:
            self.stub.start()
        try:
            self.api.start()
        except BaseException:
            if self.stub is not None:
                self.stub.stop()
            raise
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.api.stop()
        if self.stub is not None:
            self.stub.stop()


# ---------------------------------------------------------------------- BIRD
def bird_sample(
    questions: Sequence[Mapping[str, Any]],
    *,
    limit: int,
    available: Iterable[str] | None = None,
    dbs: Sequence[str] = BIRD_SAMPLE_DBS,
) -> list[Mapping[str, Any]]:
    """The e2e proof slice: ``ceil(limit / len(dbs))`` per database, in order.

    Short databases are topped up from the rest of the file (still in file
    order, only databases present in ``available``).
    """
    have = set(available) if available is not None else None
    use = [db for db in dbs if have is None or db in have]
    if not use:
        raise HarnessConfigError("bird_no_database: none of the sample databases is present")
    per_db = max(1, -(-limit // len(dbs)))
    chosen: list[Mapping[str, Any]] = []
    for db in use:
        chosen.extend([q for q in questions if db_id_of(q) == db][:per_db])
    chosen = chosen[:limit]
    if len(chosen) < limit:
        taken = {id(q) for q in chosen}
        for q in questions:
            if id(q) in taken or (have is not None and db_id_of(q) not in have):
                continue
            chosen.append(q)
            if len(chosen) >= limit:
                break
    return chosen


def available_dbs(db_root: Path) -> set[str]:
    root = Path(db_root)
    if not root.is_dir():
        return set()
    return {p.name for p in root.iterdir() if (p / f"{p.name}.sqlite").is_file()}


def route_of(env: Mapping[str, Any]) -> str:
    """Which door served the envelope, from stamps only."""
    parts = [
        str(env.get(key))
        for key in ("served_route", "provenance", "badge")
        if env.get(key) not in (None, "")
    ]
    if isinstance(env.get("self_consistency"), dict):
        parts.append("vote")
    if isinstance(env.get("clarify"), dict):
        parts.append("clarify")
    return "/".join(parts) or "unstamped"


_CAUSE_TOKEN = re.compile(r"^[A-Za-z0-9_.:-]{1,60}$")


def abstain_cause(env: Mapping[str, Any]) -> str:
    """A short reason token from the envelope stamps. Never answer prose."""
    picks: list[Any] = [env.get("abstain_reason"), env.get("reason_code")]
    assumptions = env.get("assumptions")
    if isinstance(assumptions, list):
        picks += [a for a in reversed(assumptions) if not str(a).startswith("source:")]
    for raw in picks:
        token = str(raw or "").strip().split(" ", 1)[0]
        if token and _CAUSE_TOKEN.match(token):
            return token
    return "abstained"


def grade_bird(
    status: int,
    env: Any,
    gold_rows: Sequence[Sequence[Any]],
    *,
    validate: Callable[[Any], Any] | None = None,
) -> tuple[str, str | None]:
    """``(outcome, cause)``. Rows decide ``correct``; nothing else does."""
    if status != 200 or not isinstance(env, Mapping):
        cause = env.get("error") if isinstance(env, Mapping) else None
        return "error", str(cause or f"http_{status}")
    if env.get("abstained"):
        return "abstain", abstain_cause(env)
    if validate is not None:
        try:
            validate(env)
        except Exception as exc:  # noqa: BLE001 - any envelope failure is wrong
            return "wrong", f"envelope_invalid:{type(exc).__name__}"
    if env.get("truncated"):
        return "wrong", "rows_truncated"
    rows = env.get("rows") if isinstance(env.get("rows"), list) else []
    gold = [tuple(r) for r in gold_rows]
    if calculate_ex(result_tuples(rows), gold) == 1 or calculate_ex_normalised(rows, gold) == 1:
        return "correct", None
    if len(rows) != len(gold):
        return "wrong", "row_count_mismatch"
    return "wrong", "value_mismatch"


def _default_validate() -> Callable[[Any], Any]:
    from dms_executor.envelope import assert_envelope_valid

    return assert_envelope_valid


@dataclass
class BirdItem:
    qid: str
    db_id: str
    asked: str
    gold_rows: list[tuple[Any, ...]] = field(repr=False)


def bird_items(
    questions: Sequence[Mapping[str, Any]], db_root: Path, *, evidence: bool = True
) -> list[BirdItem]:
    """Gold rows come from the gold SQL on the read-only SQLite file."""
    items: list[BirdItem] = []
    for idx, q in enumerate(questions, start=1):
        db = db_id_of(q)
        rows, err = execute_readonly(locate_db(db_root, db), gold_sql_of(q))
        if err or rows is None:
            raise HarnessConfigError(f"bird_gold_failed: item {idx} on {db}: {err}")
        items.append(
            BirdItem(
                qid=f"bird_{idx:03d}_{db}",
                db_id=db,
                asked=asked_text(q, evidence=evidence),
                gold_rows=[tuple(r) for r in rows],
            )
        )
    return items


def run_bird(
    http: Http,
    items: Sequence[BirdItem],
    db_root: Path,
    *,
    concurrency: int = 2,
    validate: Callable[[Any], Any] | None = None,
    progress: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """One Space per database, connected in place; then every ask."""
    run_tag = uuid.uuid4().hex[:8]
    spaces: dict[str, str] = {}
    for db in sorted({it.db_id for it in items}):
        st, body = http.request("POST", "/v1/spaces", {"name": f"flag_ab_{db}_{run_tag}"})
        if st != 201 or not isinstance(body, Mapping):
            raise RuntimeError(f"space_create_failed: {db}: http {st}")
        sid = str(body["space"]["id"])
        st, _body = http.request(
            "POST",
            f"/v1/spaces/{sid}/inplace-sources",
            {
                "source_id": f"src_{db}",
                "alias": db,
                "name": f"BIRD {db}",
                "kind": "sqlite",
                "database": str(locate_db(db_root, db).resolve()),
                "verify_connection": True,
            },
        )
        if st != 201:
            raise RuntimeError(f"inplace_connect_failed: {db}: http {st}")
        spaces[db] = sid

    def one(item: BirdItem) -> dict[str, Any]:
        t0 = time.perf_counter()
        st, env = http.request(
            "POST",
            "/v1/chat/ask",
            {
                "question": item.asked,
                "space_id": spaces[item.db_id],
                "session_id": f"ses_{run_tag}_{item.qid}",
            },
        )
        outcome, cause = grade_bird(st, env, item.gold_rows, validate=validate)
        rec = {
            "qid": item.qid,
            "outcome": outcome,
            "cause": cause,
            "http": st,
            "route": route_of(env) if isinstance(env, Mapping) else "none",
            "served_model": env.get("served_model") if isinstance(env, Mapping) else None,
            "latency_s": round(time.perf_counter() - t0, 1),
        }
        if progress is not None:
            progress(f"{item.qid} {outcome}")
        return rec

    with ThreadPoolExecutor(max_workers=max(1, min(concurrency, 2))) as pool:
        return list(pool.map(one, items))


# ------------------------------------------------------------- e2e packs
def load_e2e_runner(path: Path) -> Any:
    """The e2e API proof runner module (not in this checkout)."""
    path = Path(path)
    if not path.is_file():
        raise HarnessConfigError(f"e2e_runner_missing: {path}")
    spec = importlib.util.spec_from_file_location("flag_ab_e2e_runner", path)
    if spec is None or spec.loader is None:
        raise HarnessConfigError(f"e2e_runner_unloadable: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_E2E_OUTCOME = {"correct": "correct", "wrong": "wrong", "abstained": "abstain"}


def run_e2e_pack(
    runner: Any, pack: str, base_url: str, work: Path, *, concurrency: int = 2
) -> list[dict[str, Any]]:
    """Run a non-BIRD pack with the e2e runner and keep its grading."""
    api = runner.HttpApiClient(base_url, timeout=300.0)
    conc = max(1, min(concurrency, 2))
    if pack == "acme":
        summary = runner.run_acme_dataset(api, concurrency=conc)
    elif pack == "straits":
        summary = runner.run_straits_dataset(api, work, concurrency=conc)
    elif pack == "pharma":
        summary = runner.run_pharma_dataset(api, work, concurrency=conc)
    else:
        raise HarnessConfigError(f"pack_unknown: {pack}")
    out: list[dict[str, Any]] = []
    for rec in summary.get("questions") or []:
        status = int(rec.get("http_status") or 0)
        outcome = _E2E_OUTCOME.get(str(rec.get("outcome")), "error")
        if status != 200:
            outcome = "error"
        out.append(
            {
                "qid": str(rec.get("qid")),
                "outcome": outcome,
                "cause": rec.get("root_cause"),
                "http": status,
                "route": str(rec.get("badge") or "unstamped"),
                "served_model": rec.get("served_model"),
                "latency_s": round(float(rec.get("latency_ms") or 0.0) / 1000.0, 1),
            }
        )
    return out


# ---------------------------------------------------------------- report
def counts(records: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    tally = Counter(str(r.get("outcome")) for r in records)
    out = {k: int(tally.get(k, 0)) for k in OUTCOMES}
    out["total"] = len(records)
    return out


def diff_arms(
    off: Sequence[Mapping[str, Any]], on: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Per-question outcome changes, keyed by qid. A missing qid is ``missing``."""
    off_by = {str(r["qid"]): r for r in off}
    on_by = {str(r["qid"]): r for r in on}
    order = list(off_by) + [q for q in on_by if q not in off_by]
    changed: list[dict[str, Any]] = []
    moves: Counter[str] = Counter()
    for qid in order:
        a = str(off_by.get(qid, {}).get("outcome", "missing"))
        b = str(on_by.get(qid, {}).get("outcome", "missing"))
        if a == b:
            continue
        moves[f"{a}->{b}"] += 1
        changed.append(
            {
                "qid": qid,
                "off": a,
                "on": b,
                "off_cause": off_by.get(qid, {}).get("cause"),
                "on_cause": on_by.get(qid, {}).get("cause"),
            }
        )
    return {"changed": changed, "transitions": dict(sorted(moves.items()))}


def verdict(off: Mapping[str, int], on: Mapping[str, int]) -> str:
    """Keep on only if correct rises and wrong does not rise."""
    if on["correct"] > off["correct"] and on["wrong"] <= off["wrong"]:
        return "keep-on"
    return "keep-off"


def route_mix(records: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    return dict(sorted(Counter(str(r.get("route")) for r in records).items()))


def render_text(report: Mapping[str, Any]) -> str:
    lines = [f"{TICKET} flag={report['flag']} sha={report.get('sha') or 'unknown'}"]
    for pack in report["packs"]:
        name = pack["pack"]
        if pack.get("skipped"):
            lines.append(f"[{name}] not run: {pack['skipped']}")
            continue
        lines.append(f"[{name}] n={pack['off']['total']}")
        for arm in ("off", "on"):
            c = pack[arm]
            lines.append(
                f"  {arm:>3}: correct {c['correct']}/{c['total']}  wrong {c['wrong']}"
                f"  abstain {c['abstain']}  error {c['error']}"
            )
        lines.append(f"  transitions: {json.dumps(pack['diff']['transitions'])}")
        for row in pack["diff"]["changed"]:
            lines.append(
                f"    {row['qid']}: {row['off']} -> {row['on']}"
                f"  ({row.get('off_cause') or '-'} -> {row.get('on_cause') or '-'})"
            )
        lines.append(f"  verdict: {pack['verdict']}")
    return "\n".join(lines)


def render_markdown(report: Mapping[str, Any]) -> str:
    out = [
        f"### {report['flag']}",
        "",
        f"SHA `{report.get('sha') or 'unknown'}`. Started {report.get('started')}. "
        f"Overrides for both arms: `{json.dumps(report.get('overrides') or {})}`. "
        f"Cortex: {report.get('cortex') or 'not recorded'}.",
        "",
        "| Pack | Arm | Correct | Wrong | Abstain | Error | Total |",
        "|------|-----|---------|-------|---------|-------|-------|",
    ]
    for pack in report["packs"]:
        if pack.get("skipped"):
            out.append(f"| {pack['pack']} | not run | | | | | {pack['skipped']} |")
            continue
        for arm in ("off", "on"):
            c = pack[arm]
            out.append(
                f"| {pack['pack']} | {arm} | {c['correct']} | {c['wrong']} | {c['abstain']}"
                f" | {c['error']} | {c['total']} |"
            )
    for pack in report["packs"]:
        if pack.get("skipped"):
            continue
        out += [
            "",
            f"{pack['pack']}: transitions `{json.dumps(pack['diff']['transitions'])}`; "
            f"verdict **{pack['verdict']}**.",
            f"Route mix off `{json.dumps(pack['routes']['off'])}`, "
            f"on `{json.dumps(pack['routes']['on'])}`.",
        ]
        if pack["diff"]["changed"]:
            out.append("")
            out.append("| Question | Off | On |")
            out.append("|----------|-----|----|")
            for row in pack["diff"]["changed"]:
                out.append(f"| {row['qid']} | {row['off']} | {row['on']} |")
    return "\n".join(out) + "\n"


# -------------------------------------------------------------- orchestrate
PackRunner = Callable[[str, Path, str], list[dict[str, Any]]]
ServerFactory = Callable[[dict[str, str], Path], Any]


def run_ab(
    *,
    flag: str,
    packs: Sequence[str],
    out: Path,
    pack_runner: PackRunner,
    server_factory: ServerFactory,
    base_env: Mapping[str, str],
    overrides: Mapping[str, str] | None = None,
    skipped: Mapping[str, str] | None = None,
    sha: str | None = None,
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Off then on per pack, each arm a fresh work dir and a fresh server."""
    report: dict[str, Any] = {
        "ticket": TICKET,
        "flag": flag,
        "sha": sha,
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "overrides": dict(overrides or {}),
        "packs": [],
    }
    for pack in packs:
        if skipped and pack in skipped:
            report["packs"].append({"pack": pack, "skipped": skipped[pack]})
            continue
        arms: dict[str, list[dict[str, Any]]] = {}
        fingerprints: dict[str, dict[str, str]] = {}
        for arm in ("off", "on"):
            work = make_work_dir(out, pack, f"{flag}_{arm}")
            env = arm_env(base_env, flag=flag, on=arm == "on", work=work, overrides=overrides)
            fingerprints[arm] = env_fingerprint(env)
            log(f"[{pack}] {flag} {arm}: start")
            t0 = time.monotonic()
            with server_factory(env, work) as server:
                arms[arm] = pack_runner(pack, work, server.base_url)
            (work / "records.json").write_text(json.dumps(arms[arm], indent=1) + "\n")
            log(f"[{pack}] {flag} {arm}: {counts(arms[arm])} in {round(time.monotonic() - t0)}s")
        off_c, on_c = counts(arms["off"]), counts(arms["on"])
        report["packs"].append(
            {
                "pack": pack,
                "off": off_c,
                "on": on_c,
                "diff": diff_arms(arms["off"], arms["on"]),
                "verdict": verdict(off_c, on_c),
                "routes": {"off": route_mix(arms["off"]), "on": route_mix(arms["on"])},
                "env": fingerprints,
            }
        )
    return report


def _git_sha() -> str | None:
    try:
        got = subprocess.run(  # noqa: S603
            ["git", "-C", str(ROOT), "rev-parse", "--short=8", "HEAD"],  # noqa: S607
            capture_output=True, text=True, check=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return got.stdout.strip() or None


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--flag", required=True, help="DMS_* name or alias: " + ", ".join(ALIASES))
    ap.add_argument("--pack", action="append", choices=PACKS, help="repeatable; default bird")
    ap.add_argument("--bird-dir", type=Path, help="holds mini_dev_sqlite.json and dev_databases/")
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--e2e-runner", type=Path, help="e2e_api_proof.py for straits/pharma/acme")
    ap.add_argument("--port", type=int, default=18191)
    ap.add_argument("--concurrency", type=int, default=2, help="capped at 2")
    ap.add_argument("--set", dest="overrides", action="append", default=[], metavar="DMS_X=V")
    ap.add_argument(
        "--cortex-stub", type=Path,
        help="loopback Cortex contract stub script (e2e proof local_cortex_stub.py), one per arm",
    )
    ap.add_argument("--cortex-port", type=int, help="stub port; default --port + 10000")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.cortex_stub is not None and not args.cortex_stub.is_file():
        print(f"CONFIG: cortex_stub_missing: {args.cortex_stub}", file=sys.stderr)
        return 2

    try:
        flag = resolve_flag(args.flag)
        overrides = parse_overrides(args.overrides)
    except HarnessConfigError as exc:
        print(f"CONFIG: {exc}", file=sys.stderr)
        return 2
    packs = args.pack or ["bird"]
    skipped: dict[str, str] = {}
    items: list[BirdItem] = []
    db_root = Path()
    if "bird" in packs:
        if args.bird_dir is None:
            skipped["bird"] = "no --bird-dir"
        else:
            db_root = args.bird_dir / "dev_databases"
            qs = load_questions(args.bird_dir / "mini_dev_sqlite.json")
            chosen = bird_sample(qs, limit=args.limit, available=available_dbs(db_root))
            items = bird_items(chosen, db_root)
    runner = None
    for pack in EXTERNAL_PACKS:
        if pack not in packs:
            continue
        if args.e2e_runner is None:
            skipped[pack] = "needs --e2e-runner (e2e_api_proof.py is not on this branch)"
            continue
        try:
            runner = runner or load_e2e_runner(args.e2e_runner)
        except Exception as exc:  # noqa: BLE001 - a missing fixture is a named skip
            skipped[pack] = f"e2e runner did not load: {type(exc).__name__}: {exc}"[:200]

    validate = _default_validate()

    def pack_runner(pack: str, work: Path, base_url: str) -> list[dict[str, Any]]:
        if pack == "bird":
            return run_bird(
                Http(base_url), items, db_root, concurrency=args.concurrency,
                validate=validate, progress=lambda m: print("   ", m, flush=True),
            )
        return run_e2e_pack(runner, pack, base_url, work, concurrency=args.concurrency)

    report = run_ab(
        flag=flag,
        packs=packs,
        out=args.out,
        pack_runner=pack_runner,
        server_factory=lambda env, work: ApiProcess(
            env, port=args.port, work=work, cortex_stub=args.cortex_stub,
            cortex_port=args.cortex_port,
        ),
        base_env=os.environ,
        overrides=overrides,
        skipped=skipped,
        sha=_git_sha(),
        log=lambda m: print(m, flush=True),
    )
    report["cortex"] = (
        "loopback contract stub (allow-all gate, jsonl ledger), per arm"
        if args.cortex_stub is not None
        else "CORTEX_URL from the environment"
    )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"report_{flag}.json").write_text(json.dumps(report, indent=1) + "\n")
    (args.out / f"report_{flag}.md").write_text(render_markdown(report))
    print(render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
