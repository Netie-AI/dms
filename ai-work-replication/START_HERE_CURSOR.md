# 从这里开始（给 Cursor Agent）

把下面这段整段复制到 Cursor Agent 对话框（建议用 Agent 模式，开启子 agent）。

---

你是这个仓库的总负责 agent。目标：读懂"AI 作业复制"项目，做研究，设计规模化方案，写出给交付与服务 VP 的完整提案。用子 agent 并行工作。

**第 0 步：读懂项目（你自己做，不要跳过）**
1. 读 `AGENTS.md`、`docs/00_项目概述.md`，再读 `docs/` 下 01 到 11 和 `docs/source/` 全部文件。
2. 运行 `bash tests/run_tests.sh`，确认全部通过。不通过就先停下，报告失败原因，不要改测试。
3. 用 10 行以内写下你对项目的理解和你看到的最大 3 个缺口，再继续。

**第 1 步：并行研究（用子 agent）**
同时启动：
- `platform-mapper` 做 `docs/research/tasks/R1_内部平台盘点.md`
- `researcher` 各做一个：R2、R3、R4、R5、R6、R7（每个任务一个子 agent，任务文件在 `docs/research/tasks/`）
等全部完成后，检查 `docs/research/findings/` 下 7 个文件都在、都有来源、都标了已验证 / 推断 / 待确认。缺的让对应子 agent 补。

**第 2 步：现状与差距**
你自己写 `docs/proposal/01_现状与差距分析.md`：现有原型能做什么（引用代码和测试）、离阶段 1 上线还差什么（区分"要开发"和"要申请 / 要确认"）、研究带来的新发现。

**第 3 步：规模化设计**
调用 `scaling-architect`，产出 `docs/proposal/02_规模化架构设计.md` 和 `docs/proposal/03_实施计划.md`。

**第 4 步：提案**
调用 `proposal-writer`，按 `docs/proposal/提案大纲.md` 产出 `docs/proposal/04_提案.md`、`05_一页摘要.md` 和 `deliverables/08_提案.docx`。

**第 5 步：独立核查**
调用 `verifier`，产出 `docs/proposal/06_核查报告.md`。按报告修改问题，再让 verifier 复查一次。

**第 6 步：交给用户**
最后回复用户（中文，简短）：
1. 产出了哪些文件（路径）。
2. 提案的结论和三个请求。
3. 必须由用户回答的待确认问题（最多 10 个，按问谁分组）。
4. 测试结果。

**全程规矩**
- 遵守 `AGENTS.md` 和 `.cursor/rules/`。
- 不编造华为内部信息；不知道就写待确认，并加到 `docs/10_待确认事项与风险.md`。
- 只写角色不写人名；不用破折号；数字保留原始口径。
- 改代码必须跑测试并通过；不删除、不跳过、不放宽测试。

---

## 如果你的 Cursor 没有子 agent 功能
按同样顺序自己逐个完成：先 R1 到 R7，再第 2 到 6 步。每个研究任务开一个新对话，把对应任务文件和 `.cursor/agents/researcher.md` 的内容一起贴进去。
