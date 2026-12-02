# 一致性

对照 `README.md`、`docs/`、`templates/`、`prompts/`. 只记文件之间对不上的地方, 或文件没写清的缺口.

1. 不选哪边为准.
2. 不改源文档, 也不改任何 `[待验证]` 或 `[TBD]`.
3. 每组最多 5 行.

## 周次

| 主题 | 文件 A 怎么写 | 文件 B 怎么写 | 要问什么 | 谁来定 |
|---|---|---|---|---|
| 发现从第几周开始 | `docs/03-workflow.md`: Phase 0 是第 1-2 周, Phase 1 是第 2-4 周 | `docs/10-roadmap.md`: 第 1-2 周是对齐与取经, 发现放在第 3-4 周 | 第 2 周算取经还是发现 | 张清涛（清涛总）定对外节奏. FDE 再改文档 |
| 筛选和选型落在哪一周 | `docs/03-workflow.md`: Phase 2 是第 4 周. Phase 3 是第 3-5 周, 并写明可与 Phase 2 并行 | `docs/10-roadmap.md`: 第 3-4 周开始平台实测, 第 5 周才选定场景和底座 | 首个场景选定在第 4 周还是第 5 周 | 张清涛（清涛总）定节奏. FDE 再改文档 |
| Skill 开发的周次 | `docs/03-workflow.md`: Phase 4 是第 5-7 周 | `docs/10-roadmap.md`: 首个 Skill 开发是第 6-8 周 | 开发从第 5 周还是第 6 周开始 | 张清涛（清涛总）定节奏. FDE 再改文档 |
| 试点和推广的周次 | `docs/03-workflow.md`: Phase 5 是第 7-10 周, Phase 6 从第 10 周起 | `docs/10-roadmap.md`: 试点是第 9-12 周. 没有单独的 Phase 6 周次. ROI 报告写在第 12 周 | 试点结束是第 10 周还是第 12 周 | 张清涛（清涛总）定节奏. FDE 再改文档 |
| 第 1 个场景要多久 | `docs/09-scaling.md`: 第 1 个场景 6-8 周, 之后同类 2-3 周 | `docs/03-workflow.md` 的 Phase 4 是日历第 5-7 周. `docs/10-roadmap.md` 的首个 skill 是日历第 6-8 周. 这两段都是 3 个周次, 不是一段 6-8 周的时长 | 6-8 周是整段场景耗时, 还是日历上的第 6 到第 8 周 | FDE 先写清口径. 若改 90 天对外说法, 由张清涛（清涛总）定 |

## 启动日

| 主题 | 文件 A 怎么写 | 文件 B 怎么写 | 要问什么 | 谁来定 |
|---|---|---|---|---|
| 2026-12-08 是不是周一 | `docs/10-roadmap.md`: 起始日期 2026-12-08 (周一), 标记仍是 `[TBD：按实际启动调整]` | 没有第二份文档写星期. 公历 2026-12-02 是周三, 2026-12-08 是周二. 当周周一是 2026-12-07 | 括号里的周一是写错了, 还是启动日要改. 未定前保持 `[TBD]` | 张清涛（清涛总）确认日期. FDE 只按确认结果改字 |

## 扩展条件

| 主题 | 文件 A 怎么写 | 文件 B 怎么写 | 要问什么 | 谁来定 |
|---|---|---|---|---|
| 90 天是否扩到 3 个角色 | `docs/00-overview.md` 90 天: 扩到 3 个角色, 形成 skill 库和模式库 | `docs/09-scaling.md` 的路径是先 1 个角色做深, 再同角色扩到 APAC, 最后才扩角色. L3 进入条件是 L2 稳定 1 个月, 且有使用指南. L4 (3-5 个角色) 的表格原文只写: 每个新角色有业务专家和作业逻辑 | 90 天的 3 个角色, 是否必须先做完 L3. L4 表格没有写 L3 已完成 | 张清涛（清涛总）. FDE 不选哪句为准 |
| 试点期间开第 2、3 个场景 | `docs/10-roadmap.md` 第 9-12 周: 试点的同时, 第 2、3 个场景开始开发, 并写复用模式. ROI 报告在第 12 周. `templates/00-implementation-master.md` 组织一节写: 可以准备资料和模式卡, 不能在 L1 Gate 通过前对用户推广. 该冲突仍标 `[待验证]` | `docs/03-workflow.md`: 没过 Gate 不进下一阶段. Phase 5 写的是全部满足才推广. 下一个场景在 Phase 6 回到 Phase 2. `docs/09-scaling.md`: L2 要 L1 周活 >= 60%, 且有 ROI 数据 | 试点 Gate 未过时, 能否开发第 2、3 个场景. 开发是不是"推广" | 张清涛（清涛总）定是否破例. FDE 不先改 Gate |
| 第 12 周是否进入 L3 | `docs/10-roadmap.md`: 第 12 周向张清涛（清涛总）汇报, 决定是否进入 L2 或 L3 | `docs/09-scaling.md`: L2 要周活 >= 60% 和 ROI. L3 要 L2 稳定 1 个月, 且有使用指南 | 第 12 周若 L2 刚具备入口, 能否同时决定进入 L3 | 张清涛（清涛总） |
| Gate 与重叠周次 | `docs/03-workflow.md` 开头: 没过 Gate 不进下一阶段. 写明可以并行的只有 Phase 2 和 Phase 3 | 同一文件: 第 2 周是 Phase 0 和 Phase 1. 第 3 周是 Phase 1 和 Phase 3. 第 4 周同时有 Phase 1、Phase 2、Phase 3. 第 5 周是 Phase 3 和 Phase 4. 第 7 周和第 10 周分别是 Phase 4/5、Phase 5/6 | 重叠的那一周, 上一阶段的 Gate 是否必须先关闭 | FDE 写清规则. 不在确认前改周次 |
| 30 / 60 / 90 天和第几周 | `docs/00-overview.md`: 30 天要选定 1 个角色和 1 个场景, 跑通第一个 skill, 并完成选型. 60 天要第一个场景进入试点并有量化数据. 90 天要扩到 3 个角色 | `docs/03-workflow.md` 的 Skill 从第 5 周开始. `docs/10-roadmap.md` 的选型在第 5 周, Skill 从第 6 周开始. 两份文件都没有写 30 天、60 天、90 天各等于第几周 | 30 天的"跑通"指哪个 Gate. 60 天的量化数据是试点中途的数, 还是试点结束的 ROI | 张清涛（清涛总）定目标. FDE 补对照, 不自行换算成已定周次 |

## 打分和指标

| 主题 | 文件 A 怎么写 | 文件 B 怎么写 | 要问什么 | 谁来定 |
|---|---|---|---|---|
| 频次和单次耗时不是 1-5 分 | `docs/03-workflow.md` 和 `templates/scenario-card.md`: 频次是每周几次, 单次耗时是分钟. 只有可标准化、数据可获得性、出错代价是 1-5. 优先分 = 频次 * 单次耗时 * 可标准化 * 数据可获得性 / 出错代价. `templates/prioritization-matrix.csv` 的示例是频次 3、分钟 120, 后三列才是 4、4、2. `templates/00-implementation-master.md` 也写频次和耗时不是 1-5 | `prompts/cursor-build-prompts.md` Step 2: 缺值或超出范围就拒绝, 括号里写 scores must be 1-5. 没有写明频次和分钟可以大于 5 | 1-5 只检查哪三列. 分钟 120 这样的原始数是否允许 | FDE. 这里不把频次和分钟叫成 1-5 分 |
| 打分表缺平台列 | `docs/05-platform-selection.md` 列出 9 个候选, 并要求用打分表 | `templates/platform-scorecard.csv` 只有 6 列平台: GDE Claw, 智能体创建平台, 员工助手, 服务智能体, 机灵平台, openJiuwen. 没有 weiknow, 3MS 知识库, 华为云码道 / CodeArts | 缺的三列是补上, 还是这三家不进打分表 | FDE. 不在这里写这三家能做什么 |
| 合规项是不是 1-5 分 | `docs/05-platform-selection.md` 开头写每项 1-5 分, 再乘权重 | 同一文件的表: 信息安全合规是"必须通过", 不通过就淘汰. `templates/platform-scorecard.csv` 写填通过或不通过 | 加权分里包不包括合规项 | FDE |
| 试点报告里的 ROI 用哪句 | `docs/03-workflow.md` 和 `docs/10-roadmap.md` 要求试点报告含量化 ROI. `docs/08-evaluation.md` 的指标是周活、单次节省时间、月节省工时、采纳率、错误率、推荐意愿, 没有 ROI 公式 | `docs/09-scaling.md`: ROI = 节省工时价值 / 平台资源成本. 同段写平台消耗 `[待验证：平台是否提供]` | 汇报用的 ROI 是哪一个定义. 平台若没有消耗数据, 报告写什么 | 张清涛（清涛总）定汇报口径. 平台接口人回答有没有消耗数据. 消耗仍保持 `[待验证]` |
| 部分通过和 85% 怎么算 | `docs/08-evaluation.md`: 每条是通过、部分通过或失败. 通过率 = 通过数 / 总数. 没写部分通过算不算. 进试点建议 >= 85%, 业务专家可调整 | `templates/00-implementation-master.md` 把"部分通过算不算"标成 [待验证]. 脚本只做通过或失败: 要点、引用、禁止项少一项即失败. `templates/eval-cases.yaml` 的 pass_threshold 是 0.85, 没有部分通过这一档 | 部分通过要不要计入通过率. 阈值调整是双向, 还是只能调高 | 业务专家按 docs 可以调整. 未写入 docs 之前, 部分通过的算法保持 [待验证] |

## skill 规范

| 主题 | 文件 A 怎么写 | 文件 B 怎么写 | 要问什么 | 谁来定 |
|---|---|---|---|---|
| skill id 有几段 | `docs/07-skill-and-agent-spec.md`: id 写成 `<部门>-<角色>-<作业>`, 例子是 `ds-fae-site-survey-report`. 按字段是 3 段. 按连字符切开是 5 段: ds, fae, site, survey, report. `templates/skill/SKILL.md` 和 `templates/eval-cases.yaml` 的占位是 `<dept>-<role>-<task>` | `prompts/cursor-build-prompts.md` Step 3: lowercase, hyphen-separated, 3+ parts. `templates/00-implementation-master.md` 写这个例子多于 3 段, 也合法 | 作业名内部的连字符算不算额外的段. 校验是至少 3 段, 还是必须能分成部门、角色、作业 | FDE |
| skill 目录和模板不一致 | `docs/07-skill-and-agent-spec.md` 的目录有 `SKILL.md`, `knowledge.md`, `eval-cases.yaml`, `CHANGELOG.md`. 模板句只指向两个已有文件 | `templates/skill/` 里只有 `SKILL.md`. 评估用例模板在 `templates/eval-cases.yaml`. `templates/` 下没有 `knowledge.md` 和 `CHANGELOG.md` | 模板目录要不要补这两个空文件. 这不是断链, 规范没有写成 `templates/skill/knowledge.md` | FDE |
| skill 定义是否包含负责人 | `docs/00-overview.md`: skill 是指令 + 知识 + 工具调用 + 评估用例 | `docs/06-architecture.md` 多了负责人. `docs/07-skill-and-agent-spec.md` 要求业务 owner 和技术 owner | 负责人是不是定义里的必填部分 | FDE |

## 角色和记录

| 主题 | 文件 A 怎么写 | 文件 B 怎么写 | 要问什么 | 谁来定 |
|---|---|---|---|---|
| IP 找谁确认 | `docs/01-principles.md` 和 `docs/12-risks.md`: 要复用个人成果时, 先找 HR 或法务确认 IP | `docs/11-stakeholders.md`: HRBP 能做 IP 确认, 状态是待联系 `[TBD]`. 干系人表里没有法务 | IP 确认找 HRBP、HR, 还是还要法务 | HRBP 说明路径. 不把 `[TBD]` 改成已联系 |
| 每日记录写 1 分钟还是 1-2 分钟 | `docs/02-operating-model.md`: 每天 1 分钟表单 | `docs/04-discovery-playbook.md`: 每天下班前 1-2 分钟. `templates/00-implementation-master.md` 第 167 和 332 行也写 1-2 分钟. `docs/03-workflow.md` 只写每天记, 持续 1-2 周, 没有写分钟数 | 对外口径用 1 分钟还是 1-2 分钟 | FDE 统一说法. 若由 HRBP 推动, 用统一后的说法 |
| Phase 1 要收几个角色 | `docs/03-workflow.md` Phase 1 的 Gate: 至少 3 个角色有完整作业逻辑 | `docs/00-overview.md` 30 天: 选定 1 个角色. `docs/09-scaling.md` 从 1 个角色做起, L1 是 1 个场景、1 个角色 | 这三处的"角色数"不是同一件事. Phase 1 的 3 个角色是不是硬 Gate, 还是发现目标 | 张清涛（清涛总）定 Gate. 业务专家提供作业逻辑 |
| 录屏是删除还是保留 | `docs/04-discovery-playbook.md`: 提炼成步骤后删除原视频, 同一句是 `[TBD：存储位置和保留期找信息安全确认]` | `docs/12-risks.md` R7: 提炼后删除. `docs/01-principles.md` 要求事先说明保存多久. `templates/00-implementation-master.md` 第 168 行只把存储位置标成 `[TBD]` | 保留期和"提炼后删除"以哪句为准, 文件存在哪里 | 信息安全接口人. 文档已点名, 标记保持 `[TBD]` |

## 实施总模板

| 主题 | 文件 A 怎么写 | 文件 B 怎么写 | 要问什么 | 谁来定 |
|---|---|---|---|---|
| Phase 6 有没有 Gate | `docs/03-workflow.md` 的 Phase 6 没有单独的 Gate | `templates/00-implementation-master.md` 第 6 节写明这三条不是 docs 的 Gate: 有模式卡; 按 L1 到 L5 不跳级; L1 Gate 通过前不对用户推广 | 要不要把这三条补成 Phase 6 的 Gate | 张清涛（清涛总）定推广. 未写入 `docs/03` 之前, 不把模板检查叫 Gate |
| 90 天的 3 个角色和 L4 原文 | `docs/09-scaling.md` 的图是 L1 到 L5. L3 进入条件是 L2 稳定 1 个月且有使用指南. L4 格原文只写: 每个新角色有业务专家和作业逻辑 | `docs/00-overview.md` 写 90 天扩到 3 个角色. `templates/00-implementation-master.md` 把"要不要先做完 L3"标成 [待验证], 不把 L3 的条件写进 L4 那一格 | 90 天的 3 个角色是否必须先做完 L3 | 张清涛（清涛总）. 决定栏仍空 |
| 周活是否一定有平台日志 | `docs/08-evaluation.md`: 周活率的采集方式写成平台日志 | `templates/00-implementation-master.md` 第 498 和 535 行: 平台能不能提供日志、能不能另行提供周活, 都是 `[待验证]` | 没有日志时周活怎么记 | 平台接口人回答有没有日志. 标记保持 `[待验证]` |

## 引用和外部 AI

1. `prompts/cursor-build-prompts.md` 把 `registry/`、`reports/`、`tools/`、`HOW-TO.md` 写成创建步骤. 这些步骤不记成 docs 或 templates 的断链.
2. `docs/07-skill-and-agent-spec.md` 里的 `knowledge.md` 和 `CHANGELOG.md` 是以后每个 skill 目录里的文件名. `templates/` 下没有这两个文件. 模板句只指向 `templates/skill/SKILL.md` 和 `templates/eval-cases.yaml`.
3. `templates/00-implementation-master.md` 指向的 docs、templates、`questions/open-questions.md`, 以及 `registry/` 下三份 csv, 路径都在.

引用检查：docs 和 templates 互相指向的文件都存在。

没有任何一篇文档要求把公司数据发给外部 AI. `docs/01-principles.md` 的规则是:

华为内部数据、客户数据、项目资料，不得输入任何外部 AI 服务（ChatGPT、Claude、Cursor 云端模型、Gemini 等）

`templates/work-logic-template.md` 只问能不能导出给 AI 用, 没有写外部服务, 也没有写可以外发. `README.md` 写: 填真实业务数据和代码时, 必须在公司批准的工具和环境里做.
