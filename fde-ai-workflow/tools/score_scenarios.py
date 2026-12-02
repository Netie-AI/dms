#!/usr/bin/env python3
"""计算 registry/scenarios.csv 的优先分。"""

import csv
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

PACK_ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = PACK_ROOT / "registry" / "scenarios.csv"

EXPECTED_HEADER = [
    "场景ID",
    "场景名称",
    "部门",
    "角色",
    "频次(次/周)",
    "单次耗时(分钟)",
    "可标准化(1-5)",
    "数据可获得性(1-5)",
    "出错代价(1-5)",
    "优先分",
    "状态",
    "备注",
]

POSITIVE_COLS = ("频次(次/周)", "单次耗时(分钟)")
SCORE_COLS = ("可标准化(1-5)", "数据可获得性(1-5)", "出错代价(1-5)")
TABLE_COLS = [
    "场景ID",
    "场景名称",
    "频次(次/周)",
    "单次耗时(分钟)",
    "可标准化(1-5)",
    "数据可获得性(1-5)",
    "出错代价(1-5)",
    "优先分",
]


def parse_positive(label, raw):
    text = (raw or "").strip()
    if text == "":
        return None, f"{label}缺失"
    if not re.fullmatch(r"\d+(\.\d+)?", text):
        return None, f"{label}必须是大于 0 的数字"
    value = float(text)
    if value <= 0:
        return None, f"{label}必须是大于 0 的数字"
    return value, None


def parse_score(label, raw):
    text = (raw or "").strip()
    if text == "":
        return None, f"{label}缺失"
    if not re.fullmatch(r"[1-5]", text):
        return None, f"{label}必须是 1 到 5 的整数"
    return int(text), None


def validate(row):
    """Return (score, None) or (None, reason)."""
    reasons = []
    numbers = {}
    for column in POSITIVE_COLS:
        value, error = parse_positive(column, row.get(column))
        if error:
            reasons.append(error)
        else:
            numbers[column] = value
    for column in SCORE_COLS:
        value, error = parse_score(column, row.get(column))
        if error:
            reasons.append(error)
        else:
            numbers[column] = value
    if reasons:
        return None, "；".join(reasons)
    score = (
        numbers["频次(次/周)"]
        * numbers["单次耗时(分钟)"]
        * numbers["可标准化(1-5)"]
        * numbers["数据可获得性(1-5)"]
        / numbers["出错代价(1-5)"]
    )
    return score, None


def read_rows(path):
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = []
        for row in reader:
            if _blank_row(row):
                continue
            rows.append(row)
    return fieldnames, rows


def _blank_row(row):
    for value in row.values():
        if isinstance(value, list):
            if value:
                return False
            continue
        if (value or "").strip():
            return False
    return True


def write_rows(path, fieldnames, rows):
    tmp = path.with_name(path.name + ".tmp")
    try:
        with tmp.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\n")
            writer.writeheader()
            for row in rows:
                writer.writerow(
                    {
                        key: "" if row.get(key) is None else row.get(key, "")
                        for key in fieldnames
                    }
                )
        tmp.replace(path)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise


def print_table(ranked):
    print(" | ".join(TABLE_COLS))
    for _score, row in ranked:
        print(" | ".join(str(row.get(column, "")) for column in TABLE_COLS))


def main():
    if not CSV_PATH.is_file():
        print("找不到 registry/scenarios.csv")
        return 1
    fieldnames, rows = read_rows(CSV_PATH)
    if fieldnames != EXPECTED_HEADER:
        print("registry/scenarios.csv 表头不正确")
        print("实际: " + ",".join(fieldnames))
        return 1
    ranked = []
    rejected = 0
    for row in rows:
        scene_id = (row.get("场景ID") or "").strip() or "(无场景ID)"
        score, reason = validate(row)
        if reason:
            print(f"{scene_id}: {reason}")
            rejected += 1
            continue
        row["优先分"] = f"{score:.4f}"
        ranked.append((score, row))
    ranked.sort(key=lambda item: (-item[0], item[1].get("场景ID") or ""))
    print_table(ranked)
    write_rows(CSV_PATH, fieldnames, rows)
    return 1 if rejected else 0


if __name__ == "__main__":
    sys.exit(main())
