# Cursor 构建提示词（按顺序执行）

目标：搭一个**不含任何公司数据**的通用脚手架，用来管理场景、skill、评估和模式库。之后在公司批准的平台上按同样结构落地。

每步完成后让 Cursor 停下，你检查后再进下一步。

---

## Step 1：仓库结构

```
Create this structure (empty files with headers only, no real data):

registry/
  scenarios.csv        # copy columns from templates/prioritization-matrix.csv
  skills.csv           # id, name, role, version, status, business_owner, tech_owner, eval_pass_rate, last_eval_date
  patterns.csv         # id, name, source_scenarios, reuse_count
skills/
  _template/           # copy of templates/skill/SKILL.md and templates/eval-cases.yaml
work-logic/
  _template.md         # copy of templates/work-logic-template.md
reports/
  weekly/
  pilots/
tools/

Show me the tree. Do not add anything else.
```

## Step 2：场景打分脚本

```
In tools/, write score_scenarios.py using Python stdlib only.
- Read registry/scenarios.csv
- Compute 优先分 = 频次 × 单次耗时 × 可标准化 × 数据可获得性 ÷ 出错代价
- Reject rows with missing or out-of-range values (scores must be 1-5), print which row and why
- Print a sorted table and write the score back to the CSV
- Add 3 fake example rows clearly labelled 示例 to test it
Run it and show output.
```

## Step 3：新建 skill 的脚本

```
In tools/, write new_skill.py (stdlib only).
Usage: python tools/new_skill.py <id> "<中文名>" <role>
- Validate id format: lowercase, hyphen-separated, 3+ parts
- Refuse if id already exists in registry/skills.csv
- Copy skills/_template/ to skills/<id>/, fill id/name/role in the front matter
- Append a row to registry/skills.csv with status=draft
Test with one fake skill, then delete it.
```

## Step 4：评估运行器（平台无关）

```
In tools/, write run_eval.py (stdlib + PyYAML only).
Design:
- An Adapter interface with one method: answer(skill_id, input) -> {"text": str, "sources": [str]}
- A MockAdapter that returns canned answers for testing
- A placeholder InternalPlatformAdapter that raises NotImplementedError with a note:
  "实现时只能调用公司批准的内部平台 API"
- Load skills/<id>/eval-cases.yaml
- For each case: check expected_points appear (simple keyword match for now), must_cite sources present, must_not absent
- Any failed case with severity=critical → overall FAIL regardless of pass rate
- Print pass rate, list failures, and update eval_pass_rate + last_eval_date in registry/skills.csv
- If total cases < 30, print a warning that the skill is not eligible for pilot (docs/08-evaluation.md)
Test with MockAdapter on a fake skill.
```

## Step 5：周报生成

```
In tools/, write weekly_report.py (stdlib only).
- Read registry/*.csv
- Fill templates/weekly-update.md with counts: scenarios by status, skills by status, avg eval pass rate
- Save to reports/weekly/<YYYY-WW>.md
- Leave the free-text sections for me to fill
```

## Step 6：总检查

```
Run every tool once with the example data. Then:
1. List what each tool does in one line
2. Confirm no file contains real company data, internal URLs, or external AI API calls
3. Write a short HOW-TO.md at repo root: how to add a scenario, add a skill, run eval, generate weekly report
```

---

## 落地到公司平台时

脚手架里的结构（场景池、skill 目录、评估集、模式库、周报）照搬到选定的内部平台上。
`InternalPlatformAdapter` 由你在公司批准的环境里实现，不在 Cursor 里写。
