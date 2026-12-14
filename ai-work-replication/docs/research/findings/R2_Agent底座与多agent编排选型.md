# R2：Agent 底座与多 agent 编排选型

查阅日：2026-12-02。版本和 star 数都是这一天看到的公开页面或 GitHub API，之后会变。

**结论：** 阶段 2 和阶段 3 继续用本仓库 `crew_runner` 的固定顺序、每步人审和频道记录。五个外部框架都不替换这三件事。阶段 3 若要「进程退出后从人审点续跑」，只用 LangGraph 库包一层检查点。openJiuwen 留到阶段 4，和内部平台盘点一起看。AutoGen 不采用。

## 结论

1. 换框架不解决内网模型问题。本仓库已经用环境变量里的 OpenAI 兼容 `/chat/completions`（ADR-03，已验证：`agent_runner.py`）。openJiuwen、LangGraph、CrewAI、AutoGen、Dify 都能把模型地址指到自有端点（已验证，链接见来源）。模型仍由 IT 提供的内网服务决定。
2. 阶段 2 的瓶颈是共享仓库、一台服务器、SQLite 日志和评测集，不是编排器（已验证：`docs/07_规模化路线.md`）。此时引入框架会打破 ADR-07 的本机标准库约束，并让人审语义重做一遍。迁移成本估算：小，只改部署和日志。
3. 现有协作链是内存里的固定循环：任一步失败或人审不通过就停止并写入频道；没有检查点，进程退出后不能从中间恢复（已验证：`crew_runner.py`）。这和 ADR-04、ADR-06 一致。LangGraph 的 `interrupt()` 加 Sqlite 或 Postgres 检查点补的是恢复，不补业务审计。
4. 无公网时机房里能跑的，是依赖事先搬入、运行时只访问内网模型的程序。本仓库符合。LangGraph 库、关闭遥测后的 CrewAI、预置镜像并关掉更新检查的 Dify 社区版、把 `api_base` 指到内网的 openJiuwen SDK，公开文档都提供了这条路。LangGraph 的 Agent Server、CrewAI 的默认遥测、Dify 插件市场，按默认配置都会碰公网。AutoGen 技术上能改 `base_url`，但仓库已归档。
5. openJiuwen 是 Apache-2.0 的开源 SDK，版本仍是 0.1.21，不能从公开资料写成 GTS 智能体平台、机灵或 GDE Claw（无公开资料，待确认）。JiuwenSwarm 的自由组队和 skill 自进化与 ADR-04 冲突。若阶段 4 要试，只评估 agent-core 的 WorkflowAgent 固定图。

官方原文只引一句。AutoGen 仓库首页写明："This project has been archived and is no longer actively maintained by Microsoft."（已验证：[microsoft/autogen](https://github.com/microsoft/autogen)，页面标注归档于 2026-11-20）

## 对比表

评价项都相对本仓库现在的行为：固定顺序、每步 `y/n`、不通过即停、`channels/*.jsonl` 加 `运行日志.csv`。

| 框架 | 官方与版本 | 人审 | 审计日志 | 离线与无公网 | 中文 |
|---|---|---|---|---|---|
| 本仓库 crew_runner | 仓库内 v3 原型。无外部版本号 | 每步可改输出文件，`y` 才交接，`n` 停止并写频道（已验证：代码） | jsonl：时间、发送、接收、类型、300 字摘要、文件、WeLink 成败。另有 CSV 运行日志。无防篡改（已验证：代码，`docs/05`） | 标准库。出站只有配置的模型地址和可选 WeLink CLI（已验证：代码） | 配置、提示词、频道为中文（已验证：仓库） |
| openJiuwen | [agent-core](https://github.com/openJiuwen-ai/agent-core)，[openjiuwen.com](https://openjiuwen.com)。PyPI `openjiuwen` 0.1.21，上传 2026-11-20。GitHub Release 2026-11-23，说明中的 Release Date 为 2026-11-19。Apache-2.0。当日 agent-core 590 star，[jiuwenswarm](https://github.com/openJiuwen-ai/jiuwenswarm) 8521 star，两库当天仍有推送 | README 有 questioner 组件，并写明状态可保存、可中断恢复（已验证：[v0.1.21 README](https://github.com/openJiuwen-ai/agent-core/blob/v0.1.21/README.md)）。能否做成「指定角色 y/n，否决即停」，公开示例没有演示（待确认） | README 写了全链路可观测。检查点可外接存储。2026-11-20 的 [issue #2849](https://github.com/openJiuwen-ai/agent-core/issues/2849) 仍开放：核心目录没有官方 Redis/Postgres 后端（已验证） | SDK 用 `api_base`，不自带模型（已验证：README 示例）。JiuwenSwarm 文档写支持本地模型和 OpenAI 兼容接口，且 `api_base` 不要自带 `/chat/completions`（已验证：[FAQ](https://github.com/openJiuwen-ai/jiuwenswarm/blob/develop/docs/en/FAQ.md)）。默认是否还有别的外连（待确认） | README 有中文版链接。文档站为中文（已验证：[openjiuwen.com/docs-page](https://openjiuwen.com/docs-page)） |
| LangGraph | [仓库](https://github.com/langchain-ai/langgraph)，[文档](https://docs.langchain.com/oss/python/langgraph/overview)。`langgraph` 1.2.25，发布于 2026-12-01。MIT。当日 45717 star | `interrupt()` 把图暂停并写入检查点，再用 `Command` 恢复。载荷可以是任意可序列化值（已验证：[Interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)）。审核人身份要自己写入状态（推断：文档只保证状态恢复） | 每步检查点可回放。Sqlite 适合轻量部署，Postgres 为生产实现（已验证：[Checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers)）。这是状态快照，不是「谁批准了哪一稿」 | 库本身不要求云账号。`langgraph up` 的本地测试要 LangSmith API key，生产自托管 Agent Server 要企业许可证（已验证：[CLI](https://docs.langchain.com/langsmith/cli)，[自托管说明](https://docs.langchain.com/langsmith/deploy-to-self-hosted-overview)） | 本轮看到的官方文档是英文。未找到官方中文产品界面。提示词可以用中文（推断：它是库，语言取决于模型和提示词） |
| CrewAI | [仓库](https://github.com/crewAIInc/crewAI)，[文档](https://docs.crewai.com)。1.15.47，发布于 2026-11-30。MIT。当日 61440 star | Flow 的 `@human_feedback` 可暂停等人输入。`emit` 会把自由文本交给模型归类。1.15.46 起，完全匹配的选项可以跳过归类（已验证：[Human Feedback](https://docs.crewai.com/v1.15.32/en/learn/human-feedback-in-flows)，[1.15.46 说明](https://github.com/crewAIInc/crewAI/releases/tag/1.15.46)） | 内置 tracing 上传到 CrewAI AMP（`app.crewai.com`），文档写明 trace 可含提示词、输入和输出。另有匿名遥测，默认开启，可用 `CREWAI_DISABLE_TELEMETRY=true` 关闭（已验证：[Tracing](https://docs.crewai.com/edge/en/observability/tracing)，[Telemetry](https://docs.crewai.com/v1.15.44/en/telemetry)） | `custom_openai=True` 加 `base_url` 可接 vLLM 一类端点。不设 `base_url` 会直接报错，避免误打公网 OpenAI（已验证：[去掉 LiteLLM 的说明](https://docs.crewai.com/v1.15.6/en/learn/litellm-removal-guide)）。关遥测后断网会不会卡住（待确认） | 本轮看到的官方文档是英文。未找到官方中文界面 |
| AutoGen | [仓库](https://github.com/microsoft/autogen)，[文档](https://microsoft.github.io/autogen/stable/)。Python `0.7.5`，发布于 2025-09-30。仓库 2026-11-20 归档，最后代码推送 2026-11-12，且是文档。当日 star 61966，许可证字段为 CC-BY-4.0 | `UserProxyAgent` 可插入轮询小组。官方说明这种阻塞式人审会把团队留在不能保存、不能恢复的状态（已验证：[Human-in-the-Loop](https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/tutorial/human-in-the-loop.html)） | 文档示范的是控制台流。没有与频道 jsonl 对等的业务审计（推断：人审页和迁移指南都没给出持久审计记录） | `OpenAIChatCompletionClient` 可设 `base_url`。官方写明非 OpenAI 接口未保证兼容（已验证：[迁移指南](https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/migration-guide.html)） | 本轮看到的文档是英文 |
| Dify 社区版私有部署 | [仓库](https://github.com/langgenius/dify)，[文档](https://docs.dify.ai)。社区版 1.20.0，发布于 2026-11-18。修改版 Apache-2.0。当日 162294 star | Human Input 节点暂停流程，收件人填表或点预置按钮。第一个回复生效。网页应用里发起人可在页面上直接看到表单（已验证：[Human Input](https://docs.dify.ai/en/self-host/use-dify/nodes/human-input)）。1.20.0 的新版默认可发到邮件，以及 Slack、飞书/Lark、Teams、钉钉、企业微信（已验证：[Release](https://github.com/langgenius/dify/releases/tag/1.20.0)）。名单里没有 WeLink | 工作流运行日志含输入、输出、节点轨迹、token 和耗时。默认一直保留，可用环境变量按天清理（已验证：[Logs](https://docs.dify.ai/en/self-host/use-dify/monitor/logs)）。防篡改并送 SIEM 写在企业版介绍里（已验证：[企业版页面](https://dify.ai/dify-enterprise)），社区版没有这条 | Docker Compose 自托管。`CHECK_UPDATE_URL` 置空可关掉版本检查（已验证：[环境变量](https://docs.dify.ai/zh/self-host/deploy/configuration/environments)）。完整断网步骤在企业版离线文档，并要求处理 marketplace 和私有镜像（已验证：[离线部署](https://enterprise-docs.dify.ai/zh/3.12.x/deploy/advanced-configuration/offline-deployment)）。社区版插件守护进程是否仍访问公网（待确认） | 官方中文文档和中文界面文案（已验证：[中文文档](https://docs.dify.ai/zh)，[兼容供应商 yaml](https://github.com/langgenius/dify-official-plugins/blob/main/models/openai_api_compatible/provider/openai_api_compatible.yaml)） |

| 框架 | 比固定顺序协作链多出来的 | 代价 | 迁移成本 |
|---|---|---|---|
| 本仓库 | 基线。调度员只在 hub 选已登记的名字，链内不派活（已验证：`hub.py`，ADR-04、ADR-05） | 无崩溃恢复，无 RBAC，日志是文件。阶段 3 路线图本来就要补 HTTP、队列和权限 | 阶段 2 估算：小。阶段 3 只服务化、不换编排，估算：中 |
| openJiuwen | WorkflowAgent 按预定图执行。另有 ReAct、并行图、提示词自动优化。JiuwenSwarm 还能由 Leader 动态组队，并做 skill 自进化（已验证：agent-core README，[jiuwenswarm README](https://github.com/openJiuwen-ai/jiuwenswarm)） | Python 3.11 且低于 3.14。依赖含 openai、anthropic、dashscope、transformers、sqlalchemy 等（已验证：[PyPI 0.1.21](https://pypi.org/project/openjiuwen/0.1.21/)）。示例仍引用 `legacy` 路径。0.1.x，检查点分布式后端未完成。社区架构图里的 agent-gateway 标注 Opening Soon（已验证：[community](https://github.com/openJiuwen-ai/community)） | 估算：高。skill 和 crew JSON 要重写成组件图。阶段 4 再评估 |
| LangGraph | 固定图也可以表达现在的三步链。多出来的是检查点、条件边、并行和故障后续跑 | 依赖 langchain-core、langgraph-checkpoint 等，不是标准库（已验证：[PyPI](https://pypi.org/project/langgraph/)）。Agent Server 是另一条产品线，要许可证 | 只包检查点，估算：中。改用 Agent Server，估算：高，且内网许可证待确认 |
| CrewAI | `Process.sequential` 默认按任务列表顺序执行（已验证：[Sequential](https://docs.crewai.com/edge/en/learn/sequential-process)）。Flow 可分支。层次流程会加一个经理 agent 派活 | 默认遥测会收集工具名和 agent 角色。tracing 默认往公网送。`emit` 人审可能把「通过/停止」交给模型解释 | 估算：高。要重写 agent、skill、人审和失败可见性，并逐项关掉外连 |
| AutoGen | 轮询或选择器小组。选择器由模型决定下一个发言者，和 ADR-04 冲突（推断：对照官方小组类型和 ADR-04） | 无安全更新。官方让新用户改用 Microsoft Agent Framework。该后继项目的 PyPI 包 `agent-framework` 1.26.1 与 1.26.2 在 2026-11-17 被未授权上传，含窃取凭据的代码，后被删除。博客要求钉住 1.26.0（已验证：[博客](https://devblogs.microsoft.com/agent-framework/microsoft-agent-framework-repository-update/)）。页面写仓库于 2027-11-30 重新公开，与查阅日矛盾，该日期不采用（待确认） | 估算：不做。没有可接受的迁移 |
| Dify | 可视化编排、表单人审、按应用查询的运行日志、现成账号体系。模型用 OpenAI-API-compatible 插件，地址写到 `/v1`（已验证：供应商 yaml） | 官方最低配置 CPU 不少于 2 核、内存不少于 4 GiB，实际还要数据库、Redis、向量库和沙箱（已验证：[中文安装说明](https://github.com/langgenius/dify/blob/1.20.0/docs/zh-CN/README.md)，[Compose](https://docs.dify.ai/en/self-host/deploy/quick-start/docker-compose)）。许可证把一个 workspace 定义为一个 tenant，未经书面授权不得用源码运营多租户（已验证：[1.20.0 LICENSE](https://github.com/langgenius/dify/blob/1.20.0/LICENSE)）。WeLink 要自建 | 估算：高。流程要在画布上重建。阶段 4 多代表处前要先问法务 |

## 和现有设计对照

**建议保留**

- ADR-03。模型继续走 OpenAI 兼容接口。上面五个框架都接得上，不需要改 agent 逻辑。
- ADR-04 的决定。链内保持固定顺序和每步人审。LangGraph 条件边、CrewAI 层次流程、AutoGen 选择器、JiuwenSwarm 动态组队，都不能当成阶段 2 或阶段 3 的默认运行方式。
- ADR-05、ADR-06。调度员给出的名字必须在清单里。失败、人审不通过、WeLink 发送失败继续写入频道。框架 trace 不能代替这条记录。
- ADR-07 的决定。本机上的 hub、agent 运行器、协作链、知识库连接器、活动记录器继续只用标准库。
- 频道记录作为审计正本。它记的是角色之间的交接和人审结论。框架日志往往含完整提示词和输出，范围更大，按 `docs/08` 要单独约束保留期限。

**建议修改**

- ADR-07 只补充「重新考虑」条件，不改决定。条件写成：阶段 3 的共享服务器若需要进程退出后从人审点继续，允许只在该服务器进程增加检查点库。这个库不进入本机采集组件。真要加依赖时另写一条 ADR，不在实现时悄悄放宽。
- 不修改 ADR-04 的决定。公开资料没有证明动态派活比固定顺序更适合交付交接。ADR-04 原有的重新考虑条件（足够的运行日志和评测）仍然有效。

**建议新增**

- 建议新增 ADR-09，由后续提案写入 `docs/11_决策记录.md`，本次不改该文件。内容：阶段 2 和阶段 3 的编排底座保持自研。外部框架不得替换人审和频道记录。openJiuwen 与路线图里的公司平台是否为同一套可申请的服务，在 R1 有结论前不作阶段 3 底座。阶段 4 若试 openJiuwen，只试 WorkflowAgent 固定图，并关闭自进化和自由组队。
- 建议在治理说明里加一条使用约束：启用任何框架 trace 之前，先规定保留天数和谁能看。审计导出仍以频道字段为准（时间、发送、接收、类型、摘要、文件、发送成败）。

## 推荐

阶段 2 用现有仓库。hub 放在一台共享服务器上，`LLM_BASE_URL` 指向内网兼容接口，运行日志改为 SQLite。不安装 LangGraph、CrewAI、AutoGen、Dify 或 openJiuwen。迁移成本估算：小。动的是部署、日志存放和评测，编排循环不动。

阶段 3 把 hub 做成 HTTP 服务，加上队列、按角色的调用权限和可查询的频道记录。人审从命令行改为待办，通过和停止的含义不变。只有当日志显示进程中断造成返工时，才用 LangGraph 的 `SqliteSaver` 或 `PostgresSaver` 把现有 crew JSON 编成固定图。关闭 LangSmith。不部署 Agent Server。迁移成本估算：服务化中等。加检查点也是中等。换成 Dify、CrewAI 或 openJiuwen 为高，不放在阶段 3。

阶段 4 再选底座。候选是公司内部已有平台（R1，公开资料不足）和 openJiuwen 的 WorkflowAgent。Dify 只在法务确认 workspace 数量不触发多租户条款、并且接受自建 WeLink 回推时作为界面候选。AutoGen 及其迁移指引指向的 Agent Framework 不进入候选。后者在 2026-11-25 的官方博客中仍要求钉住 1.26.0，并说明 1.26.1 和 1.26.2 曾携带窃取凭据的代码。

无公网内网能运行的排序，依据是「安装包可预先搬入，运行时不必访问公网」：

1. 本仓库。已经满足，只要模型地址在内网。
2. LangGraph 库加本地检查点。不要 `langgraph up`。
3. openJiuwen SDK。先用离线包安装，并在断网环境确认没有默认外连。适合作为阶段 4 试验，不适合阶段 2。
4. CrewAI。必须关闭遥测和 AMP tracing，并设置 `custom_openai` 与内网 `base_url`。
5. Dify 社区版。镜像预先导入，更新检查关闭。插件和 marketplace 按企业版离线文档处理，社区版是否够用待确认。

AutoGen 能把 `base_url` 指到内网，但没有后续安全修复，不放入这个排序的可运行建议。

## 迁移步骤

阶段 2，保持编排器。

1. 把现有 `agents/`、`crews/`、`skills/` 放到内部 Git，合并前评审。运行时仍是现在的 Python 入口。
2. 一台服务器运行 hub。模型只配置内网 OpenAI 兼容地址，不在服务器上安装上述五个框架。
3. 运行日志从 CSV 改为 SQLite。列保持：时间、agent、使用人、skill、输入、模型、秒数、状态。失败原因继续写在状态里。
4. 频道继续记录任务、结果、审核、停止。WeLink 发送失败只记入该条消息，不改成静默成功。
5. 在用 skill 各加 10 到 20 条评测。断言输出文本、返回内容，以及人审不通过时链是否停止。

阶段 3，服务化，编排语义不动。

1. hub 提供 HTTP，长任务进队列，结果回推 WeLink。人审改为待办。待办的结论只有通过或停止。
2. 频道改到可查询存储。字段与现在的 jsonl 相同，供审计导出。
3. 按角色限制可调用的 agent 和数据源。调度员返回的名字不在清单中则拒绝。
4. 确认存在「进程中断后必须从人审点继续」的运行记录后，再引入 LangGraph 检查点。图由 crew JSON 生成，边是固定的。不配置 LangSmith，不使用 Agent Server。
5. 此阶段不把 crew 迁到 Dify 画布、CrewAI Flow、AutoGen 小组或 openJiuwen。阶段 4 的比较项写入 ADR-09 建议，等 R1 结论。

## 待确认

| 事项 | 问谁 | 影响 |
|---|---|---|
| openJiuwen 与路线图中的 GTS 智能体平台、机灵、GDE Claw 是否为同一套可申请的内网服务 | R1 要问的平台负责人 | 决定阶段 4 是申请内部平台，还是自行部署开源 SDK。公开资料没有这层对应 |
| 内网离线源是否已有这些 PyPI 包和 Dify 镜像。openJiuwen 运行时除 `api_base` 外是否还有默认外连 | IT / 平台 | 决定无公网机房能不能装。不能从框架文档推断公司镜像策略 |
| questioner 或 WorkflowAgent 能否强制「指定角色审核，否决则后续步骤不执行」 | 若阶段 4 做 openJiuwen 试验再测 | README 只证明有中断恢复，没有证明审核语义与现在的频道一致 |
| 一个部门使用多个 Dify workspace，是否落入 1.20.0 许可证的多租户限制 | 法务 | 阶段 4 多代表处前必须确认。社区版许可证把一个 workspace 定义为一个 tenant |
| CrewAI 在遥测和 tracing 都关闭后，DNS 失败会不会拖住流程 | 只有阶段 4 仍把 CrewAI 留在候选清单时再测 | 官方写了关闭方法，没写断网时的阻塞行为 |
| Microsoft 博客中「仓库于 2027-11-30 重新公开」是否为笔误 | 不需要追问，除非有人提议跟随 AutoGen 迁移指南 | 该日期晚于查阅日。不影响「不采用 AutoGen」的结论 |

本次只写本文件，没有改 `docs/10_待确认事项与风险.md`。上表第 1、2、4 项建议由提案作者补进该清单。

## 来源

查阅日均为 2026-12-02。本仓库依据：`src/agent_platform/crew_runner.py`、`hub.py`、`agent_runner.py`，以及 `docs/05_系统架构.md`、`docs/07_规模化路线.md`、`docs/08_治理安全与合规.md`、`docs/11_决策记录.md`。

外部依据按框架列出。star 数来自当日 GitHub API。

- openJiuwen：[agent-core](https://github.com/openJiuwen-ai/agent-core)，[v0.1.21 README](https://github.com/openJiuwen-ai/agent-core/blob/v0.1.21/README.md)，[Releases](https://github.com/openJiuwen-ai/agent-core/releases)，[PyPI 0.1.21](https://pypi.org/project/openjiuwen/0.1.21/)，[issue #2849](https://github.com/openJiuwen-ai/agent-core/issues/2849)，[community](https://github.com/openJiuwen-ai/community)，[jiuwenswarm](https://github.com/openJiuwen-ai/jiuwenswarm)，[FAQ](https://github.com/openJiuwen-ai/jiuwenswarm/blob/develop/docs/en/FAQ.md)，[文档站](https://openjiuwen.com/docs-page)
- LangGraph：[1.2.25 release](https://github.com/langchain-ai/langgraph/releases)，[概述](https://docs.langchain.com/oss/python/langgraph/overview)，[Interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)，[Checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers)，[CLI](https://docs.langchain.com/langsmith/cli)，[自托管](https://docs.langchain.com/langsmith/deploy-to-self-hosted-overview)，[LICENSE](https://github.com/langchain-ai/langgraph/blob/main/LICENSE)
- CrewAI：[1.15.47 release](https://github.com/crewAIInc/crewAI/releases/tag/1.15.47)，[1.15.46](https://github.com/crewAIInc/crewAI/releases/tag/1.15.46)，[Sequential](https://docs.crewai.com/edge/en/learn/sequential-process)，[Human Feedback](https://docs.crewai.com/v1.15.32/en/learn/human-feedback-in-flows)，[Telemetry](https://docs.crewai.com/v1.15.44/en/telemetry)，[Tracing](https://docs.crewai.com/edge/en/observability/tracing)，[custom OpenAI](https://docs.crewai.com/v1.15.6/en/learn/litellm-removal-guide)
- AutoGen：[仓库](https://github.com/microsoft/autogen)，[python-v0.7.5](https://github.com/microsoft/autogen/releases)，[人审](https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/tutorial/human-in-the-loop.html)，[迁移指南](https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/migration-guide.html)。后继项目仅作风险说明：[Agent Framework 仓库更新](https://devblogs.microsoft.com/agent-framework/microsoft-agent-framework-repository-update/)
- Dify：[1.20.0](https://github.com/langgenius/dify/releases/tag/1.20.0)，[LICENSE](https://github.com/langgenius/dify/blob/1.20.0/LICENSE)，[Compose](https://docs.dify.ai/en/self-host/deploy/quick-start/docker-compose)，[Human Input](https://docs.dify.ai/en/self-host/use-dify/nodes/human-input)，[Logs](https://docs.dify.ai/en/self-host/use-dify/monitor/logs)，[环境变量](https://docs.dify.ai/zh/self-host/deploy/configuration/environments)，[中文安装说明](https://github.com/langgenius/dify/blob/1.20.0/docs/zh-CN/README.md)，[企业版离线部署](https://enterprise-docs.dify.ai/zh/3.12.x/deploy/advanced-configuration/offline-deployment)，[企业版介绍](https://dify.ai/dify-enterprise)
