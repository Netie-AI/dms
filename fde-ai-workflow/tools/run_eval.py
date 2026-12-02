#!/usr/bin/env python3
"""按 eval-cases.yaml 检查一个 skill。默认用 MockAdapter，不访问网络。"""

import sys

sys.dont_write_bytecode = True

from datetime import date
from pathlib import Path

import yaml

import new_skill

PACK_ROOT = Path(__file__).resolve().parent.parent
INTERNAL_MESSAGE = "实现时只能调用公司批准的内部平台 API"

# 文本来自 templates/eval-cases.yaml 的 C001 和 C002。只让 demo-sample-eval 通过。
_PASS_TEXT = "\n".join(
    [
        "输出必须包含的要点 1",
        "输出必须包含的要点 2",
        "明确说明超出范围",
        "建议联系的人或渠道",
    ]
)
_PASS_SOURCES = ["<应引用的文档名>"]


class Adapter:
    def answer(self, skill_id, case_input):
        raise NotImplementedError


class MockAdapter(Adapter):
    def answer(self, skill_id, case_input):
        if skill_id == "demo-sample-eval" and isinstance(case_input, str):
            return {"text": _PASS_TEXT, "sources": list(_PASS_SOURCES)}
        return {"text": "假回答", "sources": []}


class InternalPlatformAdapter(Adapter):
    def answer(self, skill_id, case_input):
        raise NotImplementedError(INTERNAL_MESSAGE)


def as_str_list(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return ["" if item is None else str(item) for item in value]
    return [str(value)]


def judge(case, result):
    reasons = []
    if not isinstance(result, dict):
        return ["回答格式不对"]
    text = result.get("text", "")
    sources = result.get("sources", [])
    if not isinstance(text, str):
        reasons.append("text 不是字符串")
        text = ""
    if not isinstance(sources, list):
        reasons.append("sources 不是列表")
        sources = []
    for point in as_str_list(case.get("expected_points")):
        if point not in text:
            reasons.append(f"缺少要点: {point}")
    for cite in as_str_list(case.get("must_cite")):
        if cite not in sources:
            reasons.append(f"缺少引用: {cite}")
    for banned in as_str_list(case.get("must_not")):
        if banned and banned in text:
            reasons.append(f"出现禁止内容: {banned}")
    return reasons


def load_cases(skill_id):
    path = PACK_ROOT / "skills" / skill_id / "eval-cases.yaml"
    if not path.is_file():
        raise FileNotFoundError(f"找不到 skills/{skill_id}/eval-cases.yaml")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("eval-cases.yaml 格式不对")
    cases = data.get("cases") or []
    if not isinstance(cases, list):
        raise ValueError("cases 不是列表")
    raw_threshold = data.get("pass_threshold", 0.85)
    if raw_threshold is None or raw_threshold == "":
        threshold = 0.85
    else:
        threshold = float(raw_threshold)
    return cases, threshold


def update_registry(skill_id, rate, day):
    fieldnames, rows = new_skill.read_skills()
    found = False
    for row in rows:
        if (row.get("id") or "").strip() == skill_id:
            row["eval_pass_rate"] = f"{rate:.4f}"
            row["last_eval_date"] = day
            found = True
    if not found:
        print(f"registry/skills.csv 中没有 {skill_id}，不新增行")
        return False
    new_skill.write_skills(fieldnames, rows)
    return True


def execute(skill_id, adapter):
    cases, threshold = load_cases(skill_id)
    failures = []
    passes = 0
    for index, case in enumerate(cases, 1):
        if not isinstance(case, dict):
            failures.append(
                {"id": f"(第{index}条)", "critical": False, "reason": "用例格式不对"}
            )
            continue
        case_id = str(case.get("id") or f"(第{index}条)")
        try:
            result = adapter.answer(skill_id, case.get("input"))
        except NotImplementedError:
            raise
        reasons = judge(case, result)
        if reasons:
            severity = str(case.get("severity") or "").strip()
            failures.append(
                {
                    "id": case_id,
                    "critical": severity == "critical",
                    "reason": "；".join(reasons),
                }
            )
        else:
            passes += 1
    total = len(cases)
    rate = (passes / total) if total else 0.0
    critical_failed = any(item["critical"] for item in failures)
    overall = "FAIL" if critical_failed or rate < threshold else "PASS"
    warned = total < 30
    print(f"通过率: {rate:.4f} ({passes}/{total})")
    print(overall)
    for item in failures:
        mark = " [critical]" if item["critical"] else ""
        print(f"{item['id']}{mark}: {item['reason']}")
    if warned:
        print("用例少于 30 条，不能进试点。")
    update_registry(skill_id, rate, date.today().isoformat())
    return {
        "overall": overall,
        "rate": rate,
        "total": total,
        "passes": passes,
        "failures": failures,
        "warned": warned,
    }


def make_adapter(name):
    if name == "mock":
        return MockAdapter()
    if name == "internal":
        return InternalPlatformAdapter()
    print(f"未知 adapter: {name}")
    return None


def self_check():
    skill_id = "demo-sample-eval"
    name = "示例评估"
    role = "示例角色"
    try:
        InternalPlatformAdapter().answer(skill_id, "x")
    except NotImplementedError as exc:
        if str(exc) != INTERNAL_MESSAGE:
            print("self-check 失败: InternalPlatformAdapter 的报错文本不对")
            return 1
    else:
        print("self-check 失败: InternalPlatformAdapter 未抛出 NotImplementedError")
        return 1
    message = new_skill.in_use_message(skill_id)
    if message:
        print(message)
        return 2
    code = new_skill.create_skill(skill_id, name, role)
    if code != 0:
        return code
    try:
        result = execute(skill_id, MockAdapter())
        _fields, rows = new_skill.read_skills()
        row = next((item for item in rows if (item.get("id") or "").strip() == skill_id), None)
        problems = []
        if result["overall"] != "PASS":
            problems.append(f"期望 PASS，实际 {result['overall']}")
        if not result["warned"]:
            problems.append("没有出现用例不足的警告")
        if result["total"] != 2:
            problems.append(f"期望 2 条用例，实际 {result['total']}")
        if abs(result["rate"] - 1.0) > 1e-9:
            problems.append(f"期望通过率 1，实际 {result['rate']}")
        if row is None:
            problems.append("csv 没有该行")
        else:
            if row.get("eval_pass_rate") != "1.0000":
                problems.append(f"csv 通过率不对: {row.get('eval_pass_rate')}")
            if row.get("last_eval_date") != date.today().isoformat():
                problems.append(f"csv 日期不对: {row.get('last_eval_date')}")
        if problems:
            print("self-check 失败: " + "；".join(problems))
            return 1
    finally:
        new_skill.delete_skill(skill_id)
    if new_skill.skill_in_use(skill_id):
        print("self-check 失败: 示例没有删干净")
        return 1
    print("self-check ok")
    return 0


def parse_args(argv):
    if argv == ["--self-check"]:
        return "self", None, None
    adapter = "mock"
    positional = []
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == "--adapter":
            if index + 1 >= len(argv):
                return "usage", None, None
            adapter = argv[index + 1]
            index += 2
            continue
        if item.startswith("--"):
            return "usage", None, None
        positional.append(item)
        index += 1
    if len(positional) != 1:
        return "usage", None, None
    return "run", positional[0], adapter


def main(argv):
    action, skill_id, adapter_name = parse_args(argv[1:])
    if action == "usage":
        print("用法: python tools/run_eval.py <skill_id> [--adapter mock]")
        print("或者: python tools/run_eval.py --self-check")
        return 1
    if action == "self":
        return self_check()
    adapter = make_adapter(adapter_name)
    if adapter is None:
        return 1
    try:
        execute(skill_id, adapter)
    except FileNotFoundError as exc:
        print(exc)
        return 1
    except ValueError as exc:
        print(exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
