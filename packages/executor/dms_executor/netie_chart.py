"""VIZ-01. Default off.

A Netie chart spec is JSON the model emits after an answer: type, x, y,
series, aggregations, sort, labels, a title that states the finding, and
result_id. DMS checks that every named column exists on the stored result
and that the types can be drawn. A miss is refused with a sentence, not
drawn. The UI renders from the full stored rows; it may downsample only
for drawing and still shows the exact totals.

Off, ``attach_netie_chart`` returns the same envelope. No prompt is built.
The call does not name a model. OpenVault routes ``summarize``.

Swap: the spec is the stable interface. ECharts is one renderer in Studio.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from typing import Any

from dms_executor.chart_spec import (
    ROLE_ALIAS,
    ChartSpecError,
    _reject_model_keys,
    _unwrap,
    column_profile,
    default_transport,
)

NETIE_CHART_ENV = "DMS_NETIE_CHART"
SCHEMA_NAME = "NetieChartSpec"
TYPES = (
    "bar",
    "line",
    "area",
    "stacked",
    "scatter",
    "heatmap",
    "waterfall",
    "funnel",
    "kpi",
    "table_sparkline",
)
AGG_FNS = ("sum", "avg", "count", "min", "max")
SORT_DIRS = ("asc", "desc")
_CAT = frozenset({"text", "date"})
_SYSTEM = (
    "Choose one chart for this result. "
    "You receive column names, types, and row_count. "
    "You do not receive cell values. "
    "Reply with a JSON object and nothing else. "
    "Keys are type, x, y, series, aggregations, sort, labels, title, result_id. "
    "type is one of bar, line, area, stacked, scatter, heatmap, waterfall, "
    "funnel, kpi, table_sparkline. "
    "x is one column name from the list, or omit it for kpi. "
    "y is an array of column names whose type is number. "
    "series is one column name or null. "
    "aggregations is an object of column name to sum, avg, count, min, or max, or {}. "
    "sort is {column, dir} with dir asc or desc, or null. "
    "labels is {x, y} strings, or {}. "
    "title is one sentence stating the finding from these columns. "
    "result_id is the id you were given, copied exactly. "
    "Use only names from the list. "
    "Do not invent a column. "
    "Do not include a number that is not a column name."
)


def netie_chart_enabled() -> bool:
    """True only when ``DMS_NETIE_CHART`` is the digit 1. Unset is off."""
    return os.environ.get(NETIE_CHART_ENV, "0").strip() == "1"


def result_id_of(env: Mapping[str, Any]) -> str:
    """The stored result's id. Prefer an existing result_id, then audit_id."""
    for key in ("result_id", "audit_id", "answer_id"):
        value = env.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "res_unknown"


def validate_netie_spec(
    spec: Any,
    profile: Mapping[str, Any],
    result_id: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """A drawable spec, or a refusal sentence.

    Extra keys are dropped. A missing column is named in the sentence.
    """
    try:
        payload = _unwrap(spec)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None, "chart spec is not JSON"
    if not isinstance(payload, dict):
        return None, "chart spec must be an object"
    parsed, err = _parse(payload)
    if parsed is None:
        return None, err or "chart spec is invalid"
    types = _types(profile)
    names = list(types)
    have = ", ".join(names) if names else "(none)"
    kind = parsed["type"]
    x = parsed["x"]
    y: list[str] = parsed["y"]
    series = parsed["series"]
    if x is not None and x not in types:
        return None, f"column '{x}' is not in the result (have: {have})"
    for name in y:
        if name not in types:
            return None, f"column '{name}' is not in the result (have: {have})"
    if series is not None and series not in types:
        return None, f"column '{series}' is not in the result (have: {have})"
    given_id = parsed.get("given_result_id")
    if isinstance(given_id, str) and given_id and given_id != result_id:
        return None, "result_id does not match the stored result"
    shape_err = _shape_err(kind, x, y, series, types)
    if shape_err:
        return None, shape_err
    agg_err = _aggregations_err(parsed["aggregations"], types)
    if agg_err:
        return None, agg_err
    sort_err = _sort_err(parsed["sort"], types, x, y, series)
    if sort_err:
        return None, sort_err
    kpis_err = _kpis_err(parsed["kpis"], types)
    if kpis_err:
        return None, kpis_err
    out = {
        "type": kind,
        "x": x,
        "y": list(y),
        "series": series,
        "aggregations": parsed["aggregations"],
        "sort": parsed["sort"],
        "labels": parsed["labels"],
        "title": parsed["title"],
        "result_id": result_id,
        "kpis": parsed["kpis"],
        "insights": parsed["insights"],
    }
    return out, None


def request_body(profile: Mapping[str, Any], result_id: str) -> dict[str, Any]:
    """OpenVault body. Role ``summarize``. No model id and no cell values."""
    safe_columns: list[dict[str, str]] = []
    raw_columns = profile.get("columns")
    if isinstance(raw_columns, list):
        for col in raw_columns:
            if not isinstance(col, Mapping):
                continue
            name = col.get("name")
            typ = col.get("type")
            if isinstance(name, str) and name and isinstance(typ, str):
                safe_columns.append({"name": name, "type": typ})
    count = profile.get("row_count")
    row_count = count if isinstance(count, int) and not isinstance(count, bool) else 0
    user = json.dumps(
        {
            "columns": safe_columns,
            "row_count": row_count,
            "result_id": result_id,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    body: dict[str, Any] = {
        "role": ROLE_ALIAS,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": user},
        ],
        "schema": SCHEMA_NAME,
    }
    _reject_model_keys(body)
    return body


def attach_netie_chart(env: dict[str, Any]) -> dict[str, Any]:
    """Flag off: the same object. Flag on: ``chart_spec`` or ``chart_error``.

    ``chart`` and ``route`` are not rewritten. An invalid spec is refused
    with ``chart_error`` and is not kept.
    """
    if not netie_chart_enabled():
        return env
    if env.get("abstained") is True:
        return env
    rows = env.get("rows")
    if not isinstance(rows, list) or not rows:
        return env
    result_id = result_id_of(env)
    profile = column_profile(rows)
    proposal = _propose(profile, result_id)
    out = dict(env)
    out["result_id"] = result_id
    if proposal is None:
        return out
    spec, err = proposal
    if err:
        out["chart_error"] = err
        out.pop("chart_spec", None)
        return out
    out["chart_spec"] = spec
    out.pop("chart_error", None)
    return out


def _propose(
    profile: Mapping[str, Any], result_id: str
) -> tuple[dict[str, Any] | None, str | None] | None:
    """One call. A transport failure returns None (no spec, no error card)."""
    body = request_body(profile, result_id)
    fn = default_transport
    from dms_executor.chart_spec import _TRANSPORT

    bound = _TRANSPORT.get()
    if bound is not None:
        fn = bound
    try:
        payload = fn(body)
    except ChartSpecError:
        return None
    except Exception:
        return None
    return validate_netie_spec(payload, profile, result_id)


def _types(profile: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    columns = profile.get("columns")
    if not isinstance(columns, list):
        return out
    for col in columns:
        if not isinstance(col, Mapping):
            continue
        name = col.get("name")
        typ = col.get("type")
        if isinstance(name, str) and name and isinstance(typ, str) and name not in out:
            out[name] = typ
    return out


def _parse(payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    raw_type = payload.get("type", payload.get("kind"))
    if not isinstance(raw_type, str) or not raw_type:
        return None, "type is required"
    if raw_type not in TYPES:
        return None, f"type '{raw_type}' is not a Netie chart type"
    title = payload.get("title")
    if not isinstance(title, str) or not title.strip():
        return None, "title is required (the finding)"
    title = title.strip()
    if len(title) > 200:
        return None, "title is longer than 200 characters"
    x = payload.get("x")
    if x is None or x == "":
        x_out: str | None = None
    elif isinstance(x, str):
        x_out = x
    else:
        return None, "x must be a column name"
    raw_y = payload.get("y")
    if isinstance(raw_y, str):
        raw_y = [raw_y]
    if raw_type == "kpi" and (raw_y is None or raw_y == []):
        return None, "y is required"
    if not isinstance(raw_y, list) or not raw_y:
        return None, "y is required"
    y: list[str] = []
    for item in raw_y:
        if not isinstance(item, str) or not item:
            return None, "y must be column names"
        y.append(item)
    series = payload.get("series", None)
    if series is None or series == "":
        series_out: str | None = None
    elif isinstance(series, str):
        series_out = series
    else:
        return None, "series must be a column name or null"
    aggs, agg_err = _parse_aggregations(payload.get("aggregations"))
    if agg_err:
        return None, agg_err
    sort, sort_err = _parse_sort(payload.get("sort"))
    if sort_err:
        return None, sort_err
    labels, lab_err = _parse_labels(payload.get("labels"))
    if lab_err:
        return None, lab_err
    kpis, kpi_err = _parse_kpis(payload.get("kpis"))
    if kpi_err:
        return None, kpi_err
    insights, ins_err = _parse_insights(payload.get("insights"))
    if ins_err:
        return None, ins_err
    given = payload.get("result_id")
    given_id = given.strip() if isinstance(given, str) and given.strip() else None
    return {
        "type": raw_type,
        "x": x_out,
        "y": y,
        "series": series_out,
        "aggregations": aggs,
        "sort": sort,
        "labels": labels,
        "title": title,
        "kpis": kpis,
        "insights": insights,
        "given_result_id": given_id,
    }, None


def _parse_aggregations(raw: Any) -> tuple[dict[str, str], str | None]:
    if raw is None or raw == {}:
        return {}, None
    if not isinstance(raw, dict):
        return {}, "aggregations must be an object of column to fn"
    out: dict[str, str] = {}
    for key, fn in raw.items():
        if not isinstance(key, str) or not key:
            return {}, "aggregations keys must be column names"
        if fn not in AGG_FNS:
            return {}, f"aggregation '{fn}' is not sum, avg, count, min, or max"
        out[key] = str(fn)
    return out, None


def _parse_sort(raw: Any) -> tuple[dict[str, str] | None, str | None]:
    if raw is None or raw == "" or raw == {}:
        return None, None
    if not isinstance(raw, dict):
        return None, "sort must be {column, dir}"
    col = raw.get("column")
    direction = raw.get("dir", "desc")
    if not isinstance(col, str) or not col:
        return None, "sort.column must be a column name"
    if direction not in SORT_DIRS:
        return None, "sort.dir must be asc or desc"
    return {"column": col, "dir": str(direction)}, None


def _parse_labels(raw: Any) -> tuple[dict[str, str], str | None]:
    if raw is None or raw == {}:
        return {}, None
    if not isinstance(raw, dict):
        return {}, "labels must be an object"
    out: dict[str, str] = {}
    for key in ("x", "y"):
        value = raw.get(key)
        if value is None or value == "":
            continue
        if not isinstance(value, str):
            return {}, "labels.x and labels.y must be strings"
        out[key] = value
    return out, None


def _parse_kpis(raw: Any) -> tuple[list[dict[str, str]], str | None]:
    if raw is None or raw == []:
        return [], None
    if not isinstance(raw, list):
        return [], "kpis must be an array"
    out: list[dict[str, str]] = []
    for item in raw[:8]:
        if not isinstance(item, dict):
            return [], "each kpi must be an object"
        label = item.get("label")
        column = item.get("column")
        fn = item.get("fn", "sum")
        if not isinstance(label, str) or not label.strip():
            return [], "kpi.label is required"
        if not isinstance(column, str) or not column:
            return [], "kpi.column must be a column name"
        if fn not in AGG_FNS:
            return [], f"kpi.fn '{fn}' is not sum, avg, count, min, or max"
        out.append({"label": label.strip(), "column": column, "fn": str(fn)})
    return out, None


def _parse_insights(raw: Any) -> tuple[list[dict[str, str]], str | None]:
    if raw is None or raw == []:
        return [], None
    if not isinstance(raw, list):
        return [], "insights must be an array"
    out: list[dict[str, str]] = []
    for item in raw[:6]:
        if not isinstance(item, dict):
            return [], "each insight must be an object"
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            return [], "insight.text is required"
        owner = item.get("owner")
        action = item.get("action")
        row = {"text": text.strip()}
        if isinstance(owner, str) and owner.strip():
            row["owner"] = owner.strip()
        if isinstance(action, str) and action.strip():
            row["action"] = action.strip()
        out.append(row)
    return out, None


def _shape_err(
    kind: str,
    x: str | None,
    y: Sequence[str],
    series: str | None,
    types: Mapping[str, str],
) -> str | None:
    if any(types.get(name) != "number" for name in y):
        return "y columns must be numbers"
    if len(set(y)) != len(y):
        return "y columns must be unique"
    if x is not None and x in y:
        return "x cannot also be a y column"
    if series is not None and (series == x or series in y):
        return "series cannot also be x or y"
    if kind == "kpi":
        if len(y) != 1:
            return "kpi needs one y column"
        return None
    if x is None:
        return "x is required"
    xt = types[x]
    cat = xt in _CAT
    if kind in {"bar", "waterfall", "funnel", "table_sparkline"}:
        if not cat:
            return f"{kind} needs a text or date x"
        if len(y) != 1:
            return f"{kind} needs one y column"
        if kind == "table_sparkline":
            return None
        if series is not None and types.get(series) not in _CAT:
            return "series must be text or date"
        return None
    if kind in {"line", "area"}:
        if xt not in {"text", "date", "number"}:
            return f"{kind} needs a text, date, or number x"
        if len(y) != 1:
            return f"{kind} needs one y column"
        if series is not None and types.get(series) not in _CAT:
            return "series must be text or date"
        return None
    if kind == "scatter":
        if xt != "number":
            return "scatter needs a number x"
        if len(y) != 1:
            return "scatter needs one y column"
        if series is not None:
            return "scatter does not take a series"
        return None
    if kind == "stacked":
        if not cat:
            return "stacked needs a text or date x"
        if series is None:
            return None if len(y) >= 2 else "stacked needs two y columns, or one y and a series"
        if types.get(series) not in _CAT:
            return "series must be text or date"
        return None if len(y) == 1 else "stacked with a series needs one y column"
    if kind == "heatmap":
        if series is None:
            return "heatmap needs a series column for the other axis"
        if types.get(series) not in _CAT and types.get(series) != "number":
            return "heatmap series must be text, date, or number"
        if len(y) != 1:
            return "heatmap needs one y column"
        return None
    return f"type '{kind}' is not a Netie chart type"


def _aggregations_err(aggs: Mapping[str, str], types: Mapping[str, str]) -> str | None:
    have = ", ".join(types) if types else "(none)"
    for name, fn in aggs.items():
        if name not in types:
            return f"column '{name}' is not in the result (have: {have})"
        if fn != "count" and types[name] != "number":
            return f"aggregation '{fn}' needs a number column"
    return None


def _sort_err(
    sort: Mapping[str, str] | None,
    types: Mapping[str, str],
    x: str | None,
    y: Sequence[str],
    series: str | None,
) -> str | None:
    if sort is None:
        return None
    col = sort["column"]
    have = ", ".join(types) if types else "(none)"
    if col not in types:
        return f"column '{col}' is not in the result (have: {have})"
    allowed = {name for name in (x, series, *y) if name}
    if col not in allowed:
        return f"sort.column '{col}' is not x, y, or series"
    return None


def _kpis_err(kpis: Sequence[Mapping[str, str]], types: Mapping[str, str]) -> str | None:
    have = ", ".join(types) if types else "(none)"
    for item in kpis:
        col = item["column"]
        if col not in types:
            return f"column '{col}' is not in the result (have: {have})"
        if item["fn"] != "count" and types[col] != "number":
            return "kpi.column must be a number"
    return None


propose_netie = _propose
