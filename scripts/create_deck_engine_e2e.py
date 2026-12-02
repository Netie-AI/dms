"""CREATE-DECK-ENGINE-01 end-to-end run. Fictional data: EXAMPLE DATA, not a real company.

Runs DMS Create from this checkout, in process, against a running deck engine:

    draft turn (model) -> grant + SQL gates -> evidence -> engine /skills + /compose
    -> design turn (model) -> DMS figure, secret and PII guard -> engine /check
    -> one repair -> else the engine layout -> confirm -> engine /render zip (strict)

It calls the Create functions directly, so the API route layer (DMS key check, Cortex
compliance gate) is not part of this run. Everything after the route is the real code.

offline (default): both model turns are replayed from this file. No OpenVault call, no key.
    Two runs: "designed" (a good design ships) and "invented" (the design invents a figure,
    is sent back once, and the engine's own layout ships instead).

relay (--turns DIR): each model turn is written to DIR/turn-N.prompt.md (exactly what OpenVault
would get), and DIR/turn-N.reply.txt is played back as the model's answer. A missing reply stops
the run and names the file. A person or another model answers the prompt, then the run is repeated.
No OpenVault call, no key. With --demo the data is DMS's own demo warehouse.

live: both turns go to OpenVault with your customer key and the Create role. Set the key in
your own shell; this script reads it from the environment and never prints it:

    $env:NETIE_OV_KEY = "<your ov_ customer key>"
    python scripts/create_deck_engine_e2e.py --live

Needs the deck engine on --engine (default http://127.0.0.1:8790) and, for --live,
OpenVault on --openvault (default http://127.0.0.1:5000) with a provider for the role.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import warnings
from pathlib import Path
from typing import Any

MONTHS = [f"2026-{m:02d}" for m in range(1, 11)]
REVENUE = [286.0, 301.5, 318.2, 322.7, 340.1, 352.8, 366.4, 381.9, 397.3, 412.5]
ORDERS = [1840, 1902, 1985, 2010, 2096, 2150, 2231, 2298, 2367, 2441]
REGIONS = [
    ("华东", 1320.4, 12.6, 38.2),
    ("华南", 812.7, 15.1, 36.9),
    ("华北", 604.3, 8.4, 35.5),
    ("西南", 398.6, 19.8, 34.1),
    ("海外", 343.4, 41.5, 41.0),
]
CHANNELS = [("线上", 1530.9), ("门店", 1218.0), ("经销", 556.7), ("企业客户", 173.8)]
GRANTS = "monthly_sales,region_sales,channel_mix"
GOAL = "向经营管理团队汇报前十个月经营洞察，并提出下一步建议"
AUDIENCE = "经营管理团队"
SOURCE = "Netie DMS 受治理查询结果。示例数据，非真实数据。"

DEMO_GOAL = "向运营管理层汇报仓库容量、库存补货与供应商风险，并提出本月需要拍板的行动"
DEMO_AUDIENCE = "运营管理层"

SQL_MONTHS = "SELECT month, revenue_wan, orders FROM monthly_sales ORDER BY month"
SQL_TREND = "SELECT month, revenue_wan FROM monthly_sales ORDER BY month"
SQL_REGIONS = (
    "SELECT region, revenue_wan, growth_pct, margin_pct FROM region_sales ORDER BY growth_pct DESC"
)
SQL_GROWTH = "SELECT region, growth_pct FROM region_sales ORDER BY growth_pct DESC"
SQL_CHANNELS = "SELECT channel, revenue_wan FROM channel_mix ORDER BY revenue_wan DESC"


def lake(path: Path) -> None:
    import duckdb

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE monthly_sales (month VARCHAR, revenue_wan DOUBLE, orders INTEGER)")
    con.executemany(
        "INSERT INTO monthly_sales VALUES (?, ?, ?)",
        list(zip(MONTHS, REVENUE, ORDERS, strict=True)),
    )
    con.execute(
        "CREATE TABLE region_sales (region VARCHAR, revenue_wan DOUBLE, "
        "growth_pct DOUBLE, margin_pct DOUBLE)"
    )
    con.executemany("INSERT INTO region_sales VALUES (?, ?, ?, ?)", REGIONS)
    con.execute("CREATE TABLE channel_mix (channel VARCHAR, revenue_wan DOUBLE)")
    con.executemany("INSERT INTO channel_mix VALUES (?, ?)", CHANNELS)
    con.close()


def draft() -> dict[str, Any]:
    """What the draft turn writes: claims plus the SQL that backs them. DMS runs the SQL."""
    return {
        "kind": "slides",
        "title": "收入逐月上升，海外与线上驱动增长",
        "parts": [
            {
                "id": "trend",
                "title": "收入逐月上升，10月达412.5万元",
                "body": "10月收入412.5万元，订单2441单；1月收入286.0万元。",
                "sql": SQL_MONTHS,
                "charts": [{"label": "月度收入（万元）", "type": "line", "sql": SQL_TREND}],
            },
            {
                "id": "regions",
                "title": "海外增速41.5%，为增长最快区域",
                "body": "海外增速41.5%，毛利率41.0%；华东收入最高，为1320.4万元。",
                "sql": SQL_REGIONS,
                "charts": [{"label": "各区域同比增速（%）", "type": "bar", "sql": SQL_GROWTH}],
            },
            {
                "id": "channels",
                "title": "线上收入1530.9万元，为第一大渠道",
                "body": "线上收入1530.9万元，门店1218.0万元。",
                "sql": SQL_CHANNELS,
                "charts": [{"label": "渠道收入（万元）", "type": "pie", "sql": SQL_CHANNELS}],
            },
            {
                "id": "next",
                "title": "下一步",
                "body": "加大海外与线上投入；下次经营会复盘各区域增速与毛利率。",
            },
        ],
    }


def design(invent: bool) -> dict[str, Any]:
    """What a design turn writes from the evidence and the skill pack."""
    region_rows = [
        {"r": name, "rev": rev, "g": growth, "gm": margin} for name, rev, growth, margin in REGIONS
    ]
    by_growth = sorted(REGIONS, key=lambda row: row[2], reverse=True)
    headline = "10月收入==412.5万元==，海外增速41.5%领跑"
    if invent:
        headline = "前十个月收入==3479.4万元==，同比增长18.6%"
    spec: dict[str, Any] = {
        "kind": "deck",
        "meta": {
            "title": "收入逐月上升，海外与线上驱动增长",
            "org": "示例零售 经营分析",
            "label": "示例数据，非真实数据",
            "lang": "zh",
        },
        "style": {"pack": "huawei-red", "seed": 5, "density": "dense"},
        "slides": [
            {
                "layout": "cover",
                "kicker": "经营洞察",
                "title": "收入逐月上升，\n==海外与线上==驱动增长",
                "subtitle": "前十个月经营回顾与下一步建议",
                "image": {"art": "skyline", "hero": True},
            },
            {
                "layout": "dashboard",
                "kicker": "01 经营概览",
                "title": headline,
                "subtitle": "单位：万元；增速为百分比",
                "source": SOURCE,
                "blocks": [
                    {
                        "type": "kpis",
                        "items": [
                            {"label": "10月收入", "value": "412.5", "unit": "万元"},
                            {"label": "10月订单", "value": "2441", "unit": "单"},
                            {"label": "海外增速", "value": "41.5", "unit": "%"},
                            {"label": "线上收入", "value": "1530.9", "unit": "万元"},
                        ],
                    },
                    {
                        "type": "chart",
                        "chart": "line",
                        "title": "月度收入",
                        "note": "万元",
                        "categories": MONTHS,
                        "values": REVENUE,
                        "highlight": [9],
                        "decimals": 1,
                    },
                ],
            },
            {
                "layout": "exhibits",
                "kicker": "02 区域",
                "title": "海外增速==41.5%==领跑，西南19.8%居次",
                "source": SOURCE,
                "blocks": [
                    {
                        "type": "chart",
                        "chart": "hbar",
                        "title": "各区域同比增速",
                        "note": "%",
                        "categories": [row[0] for row in by_growth],
                        "values": [row[2] for row in by_growth],
                        "highlight": [0],
                        "decimals": 1,
                        "unit": "%",
                    },
                    {
                        "type": "table",
                        "title": "区域表现",
                        "columns": [
                            {"key": "r", "label": "区域"},
                            {"key": "rev", "label": "收入（万元）", "format": "num", "decimals": 1},
                            {"key": "g", "label": "同比", "format": "pct", "decimals": 1},
                            {"key": "gm", "label": "毛利率", "format": "pct", "decimals": 1},
                        ],
                        "rows": region_rows,
                    },
                ],
            },
            {
                "layout": "chart_drivers",
                "kicker": "03 渠道",
                "title": "线上收入==1530.9万元==，为第一大渠道",
                "source": SOURCE,
                "blocks": [
                    {
                        "type": "chart",
                        "chart": "donut",
                        "title": "渠道收入",
                        "note": "万元",
                        "categories": [row[0] for row in CHANNELS],
                        "values": [row[1] for row in CHANNELS],
                        "decimals": 1,
                    },
                    {
                        "type": "bullets",
                        "items": [
                            "线上收入1530.9万元，门店1218.0万元",
                            "经销与企业客户合计占比较小",
                        ],
                    },
                ],
            },
            {
                "layout": "closing",
                "title": "下一步：加大海外与线上投入",
                "subtitle": "请经营管理团队确认投入方向",
                "items": ["加大海外与线上投入", "下次经营会复盘各区域增速与毛利率"],
            },
        ],
    }
    return spec


def demo_lake(path: Path) -> str:
    """DMS's own demo warehouse (the data the laptop app serves). Returns the grant list."""
    from dms_executor.demo_warehouse import DEMO_TABLES, ensure_demo_warehouse

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    ensure_demo_warehouse(path)
    return ",".join(DEMO_TABLES)


class NeedReply(BaseException):
    """Not an Exception, so Create's own error handling cannot swallow it."""


class Relay:
    """Writes each model turn to a file and plays back the reply file next to it."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.calls = 0

    def __call__(self, body: dict[str, Any], api_key: str) -> Any:
        del api_key
        self.calls += 1
        stem = self.folder / f"turn-{self.calls}"
        self.folder.mkdir(parents=True, exist_ok=True)
        lines = [f"# turn {self.calls}, role {body.get('role')}", ""]
        for message in body.get("messages") or []:
            lines += [f"## {message.get('role')}", "", str(message.get("content")), ""]
        stem.with_suffix(".prompt.md").write_text("\n".join(lines), encoding="utf-8")
        reply = stem.with_suffix(".reply.txt")
        if not reply.is_file():
            raise NeedReply(str(reply))
        text = reply.read_text(encoding="utf-8")
        usage = {"prompt_tokens": len("\n".join(lines)) // 3, "completion_tokens": len(text) // 3}
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
        return {"choices": [{"message": {"role": "assistant", "content": text}}], "usage": usage}


class Replay:
    """Offline stand-in for OpenVault: the draft, then the design (twice for a repair)."""

    def __init__(self, invent: bool) -> None:
        self.invent = invent
        self.calls = 0

    def __call__(self, body: dict[str, Any], api_key: str) -> Any:
        del api_key
        self.calls += 1
        text = json.dumps(body.get("messages"), ensure_ascii=False)
        usage = {"prompt_tokens": len(text) // 3, "completion_tokens": 900, "total_tokens": 0}
        usage["total_tokens"] = usage["prompt_tokens"] + 900
        if "<evidence>" not in text:
            return {"content": draft(), "usage": usage}
        spec = design(self.invent)
        return {
            "choices": [{"message": {"role": "assistant", "content": json.dumps(spec)}}],
            "usage": usage,
        }


def run(
    name: str,
    out: Path,
    key: str,
    transport: Any | None,
    goal: str = GOAL,
    audience: str = AUDIENCE,
) -> dict[str, Any]:
    from dms_core import create_generator, deck_engine
    from dms_executor import create_surface
    from dms_executor.lake_registry import close_lakes

    deck_engine._CACHE.clear()
    if transport is not None:
        create_generator.default_transport = transport  # type: ignore[assignment]
    started = time.perf_counter()
    opened = create_surface.start_session(
        space_id="space-e2e",
        kind="slides",
        goal=goal,
        audience=audience,
        api_key=key,
        actor="e2e",
    )
    session_id = opened["session_id"]
    view = create_surface.generate_artifact(session_id=session_id, api_key=key)
    result: dict[str, Any] = {
        "run": name,
        "session_id": session_id,
        "shown": view["shown"],
        "issues": view["issues"],
        "deck": view.get("deck"),
        "attempts": view["attempts"],
        "spend": view.get("spend"),
    }
    if view["shown"]:
        close_lakes()
        create_surface.confirm_final(session_id=session_id, actor="e2e")
        stored = json.loads((out / "store" / f"{session_id}.json").read_text(encoding="utf-8"))
        result["files"] = stored.get("files")
        result["deck_after_render"] = {
            key: value for key, value in (stored.get("deck") or {}).items() if key != "spec"
        }
        result["folder"] = str(out / "store" / session_id)
    result["seconds"] = round(time.perf_counter() - started, 1)
    return result


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    # The Create layout check draws charts with matplotlib, which warns per missing CJK glyph.
    warnings.filterwarnings("ignore", message="Glyph .* missing from font")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true", help="call OpenVault with NETIE_OV_KEY")
    parser.add_argument("--turns", help="relay folder: prompts out, reply files in")
    parser.add_argument("--demo", action="store_true", help="use DMS's own demo warehouse")
    parser.add_argument("--goal", default="")
    parser.add_argument("--out", default="out/create-deck-e2e")
    parser.add_argument("--engine", default="http://127.0.0.1:8790")
    parser.add_argument("--openvault", default="http://127.0.0.1:5000")
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    grants = GRANTS
    if args.demo:
        grants = demo_lake(out / "lake.duckdb")
    else:
        lake(out / "lake.duckdb")
    goal = args.goal or (DEMO_GOAL if args.demo else GOAL)
    audience = DEMO_AUDIENCE if args.demo else AUDIENCE
    os.environ.update(
        {
            "DMS_CREATE": "1",
            "DMS_CREATE_DECK_ENGINE": "1",
            "DECK_ENGINE_URL": args.engine,
            "DMS_CREATE_STORE": str(out / "store"),
            "DMS_CREATE_WAREHOUSE": str(out / "lake.duckdb"),
            "DMS_CREATE_GRANTS": grants,
            "DMS_CREATE_GENERATOR": "claude_api",
            "OPENVAULT_URL": args.openvault,
        }
    )
    results = []
    if args.turns:
        try:
            results.append(
                run("relay", out, "ov_relay_no_call", Relay(Path(args.turns)), goal, audience)
            )
        except NeedReply as missing:
            print(f"need a reply: write the model's answer to {missing} and run again")
            return 3
    elif args.live:
        key = os.environ.get("NETIE_OV_KEY", "").strip()
        if not key.startswith("ov_"):
            print("Set NETIE_OV_KEY to your OpenVault customer key (ov_...) in this shell first.")
            return 2
        results.append(run("live", out, key, None, goal, audience))
    else:
        offline = "ov_offline_replay_no_call"
        results.append(run("designed", out, offline, Replay(invent=False)))
        results.append(run("invented", out, offline, Replay(invent=True)))
    (out / "summary.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    for item in results:
        deck = item.get("deck") or {}
        print(
            f"[{item['run']}] shown={item['shown']} issues={item['issues']} "
            f"deck={deck.get('status')} source={deck.get('source')} score={deck.get('score')} "
            f"fails={deck.get('fails')} warns={deck.get('warns')} "
            f"replaced_because={deck.get('replaced_because')} seconds={item['seconds']}"
        )
        after = item.get("deck_after_render") or {}
        if after:
            rendered = after.get("rendered") or {}
            print(
                f"    confirm: deck={after.get('status')} code={after.get('code')} "
                f"engine_score={rendered.get('x-deck-score')} files={item.get('files')}"
            )
        if item.get("folder"):
            print(f"    folder: {item['folder']}")
    print(f"summary: {out / 'summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
