#!/usr/bin/env python3
"""根据 registry 生成本周周报。自由填写的段落留空。"""

import csv
import sys
from datetime import date, timedelta
from pathlib import Path

sys.dont_write_bytecode = True

PACK_ROOT = Path(__file__).resolve().parent.parent
REGISTRY = PACK_ROOT / "registry"
TEMPLATE = PACK_ROOT / "templates" / "weekly-update.md"
OUTPUT_DIR = PACK_ROOT / "reports" / "weekly"


def read_csv(path):
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        rows = []
        for row in reader:
            if _blank_row(row):
                continue
            rows.append(row)
    return rows


def _blank_row(row):
    for value in row.values():
        if isinstance(value, list):
            if value:
                return False
            continue
        if (value or "").strip():
            return False
    return True


def count_by(rows, key):
    counts = {}
    for row in rows:
        label = (row.get(key) or "").strip() or "(空)"
        counts[label] = counts.get(label, 0) + 1
    return counts


def render_counts(counts):
    if not counts:
        return "无"
    lines = ["| 状态 | 数量 |", "|---|---|"]
    for label in sorted(counts):
        lines.append(f"| {label} | {counts[label]} |")
    return "\n".join(lines)


def average_rate(rows):
    rates = []
    for row in rows:
        raw = (row.get("eval_pass_rate") or "").strip()
        if not raw:
            continue
        try:
            rates.append(float(raw))
        except ValueError:
            continue
    if not rates:
        return "无"
    return f"{sum(rates) / len(rates):.4f}"


def work_logic_count():
    folder = PACK_ROOT / "work-logic"
    if not folder.is_dir():
        return 0
    return sum(1 for path in folder.glob("*.md") if path.name != "_template.md")


def phase_line():
    if not TEMPLATE.is_file():
        return "由我填写"
    lines = TEMPLATE.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        if line.strip() != "## 阶段":
            continue
        for follow in lines[index + 1 :]:
            if follow.startswith("## "):
                break
            if follow.strip():
                return follow
    return "由我填写"


def build_report(today=None):
    today = today or date.today()
    year, week, weekday = today.isocalendar()
    monday = today - timedelta(days=weekday - 1)
    sunday = monday + timedelta(days=6)
    scenarios = read_csv(REGISTRY / "scenarios.csv")
    skills = read_csv(REGISTRY / "skills.csv")
    patterns = read_csv(REGISTRY / "patterns.csv")
    scenario_counts = count_by(scenarios, "状态")
    skill_counts = count_by(skills, "status")
    title = (
        f"# AI 作业平台周报：第 {week} 周"
        f"（{monday.isoformat()} 至 {sunday.isoformat()}）"
    )
    parts = [
        title,
        "",
        "## 一句话",
        "由我填写",
        "",
        "## 阶段",
        phase_line(),
        "",
        "## 本周完成",
        "由我填写",
        "",
        "## 关键数据",
        "| 指标 | 上周 | 本周 |",
        "|---|---|---|",
        f"| 作业逻辑文档数 | | {work_logic_count()} |",
        f"| 候选场景数 | | {scenario_counts.get('候选', 0)} |",
        f"| 上线 skill 数 | | {skill_counts.get('live', 0)} |",
        "| 周活用户 | | |",
        "| 本周节省工时 | | |",
        "",
        "场景按状态：",
        "",
        render_counts(scenario_counts),
        "",
        "技能按 status：",
        "",
        render_counts(skill_counts),
        "",
        f"模式数：{len(patterns)}",
        "",
        f"平均评估通过率：{average_rate(skills)}",
        "",
        "## 问题和需要的支持",
        "由我填写",
        "",
        "## 下周计划",
        "由我填写",
        "",
    ]
    filename = f"{year}-{week:02d}.md"
    return filename, "\n".join(parts)


def main():
    for name in ("scenarios.csv", "skills.csv", "patterns.csv"):
        if not (REGISTRY / name).is_file():
            print(f"找不到 registry/{name}")
            return 1
    filename, body = build_report()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    destination = OUTPUT_DIR / filename
    destination.write_text(body, encoding="utf-8", newline="\n")
    print(destination.relative_to(PACK_ROOT).as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
