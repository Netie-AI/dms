#!/usr/bin/env python3
"""检查脚手架：破折号、外部 AI 调用、各工具自检、没有残留示例 skill。"""

import os
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

PACK_ROOT = Path(__file__).resolve().parent.parent
TOOLS = PACK_ROOT / "tools"

# 主机名拆开写，避免本文件自己命中下面的扫描。
_HOSTS = (
    "api." + "openai.com",
    "anthropic" + ".com",
    "generativelanguage" + ".googleapis.com",
)
_VENDORS = (
    "open" + "ai",
    "anthrop" + "ic",
    "google.generative" + "ai",
)


def find_dashes(root):
    em = "\u2014"
    en = "\u2013"
    em_bytes = em.encode("utf-8")
    en_bytes = en.encode("utf-8")
    hits = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        data = path.read_bytes()
        if em_bytes not in data and en_bytes not in data:
            continue
        text = data.decode("utf-8", errors="replace")
        relative = path.relative_to(root).as_posix()
        for lineno, line in enumerate(text.splitlines(), 1):
            if em in line or en in line:
                hits.append(f"{relative}:{lineno} 含有 em dash 或 en dash")
    return hits


def find_external_calls(tools_dir):
    hits = []
    import_patterns = [
        re.compile(rf"(?m)^[ \t]*(?:import|from)[ \t]+{re.escape(vendor)}\b")
        for vendor in _VENDORS
    ]
    for path in sorted(tools_dir.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        relative = path.relative_to(PACK_ROOT).as_posix()
        for host in _HOSTS:
            if host in text:
                hits.append(f"{relative}: 出现外部地址 {host}")
        for vendor, pattern in zip(_VENDORS, import_patterns):
            if pattern.search(text):
                hits.append(f"{relative}: 引用外部 SDK {vendor}")
    return hits


def run_command(args, env):
    try:
        return subprocess.run(
            args,
            cwd=PACK_ROOT,
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        return subprocess.CompletedProcess(args, 1, stdout, stderr + "\n超时")


def demo_leftovers():
    hits = []
    skills_csv = PACK_ROOT / "registry" / "skills.csv"
    if skills_csv.is_file() and "demo-sample" in skills_csv.read_text(encoding="utf-8"):
        hits.append("registry/skills.csv 仍有 demo-sample 行")
    skills_dir = PACK_ROOT / "skills"
    if skills_dir.is_dir():
        for path in skills_dir.iterdir():
            if path.is_dir() and "demo-sample" in path.name:
                hits.append(f"残留目录 skills/{path.name}")
    return hits


def self_check():
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    python = sys.executable
    failures = []
    commands = [
        ([python, str(TOOLS / "score_scenarios.py")], None),
        ([python, str(TOOLS / "new_skill.py"), "--self-check"], "self-check ok"),
        ([python, str(TOOLS / "run_eval.py"), "--self-check"], "self-check ok"),
        ([python, str(TOOLS / "weekly_report.py")], None),
    ]
    for command, marker in commands:
        completed = run_command(command, env)
        label = " ".join(command[1:])
        if completed.returncode != 0:
            failures.append(
                f"命令失败 ({completed.returncode}): {label}\n{completed.stdout}\n{completed.stderr}"
            )
            continue
        if marker and marker not in completed.stdout:
            failures.append(f"命令没有打印 {marker}: {label}\n{completed.stdout}")
        if command[-1].endswith("weekly_report.py"):
            lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
            if not lines or not re.fullmatch(r"reports/weekly/\d{4}-\d{2}\.md", lines[-1]):
                failures.append(f"周报路径不对:\n{completed.stdout}")
            elif not (PACK_ROOT / lines[-1]).is_file():
                failures.append(f"周报文件不存在: {lines[-1]}")
    failures.extend(find_dashes(PACK_ROOT))
    failures.extend(find_external_calls(TOOLS))
    failures.extend(demo_leftovers())
    if failures:
        for item in failures:
            print(item)
        return 1
    print("pack check ok")
    return 0


def main(argv):
    if argv[1:] not in ([], ["--self-check"]):
        print("用法: python tools/check_pack.py --self-check")
        return 1
    return self_check()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
