# FDE AI 作业平台：全流程文档包

新加坡代表处 AI 作业复制计划。目标：把各角色的真实作业逻辑，变成可复用的 skill 和智能体，跑在公司内部平台上，从 1 个场景逐步扩展到全 APAC。

Owner：余建宏 (Oo Jian Hong), AI & FAE
状态：v0.1 草案，2026-12-02

## 一句话

懂业务的人 + AI 能力 = FDE。先把业务上下文沉淀下来，再在内部平台上做智能体。模型可以换，沉淀下来的上下文、skill 和模式库才是资产。

## 怎么读这个包

| 顺序 | 文件 | 解决什么问题 |
|---|---|---|
| 1 | `docs/00-overview.md` | 为什么做、做什么、不做什么 |
| 2 | `docs/01-principles.md` | 红线：信息安全、IP、模型无关 |
| 3 | `docs/03-workflow.md` | **核心**：Phase 0 到 6 的完整流程和每步的过关标准 |
| 4 | `docs/06-architecture.md` | 平台分层和数据流 |
| 5 | `docs/09-scaling.md` | 从 1 个场景扩到 APAC 的方法 |
| 6 | `docs/10-roadmap.md` | 90 天计划 |

其他：
- `docs/02-operating-model.md` 角色分工和节奏
- `docs/04-discovery-playbook.md` 头脑风暴会议、访谈、作业记录
- `docs/05-platform-selection.md` 内部 AI 平台选型打分方法
- `docs/07-skill-and-agent-spec.md` skill 和智能体规范
- `docs/08-evaluation.md` 评估和指标
- `docs/11-stakeholders.md` 关键干系人
- `docs/12-risks.md` 风险登记
- `templates/` 所有可直接复制使用的模板
- `prompts/` 给 Cursor 用的启动提示词
- `.cursor/rules/project.mdc` Cursor 的项目规则（自动加载）

## 用 Cursor 打开

1. 解压，用 Cursor 打开整个文件夹
2. Cursor 会自动加载 `.cursor/rules/project.mdc`
3. 打开 `prompts/cursor-kickoff.md`，把第一段提示词粘进 Cursor Chat
4. 按 `prompts/cursor-build-prompts.md` 的顺序一步步推进

> 注意：本包只含方法和模板，不含任何华为内部数据。往里填真实业务数据和代码时，必须在公司批准的工具和环境里做。见 `docs/01-principles.md`。

## 状态标记约定

文档里用这三个标记区分事实和假设：
- `[已验证]` 已确认的事实
- `[待验证]` 合理假设，需要找人或实测确认
- `[TBD]` 还没决定
