"""Pure-AI task and feature framing. The model names the task; this file checks it.

DMS is a governed harness: schema profiles and sufficiency limits live here.
Task type, target, time index, grouping keys, and leakage exclusions come from
the model hop (NAS Claude Code Sonnet shim primary, Claude API then Cursor
shim as fallback). No word, phrase, or regex rule reads the user goal.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from dms_core.ml_insights.flag import is_ml_insights_enabled
from dms_core.ml_insights.models import (
    ColumnKind,
    ColumnProfile,
    FrameResult,
    ProviderProvenance,
    SchemaSummary,
    TaskType,
)

CompleteFn = Callable[[str], str]

TASK_TYPES: frozenset[str] = frozenset(
    {
        "forecast",
        "anomaly",
        "driver_attribution",
        "classification_risk",
        "segmentation",
    }
)
MIN_FORECAST_ROWS = 8
MIN_ANOMALY_ROWS = 8
MIN_DRIVER_GROUPS = 1
MIN_CLASSIFY_ROWS = 20
MIN_SEGMENT_ROWS = 20
_HTTP_TIMEOUT_S = 20.0
_CLI_TIMEOUT_S = 45.0
_PRIMARY_PROVIDERS = frozenset({"claude-code-shim", "claude-cli"})

_FRAME_SYSTEM = (
    "You frame an analytical or ML task from a schema profile. "
    "Use only the columns in <schema>. Name a task_type of forecast, anomaly, "
    "driver_attribution, classification_risk, or segmentation. Name the target "
    "column, an optional time index, an optional frequency (D, W, M, Q, or "
    "irregular), grouping keys, and columns to exclude because they leak the "
    "target (row ids, the target itself copied, future outcomes). "
    "If the profile cannot support the user's goal, set abstain true and say why. "
    "Reply with one JSON object only, no markdown."
)


def profile_table(
    columns: Sequence[str],
    rows: Sequence[Mapping[str, Any]] | Sequence[Sequence[Any]],
    dtypes: Mapping[str, str] | None = None,
) -> SchemaSummary:
    """Structural column profile. Kinds come from values, never from names."""
    names = [str(c) for c in columns]
    records = _as_records(names, rows)
    n = len(records)
    profiles = [_profile_one(name, records, n) for name in names]
    return SchemaSummary(
        columns=names,
        dtypes={k: str(v) for k, v in (dtypes or {}).items()},
        row_count=n,
        profiles=profiles,
    )


def frame_task(
    *,
    goal: str,
    columns: Sequence[str],
    rows: Sequence[Mapping[str, Any]] | Sequence[Sequence[Any]],
    dtypes: Mapping[str, str] | None = None,
    horizon: int = 6,
    complete: CompleteFn | None = None,
) -> FrameResult:
    """Ask the model to frame the task, then enforce data-sufficiency limits."""
    if not is_ml_insights_enabled():
        return FrameResult(abstained=True, reason="flag_off")
    if not columns:
        return FrameResult(abstained=True, reason="no_columns")
    schema = profile_table(columns, rows, dtypes)
    if schema.row_count == 0:
        return FrameResult(abstained=True, reason="no_rows", schema_summary=schema)

    parsed, provider = _ask_model(goal, schema, horizon, complete)
    if parsed is None:
        return FrameResult(
            abstained=True,
            reason="model_unavailable",
            schema_summary=schema,
            provider=provider,
        )
    if bool(parsed.get("abstain")):
        return FrameResult(
            abstained=True,
            reason=str(parsed.get("reason") or "model_abstain")[:400],
            schema_summary=schema,
            provider=provider,
        )

    task = str(parsed.get("task_type") or "").strip()
    if task not in TASK_TYPES:
        return FrameResult(
            abstained=True,
            reason="invalid_task_type",
            schema_summary=schema,
            provider=provider,
        )
    names = set(schema.columns)
    target = _opt_col(parsed.get("target_column"), names)
    time_index = _opt_col(parsed.get("time_index"), names)
    grouping = [c for c in _as_str_list(parsed.get("grouping_keys")) if c in names]
    exclude = [c for c in _as_str_list(parsed.get("exclude_columns")) if c in names]
    exclude = _merge_leakage(exclude, schema, target)
    raw_freq = str(parsed.get("frequency") or "").strip()
    freq: str | None = raw_freq or _infer_frequency(schema, time_index) or None

    framed = FrameResult(
        task_type=task,  # type: ignore[arg-type]
        target_column=target,
        time_index=time_index,
        frequency=freq,
        grouping_keys=grouping,
        exclude_columns=exclude,
        horizon=max(1, int(horizon)),
        schema_summary=schema,
        provider=provider,
    )
    reason = _sufficiency_reason(framed, schema)
    if reason:
        framed.abstained = True
        framed.reason = reason
    return framed


def _ask_model(
    goal: str,
    schema: SchemaSummary,
    horizon: int,
    complete: CompleteFn | None,
) -> tuple[dict[str, Any] | None, ProviderProvenance]:
    prompt = _build_prompt(goal, schema, horizon)
    if complete is not None:
        injected = complete(prompt)
        provider = ProviderProvenance(
            provider="injected", route="callable", primary=True, attempted=["injected"]
        )
        return _parse_json_object(injected), provider
    hop_text, provider = complete_via_hops(prompt)
    if hop_text is None:
        return None, provider
    return _parse_json_object(hop_text), provider


def complete_via_hops(prompt: str) -> tuple[str | None, ProviderProvenance]:
    """Primary: Claude Code shim / CLI. Fallback: Anthropic API, then Cursor shim.

    Direct/shim hops do not use the vault URL. Each hop is recorded. The hop
    that answered is the provenance provider; ``primary`` is true only for the
    Claude Code family.
    """
    attempted: list[str] = []
    for provider, route, fn in _hop_plan():
        attempted.append(f"{provider}:{route}")
        try:
            text = fn(prompt)
        except Exception:  # noqa: BLE001
            continue
        if text and str(text).strip():
            return str(text), ProviderProvenance(
                provider=provider,
                route=route,
                primary=provider in _PRIMARY_PROVIDERS,
                attempted=attempted,
            )
    return None, ProviderProvenance(
        provider="none",
        route="",
        primary=False,
        attempted=attempted,
    )


def _bind_openai(url: str, model: str) -> CompleteFn:
    def inner(prompt: str) -> str:
        return _openai_chat(url, model, prompt)

    return inner


def _bind_anthropic(key: str) -> CompleteFn:
    def inner(prompt: str) -> str:
        return _anthropic_chat(prompt, key)

    return inner


def _bind_cli(argv: list[str]) -> CompleteFn:
    def inner(prompt: str) -> str:
        return _cli([*argv, prompt])

    return inner


def _hop_plan() -> list[tuple[str, str, CompleteFn]]:
    hops: list[tuple[str, str, CompleteFn]] = []
    shim_url = os.environ.get("CLAUDE_SHIM_URL", "").strip()
    shim_model = os.environ.get("CLAUDE_SHIM_MODEL", "claude").strip() or "claude"
    if shim_url:
        hops.append(("claude-code-shim", shim_url, _bind_openai(shim_url, shim_model)))
    if os.environ.get("DMS_LLM_DIRECT", "").strip() == "1" and not shim_url:
        hops.append(
            (
                "claude-code-shim",
                "http://127.0.0.1:8091/v1",
                _bind_openai("http://127.0.0.1:8091/v1", "claude"),
            )
        )
    if shutil.which("claude"):
        hops.append(("claude-cli", "cli:claude", _bind_cli(["claude", "-p"])))
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key:
        hops.append(
            (
                "anthropic-api",
                "https://api.anthropic.com/v1/messages",
                _bind_anthropic(key),
            )
        )
    cursor_url = os.environ.get("CURSOR_SHIM_URL", "").strip()
    if cursor_url:
        hops.append(("cursor-shim", cursor_url, _bind_openai(cursor_url, "cursor-agent")))
    if shutil.which("cursor-agent"):
        hops.append(("cursor-shim", "cli:cursor-agent", _bind_cli(["cursor-agent", "-p"])))
    return hops


def _build_prompt(goal: str, schema: SchemaSummary, horizon: int) -> str:
    payload = {
        "row_count": schema.row_count,
        "columns": [
            {
                "name": p.name,
                "kind": p.inferred_kind,
                "n_unique": p.n_unique,
                "n_missing": p.n_missing,
                "variance": p.variance,
                "min": p.min_value,
                "max": p.max_value,
            }
            for p in schema.profiles
        ],
    }
    return (
        f"{_FRAME_SYSTEM}\n"
        f"<schema>{json.dumps(payload, sort_keys=True)}</schema>\n"
        f"<horizon>{horizon}</horizon>\n"
        f"<question>{goal}</question>\n"
        '{"task_type":"","target_column":"","time_index":null,'
        '"frequency":null,"grouping_keys":[],"exclude_columns":[],'
        '"abstain":false,"reason":null}'
    )


def _sufficiency_reason(framed: FrameResult, schema: SchemaSummary) -> str | None:
    by_name = {p.name: p for p in schema.profiles}
    task: TaskType | None = framed.task_type
    n = schema.row_count
    target = framed.target_column
    if task in {"forecast", "anomaly", "driver_attribution"} and not target:
        return "no_target_column"
    if target and target not in by_name:
        return "target_not_in_schema"
    tgt = by_name.get(target or "")
    if task == "forecast":
        if n < MIN_FORECAST_ROWS:
            return "too_few_rows"
        if not framed.time_index:
            return "no_time_index"
        if tgt is None or tgt.inferred_kind != "numeric":
            return "target_not_numeric"
        if tgt.variance is None or tgt.variance <= 0:
            return "no_variance"
        if n < MIN_FORECAST_ROWS + max(1, framed.horizon or 1):
            return "too_few_rows"
    elif task == "anomaly":
        if n < MIN_ANOMALY_ROWS:
            return "too_few_rows"
        if tgt is None or tgt.inferred_kind != "numeric":
            return "target_not_numeric"
        if tgt.variance is None or tgt.variance <= 0:
            return "no_variance"
    elif task == "driver_attribution":
        if not framed.grouping_keys:
            return "no_grouping_keys"
        if len(framed.grouping_keys) < MIN_DRIVER_GROUPS:
            return "no_grouping_keys"
        if tgt is None or tgt.inferred_kind != "numeric":
            return "target_not_numeric"
        if n < 2:
            return "too_few_rows"
    elif task == "classification_risk":
        if n < MIN_CLASSIFY_ROWS:
            return "too_few_rows"
        if tgt is None:
            return "no_target_column"
        if tgt.n_unique < 2 or tgt.n_unique > max(20, n // 2):
            return "target_not_class"
    elif task == "segmentation":
        if n < MIN_SEGMENT_ROWS:
            return "too_few_rows"
        numeric = [p for p in schema.profiles if p.inferred_kind == "numeric"]
        if len(numeric) < 1:
            return "no_numeric_columns"
    return None


def _merge_leakage(exclude: list[str], schema: SchemaSummary, target: str | None) -> list[str]:
    extra = list(exclude)
    n = schema.row_count
    for profile in schema.profiles:
        if profile.name == target:
            continue
        if n >= 8 and profile.n_unique == n and profile.n_missing == 0:
            extra.append(profile.name)
    out: list[str] = []
    seen: set[str] = set()
    for name in extra:
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


def _infer_frequency(schema: SchemaSummary, time_index: str | None) -> str | None:
    if not time_index:
        return None
    profile = next((p for p in schema.profiles if p.name == time_index), None)
    if profile is None or profile.inferred_kind != "temporal":
        return None
    return None


def _profile_one(name: str, records: list[dict[str, Any]], n: int) -> ColumnProfile:
    values = [row.get(name) for row in records]
    missing = sum(1 for v in values if v is None or v == "")
    present = [v for v in values if v is not None and v != ""]
    unique = len({_norm_key(v) for v in present})
    kind, nums, _times = _infer_kind(present)
    variance = None
    min_v = max_v = None
    if nums:
        mean = sum(nums) / len(nums)
        variance = sum((x - mean) ** 2 for x in nums) / len(nums)
        min_v = min(nums)
        max_v = max(nums)
    samples = [_norm_key(v) for v in present[:5]]
    return ColumnProfile(
        name=name,
        inferred_kind=kind,
        n=n,
        n_missing=missing,
        n_unique=unique,
        variance=variance,
        min_value=min_v,
        max_value=max_v,
        sample_values=samples,
    )


def _infer_kind(present: list[Any]) -> tuple[ColumnKind, list[float], list[datetime]]:
    if not present:
        return "unknown", [], []
    tokens = {str(v).strip().lower() for v in present}
    if all(isinstance(v, bool) or str(v).strip().lower() in {"true", "false"} for v in present):
        if tokens <= {"true", "false"} or all(isinstance(v, bool) for v in present):
            return "boolean", [], []
    nums: list[float] = []
    for v in present:
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            nums.append(float(v))
            continue
        try:
            nums.append(float(str(v).replace(",", "")))
        except (TypeError, ValueError):
            pass
    times: list[datetime] = []
    for v in present:
        parsed = _try_datetime(v)
        if parsed is not None:
            times.append(parsed)
    n = len(present)
    if len(times) >= max(1, int(0.8 * n)):
        return "temporal", nums, times
    if len(nums) >= max(1, int(0.8 * n)):
        return "numeric", nums, times
    unique = len({_norm_key(v) for v in present})
    if unique <= max(20, int(0.05 * n)):
        return "categorical", nums, times
    return "text", nums, times


def _try_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10], fmt)
        except ValueError:
            continue
    return None


def _as_records(
    columns: Sequence[str],
    rows: Sequence[Mapping[str, Any]] | Sequence[Sequence[Any]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        if isinstance(row, Mapping):
            out.append({str(c): row.get(c) for c in columns})
            continue
        seq = list(row)
        out.append({columns[i]: seq[i] if i < len(seq) else None for i in range(len(columns))})
    return out


def _opt_col(value: Any, names: set[str]) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"null", "none"}:
        return None
    return text if text in names else None


def _as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, Sequence):
        return [str(v) for v in value if str(v).strip()]
    return []


def _norm_key(value: Any) -> str:
    return str(value)


def _parse_json_object(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        inner = [ln for ln in lines[1:] if not ln.strip().startswith("```")]
        text = "\n".join(inner).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _openai_chat(base: str, model: str, prompt: str) -> str:
    url = _chat_url(base)
    body = json.dumps(
        {"model": model, "messages": [{"role": "user", "content": prompt}]}
    ).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST", headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_S) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    choices = payload.get("choices") or []
    if not choices:
        return ""
    message = choices[0].get("message") or {}
    return str(message.get("content") or "")


def _anthropic_chat(prompt: str, key: str) -> str:
    body = json.dumps(
        {
            "model": os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5").strip()
            or "claude-sonnet-4-5",
            "max_tokens": 1024,
            "messages": [{"role": "user", "content": prompt}],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
        },
    )
    with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_S) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    blocks = payload.get("content") or []
    parts = [str(b.get("text") or "") for b in blocks if isinstance(b, dict)]
    return "".join(parts)


def _cli(argv: list[str]) -> str:
    # Prompt is stdin-equivalent via -p. Keys never appear on argv.
    proc = subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        timeout=_CLI_TIMEOUT_S,
    )
    if proc.returncode != 0:
        raise RuntimeError("cli_nonzero")
    return proc.stdout or ""


def _chat_url(base: str) -> str:
    url = base.strip().rstrip("/")
    path = urlsplit(url).path
    if path.endswith("/chat/completions"):
        return url
    if path.endswith("/v1") or path.endswith("/openai"):
        return url + "/chat/completions"
    return url + "/v1/chat/completions"
