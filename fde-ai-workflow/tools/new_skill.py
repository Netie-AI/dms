#!/usr/bin/env python3
"""从 skills/_template 复制一个 skill，并登记到 registry/skills.csv。"""

import csv
import re
import shutil
import sys
from pathlib import Path

sys.dont_write_bytecode = True

PACK_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = PACK_ROOT / "skills"
TEMPLATE_DIR = SKILLS_DIR / "_template"
SKILLS_CSV = PACK_ROOT / "registry" / "skills.csv"

ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+){2,}$")
SKILL_FIELDS = [
    "id",
    "name",
    "role",
    "version",
    "status",
    "business_owner",
    "tech_owner",
    "eval_pass_rate",
    "last_eval_date",
]


def read_skills():
    if not SKILLS_CSV.is_file():
        raise FileNotFoundError("找不到 registry/skills.csv")
    with SKILLS_CSV.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = [row for row in reader if not _blank_row(row)]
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


def write_skills(fieldnames, rows):
    tmp = SKILLS_CSV.with_name(SKILLS_CSV.name + ".tmp")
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
        tmp.replace(SKILLS_CSV)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise


def in_use_message(skill_id):
    reasons = []
    folder = SKILLS_DIR / skill_id
    if folder.exists():
        reasons.append(f"目录已存在: skills/{skill_id}")
    _fields, rows = read_skills()
    if any((row.get("id") or "").strip() == skill_id for row in rows):
        reasons.append(f"registry/skills.csv 已有 {skill_id}")
    if not reasons:
        return None
    return "；".join(reasons)


def skill_in_use(skill_id):
    return in_use_message(skill_id) is not None


def replace_front_matter(text, mapping):
    if not text.startswith("---"):
        raise ValueError("SKILL.md 缺少 front matter")
    end = text.find("\n---", 3)
    if end == -1:
        raise ValueError("SKILL.md front matter 没有结束")
    lines = text[:end].splitlines()
    found = set()
    new_lines = []
    for line in lines:
        key = line.split(":", 1)[0].strip()
        if key in mapping:
            new_lines.append(f"{key}: {mapping[key]}")
            found.add(key)
        else:
            new_lines.append(line)
    missing = set(mapping) - found
    if missing:
        raise ValueError("front matter 缺少字段: " + ", ".join(sorted(missing)))
    return "\n".join(new_lines) + text[end:]


def replace_skill_id(text, skill_id):
    lines = text.splitlines(keepends=True)
    found = False
    output = []
    for line in lines:
        stripped = line.lstrip()
        if not found and stripped.startswith("skill_id:"):
            newline = "\n" if line.endswith("\n") else ""
            indent = line[: len(line) - len(stripped)]
            output.append(f"{indent}skill_id: {skill_id}{newline}")
            found = True
        else:
            output.append(line)
    if not found:
        raise ValueError("eval-cases.yaml 缺少 skill_id")
    return "".join(output)


def create_skill(skill_id, name, role):
    """Return 0 on success, 1 on bad input, 2 if the id is already used."""
    skill_id = skill_id.strip()
    name = name.strip()
    role = role.strip()
    if not ID_RE.fullmatch(skill_id):
        print("id 必须匹配 ^[a-z0-9]+(-[a-z0-9]+){2,}$（小写，至少 3 段）")
        return 1
    if not name or not role:
        print("名称和角色不能为空")
        return 1
    message = in_use_message(skill_id)
    if message:
        print(message)
        return 2
    if not TEMPLATE_DIR.is_dir():
        print("找不到 skills/_template")
        return 1
    required = ("SKILL.md", "eval-cases.yaml")
    missing = [filename for filename in required if not (TEMPLATE_DIR / filename).is_file()]
    if missing:
        print("模板缺少文件: " + ", ".join(missing))
        return 1
    dest = SKILLS_DIR / skill_id
    shutil.copytree(TEMPLATE_DIR, dest)
    try:
        skill_path = dest / "SKILL.md"
        skill_path.write_text(
            replace_front_matter(
                skill_path.read_text(encoding="utf-8"),
                {"id": skill_id, "name": name, "role": role},
            ),
            encoding="utf-8",
            newline="\n",
        )
        eval_path = dest / "eval-cases.yaml"
        eval_path.write_text(
            replace_skill_id(eval_path.read_text(encoding="utf-8"), skill_id),
            encoding="utf-8",
            newline="\n",
        )
        fieldnames, rows = read_skills()
        if fieldnames != SKILL_FIELDS:
            raise ValueError("registry/skills.csv 表头不正确")
        rows.append(
            {
                "id": skill_id,
                "name": name,
                "role": role,
                "version": "0.1.0",
                "status": "draft",
                "business_owner": "",
                "tech_owner": "",
                "eval_pass_rate": "",
                "last_eval_date": "",
            }
        )
        write_skills(fieldnames, rows)
    except Exception as exc:
        shutil.rmtree(dest, ignore_errors=True)
        print(f"创建失败: {exc}")
        return 1
    return 0


def delete_skill(skill_id):
    """Remove skills/<id> and its registry row. Refuses ids that fail the format check."""
    if not ID_RE.fullmatch(skill_id):
        raise ValueError(f"拒绝删除非法 id: {skill_id}")
    folder = SKILLS_DIR / skill_id
    if folder.is_dir():
        shutil.rmtree(folder)
    elif folder.exists():
        raise ValueError(f"不是目录: skills/{skill_id}")
    fieldnames, rows = read_skills()
    kept = [row for row in rows if (row.get("id") or "").strip() != skill_id]
    write_skills(fieldnames, kept)


def _verify_created(skill_id, name, role):
    problems = []
    dest = SKILLS_DIR / skill_id
    if not dest.is_dir():
        return [f"没有目录 skills/{skill_id}"]
    names = sorted(path.name for path in dest.iterdir())
    expected_names = ["CHANGELOG.md", "SKILL.md", "eval-cases.yaml", "knowledge.md"]
    if names != expected_names:
        problems.append("目录内容不对: " + ", ".join(names))
    template_skill = (TEMPLATE_DIR / "SKILL.md").read_text(encoding="utf-8").splitlines()
    actual_skill = (dest / "SKILL.md").read_text(encoding="utf-8").splitlines()
    if len(template_skill) != len(actual_skill):
        problems.append("SKILL.md 行数变了")
    else:
        diffs = [
            (index, before, after)
            for index, (before, after) in enumerate(zip(template_skill, actual_skill))
            if before != after
        ]
        expected = {
            "id: <dept>-<role>-<task>": f"id: {skill_id}",
            "name: <中文名称>": f"name: {name}",
            "role: <给哪个角色用>": f"role: {role}",
        }
        unexpected = [
            (before, after)
            for _index, before, after in diffs
            if before not in expected or expected[before] != after
        ]
        if len(diffs) != 3 or unexpected:
            problems.append("SKILL.md 改动超出 id、name、role")
    if "business_owner: <业务负责人>" not in (dest / "SKILL.md").read_text(encoding="utf-8"):
        problems.append("business_owner 被改掉了")
    if "tech_owner: <技术负责人>" not in (dest / "SKILL.md").read_text(encoding="utf-8"):
        problems.append("tech_owner 被改掉了")
    template_eval = (TEMPLATE_DIR / "eval-cases.yaml").read_text(encoding="utf-8").splitlines()
    actual_eval = (dest / "eval-cases.yaml").read_text(encoding="utf-8").splitlines()
    if len(template_eval) != len(actual_eval):
        problems.append("eval-cases.yaml 行数变了")
    else:
        diffs = [
            (before, after)
            for before, after in zip(template_eval, actual_eval)
            if before != after
        ]
        if diffs != [("skill_id: <dept>-<role>-<task>", f"skill_id: {skill_id}")]:
            problems.append("eval-cases.yaml 改动超出 skill_id")
    fieldnames, rows = read_skills()
    matched = [row for row in rows if (row.get("id") or "").strip() == skill_id]
    if len(matched) != 1:
        problems.append(f"csv 里应有且只有 1 行 {skill_id}")
    else:
        row = matched[0]
        expect = {
            "id": skill_id,
            "name": name,
            "role": role,
            "version": "0.1.0",
            "status": "draft",
            "business_owner": "",
            "tech_owner": "",
            "eval_pass_rate": "",
            "last_eval_date": "",
        }
        for key, value in expect.items():
            if (row.get(key) or "") != value:
                problems.append(f"csv {key} 应为 {value!r}，实际 {row.get(key)!r}")
    return problems


def self_check():
    skill_id = "demo-sample-skill"
    name = "示例技能"
    role = "示例角色"
    message = in_use_message(skill_id)
    if message:
        print(message)
        return 2
    code = create_skill(skill_id, name, role)
    if code != 0:
        return code
    try:
        problems = _verify_created(skill_id, name, role)
        if problems:
            print("self-check 失败: " + "；".join(problems))
            return 1
    finally:
        delete_skill(skill_id)
    leftover = in_use_message(skill_id)
    if leftover:
        print("self-check 失败: 示例没有删干净")
        return 1
    print("self-check ok")
    return 0


def main(argv):
    if argv[1:] == ["--self-check"]:
        return self_check()
    if len(argv) != 4:
        print('用法: python tools/new_skill.py <id> "<中文名>" <role>')
        print("或者: python tools/new_skill.py --self-check")
        return 1
    code = create_skill(argv[1], argv[2], argv[3])
    if code == 0:
        print(f"已创建 skills/{argv[1].strip()}")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
