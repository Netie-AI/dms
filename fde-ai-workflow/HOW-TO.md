# 使用说明

这里只有通用脚手架。真实的公司数据留在公司批准的内部工具里，不要写进这些文件。

## 加一条场景

1. 打开 `registry/scenarios.csv`。
2. 按表头追加一行。
3. 频次填每周次数，单次耗时填分钟，都要大于 0。
4. 可标准化、数据可获得性、出错代价填 1 到 5 的整数。
5. 优先分留空。状态写 `候选`。

## 给场景打分

在本目录执行：

```bash
python tools/score_scenarios.py
```

优先分 = 频次 × 单次耗时 × 可标准化 × 数据可获得性 ÷ 出错代价。

合格的行会写回优先分（保留 4 位小数），并按分数从高到低打印。某一行缺数或超出范围时，打印该场景 ID 和原因，不写分。

## 加一个 skill

```bash
python tools/new_skill.py <id> "<中文名>" <role>
```

`id` 全小写，用连字符分成至少 3 段，例如 `dept-role-task`。

脚本复制 `skills/_template/`，在 `SKILL.md` 里填上 id、名称和角色，在 `eval-cases.yaml` 里填上 skill_id，并往 `registry/skills.csv` 追加一行：版本 `0.1.0`，状态 `draft`。

如果这个 id 已经在表里，或者 `skills/<id>/` 已经存在，脚本会拒绝，不会覆盖。

## 跑评估

先把用例写进 `skills/<id>/eval-cases.yaml`，然后：

```bash
python tools/run_eval.py <id>
```

默认适配器是 `mock`，只用于脚手架自检。

```bash
python tools/run_eval.py <id> --adapter internal
```

`InternalPlatformAdapter` 在这里没有实现。接到公司平台时，只能调用公司批准的内部平台 API。

用例少于 30 条时，脚本会提示还不能进试点。

## 生成周报

```bash
python tools/weekly_report.py
```

文件写到 `reports/weekly/`，名字是当年的 ISO 周，格式 `YYYY-WW.md`。一句话、本周完成、问题和需要的支持、下周计划这几段是 `由我填写`。

## 总检查

```bash
python tools/check_pack.py --self-check
```

通过时打印 `pack check ok`。
