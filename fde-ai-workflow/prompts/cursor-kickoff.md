# Cursor 启动提示词

## 提示词 1：读懂整个包（第一次打开时用）

```
Read README.md and every file in docs/ and templates/ in order.
Then give me, in Chinese:
1. A one-paragraph summary of what this program is.
2. The 7 phases from docs/03-workflow.md as a table: phase, main output, gate.
3. All items marked [待验证] or [TBD], grouped by who can answer them (from docs/11-stakeholders.md).
4. Any contradictions or gaps between the docs.
Do not change any files yet.
```

## 提示词 2：生成我本周的行动清单

```
Based on docs/10-roadmap.md and today's date, list what I should do this week.
For each item: the action, who I need to talk to, which template to use, and the expected output.
Max 5 items. Chinese.
```

## 提示词 3：检查一致性

```
Check all docs for:
- broken references to files that don't exist
- numbers that disagree between docs (thresholds, timelines, sample sizes)
- any place that suggests sending company data to an external AI
Report findings as a table. Fix only after I confirm.
```

## 提示词 4：根据新信息更新文档

```
I learned this today: <粘贴新信息，不含公司机密>
Update the relevant docs. Change [待验证] to [已验证] only where this new info confirms it.
Show me a diff summary before saving.
```
