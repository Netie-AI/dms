# 开放问题

只读 `README.md`、`docs/`、`templates/`、`prompts/` 之后整理. 没有改源文件, 没有把任何 `[待验证]` 改成 `[已验证]`.

1. A 节: 这个计划是什么.
2. B 节: `docs/03-workflow.md` 的 7 个阶段.
3. C 节: 全部 `[待验证]` 和 `[TBD]`, 按谁能回答分组.
4. D 节: 2026-12-02 这一周可以发出的问题, 不是答案.

## A. 这个计划是什么

这是新加坡代表处的 AI 作业复制计划, 文档状态是 v0.1 草案, 日期 2026-12-02, owner 是余建宏 (Oo Jian Hong), AI & FAE. 它要把各角色真实的作业逻辑做成可复用的 skill 和智能体, 跑在公司已有的内部平台上, 从一个场景逐步扩到 APAC. FDE 指懂业务、又能交付的人. 要沉淀的资产是业务上下文、skill 和模式库, 底层模型可以换. 文档写明的边界是: 不从零造新平台, 不把公司数据交给外部 AI, 不追求一次全自动, 也不先做工具再找场景.

## B. 七个阶段

来源: `docs/03-workflow.md`. 该文写明: 没过 Gate 不进下一阶段. Phase 2 和 Phase 3 可以并行. Phase 5 没过则回 Phase 4, 或放弃该场景并记录原因. Phase 6 没有单独写出 Gate.

| 阶段 | 主要产出 | Gate |
|---|---|---|
| Phase 0 对齐与取经 (第 1-2 周) | 3 份访谈记录 + 1 页成功路径对比 | 能回答三方成功的共同前提是什么 |
| Phase 1 作业发现 (第 2-4 周) | 每个角色 1 份作业逻辑 + 作业日志 + 候选场景清单 | 至少 3 个角色有完整作业逻辑; 候选场景 >= 10 个 |
| Phase 2 场景筛选 (第 4 周) | 排序后的场景池 + 首个试点场景 | Sponsor 和业务专家同意首个场景 |
| Phase 3 平台选型 (第 3-5 周, 与 Phase 2 并行) | 选型报告 + 选定底座平台 | 首个场景能在选定平台上跑通最小版本 |
| Phase 4 Skill 开发 (第 5-7 周) | skill v1 + 知识库 + 评估集 + 智能体 v1 | 通过率达到业务专家定的阈值 (建议 >= 85%), 且回答都有来源 |
| Phase 5 试点与评估 (第 7-10 周) | 试点报告 (含量化 ROI) | 四项都要满足: 周活 >= 60%; 单次节省时间有实测; 无严重错误; 种子用户愿意推荐 |
| Phase 6 推广与沉淀 (第 10 周起) | 推广数据 + 模式卡 + 下一个场景启动 | 文中没有单独的 Gate |

## C. 待回答项

标记次数只计"这条还没确认"的用法.

- docs 里标在未确认事实上的 `[待验证]` 6 处: `docs/01-principles.md`, `docs/03-workflow.md`, `docs/04-discovery-playbook.md`, `docs/05-platform-selection.md` (1 处, 覆盖整张候选表), `docs/09-scaling.md` 两处.
- docs 里标在未确认事实上的 `[TBD]` 7 处: `docs/02-operating-model.md`, `docs/04-discovery-playbook.md`, `docs/10-roadmap.md`, `docs/11-stakeholders.md` 四行 (南非团队, 平台接口人, 信息安全接口人, HRBP).
- `templates/00-implementation-master.md` 另有 `[待验证]` 26 处、`[TBD]` 22 处. 见本节约尾. 这些次数是标记出现次数, 不是 26 个新事实.

没有计入的出现: `README.md` 只是在定义这三个标记; `prompts/cursor-kickoff.md` 只是在说怎么找、怎么改标记. `prompts/cursor-build-prompts.md` 里没有这两标记.

`docs/05-platform-selection.md` 写能力描述全部 `[待验证]`. 下面按该表的"待确认"列拆成一行一问. 不把"已知定位"列写成事实. 顺序跟原表相同, 不是优先级.

同一条需要两个人时, 两边都有, 并写注.

### 张向向

| 谁 | 问题 | 来源文件 | 标记 |
|---|---|---|---|
| 张向向 | 机灵平台的数据来源、可复用的部分是什么. 注: 同一问也在平台接口人下. `docs/11-stakeholders.md` 里他是机灵平台作者, 这一句是 `[已验证]`, 平台能力本身仍是待验证 | `docs/05-platform-selection.md` | `[待验证]` |

`docs/03-workflow.md` 和 `docs/10-roadmap.md` 还要问他搭建路径、准确率、踩过的坑. 那些句子没有 `[待验证]` 或 `[TBD]`, 不计入上表. 本周仍要问, 见 D 节.

### Chua Boon Hoe

名下没有 `[待验证]` 或 `[TBD]`. `docs/11-stakeholders.md` 他的状态是已有过 1 对 1 交流, 标记为 `[已验证]`. `docs/05-platform-selection.md` 里 openJiuwen 的待确认写的是找接口人, 没有点名他.

### 南非团队

| 谁 | 问题 | 来源文件 | 标记 |
|---|---|---|---|
| 南非团队 | 作业记录是怎么推动的 | `docs/04-discovery-playbook.md` | `[待验证：南非团队的推动方式]` |
| 南非团队 | 还没有联系. 需要推动方式、skill 粒度、效果数据. 注: 推动方式和上一行是同一主题, 粒度和效果数据只出现在这一行 | `docs/11-stakeholders.md` | `[TBD]` |

### 张清涛（清涛总）

| 谁 | 问题 | 来源文件 | 标记 |
|---|---|---|---|
| 张清涛（清涛总） | 官方启动日是否仍是 2026-12-08. 该日被写成周一, 公历是周二. 注: 标记写的是按实际启动调整, 没有写谁拍板. Sponsor 的职责是定方向, 所以列在这里. 同一条也在 FDE 下 | `docs/10-roadmap.md` | `[TBD：按实际启动调整]` |
| 张清涛（清涛总） | 平台还没选定, 接口人团队因此未定. RACI 里平台选型的 A 是 Sponsor. 注: 同一缺口见平台接口人、FDE | `docs/02-operating-model.md` | `[TBD]` |

`docs/11-stakeholders.md` 里还有一行平台接口人"待确定" `[TBD]`, 和上一行是同一缺口, 不另造第三个问题.

### 晁彦德（彦德总）

名下没有 `[待验证]` 或 `[TBD]`. `docs/11-stakeholders.md` 状态是梳理进行中, 标记为 `[已验证]`. 梳理结果本身没有打待验证标记. 本周仍按路线图去问进度, 见 D 节.

### 平台接口人

#### 人选未定

| 谁 | 问题 | 来源文件 | 标记 |
|---|---|---|---|
| 平台接口人 | 选定平台的团队是谁. 注: 人也列在张清涛（清涛总）和 FDE 下 | `docs/02-operating-model.md` | `[TBD]` |
| 平台接口人 | 接口人待确定. 需要实测环境和配额 | `docs/11-stakeholders.md` | `[TBD]` |

#### 候选清单 (1)

标记都是 `docs/05-platform-selection.md` 的同一句 `[待验证]`.

| 谁 | 问题 | 来源文件 | 标记 |
|---|---|---|---|
| 平台接口人 | GDE Claw: 知识库容量、权限模型、API、WeLink 接入 | `docs/05-platform-selection.md` | `[待验证]` |
| 平台接口人 | 公司智能体创建平台 (agent creator): 是否支持多 skill 编排、评估、版本管理 | `docs/05-platform-selection.md` | `[待验证]` |
| 平台接口人 | 员工助手: 能否挂载部门自定义知识库和 skill | `docs/05-platform-selection.md` | `[待验证]` |
| 平台接口人 | 服务智能体: 适用范围、对接方式 | `docs/05-platform-selection.md` | `[待验证]` |
| 平台接口人 | 机灵平台: 数据来源、可复用的部分. 注: 同一问也问张向向 | `docs/05-platform-selection.md` | `[待验证]` |

#### 候选清单 (2)

| 谁 | 问题 | 来源文件 | 标记 |
|---|---|---|---|
| 平台接口人 | weiknow: 能否通过 API 或 CLI 转发 | `docs/05-platform-selection.md` | `[待验证]` |
| 平台接口人 | 3MS 知识库: 能否作为统一数据源被以上平台共用 | `docs/05-platform-selection.md` | `[待验证]` |
| 平台接口人 | openJiuwen: 是否适合作为自研编排层 | `docs/05-platform-selection.md` | `[待验证]` |
| 平台接口人 | 华为云码道 / CodeArts: 是否作为公司批准的开发工具. 注: 批准清单同时问信息安全接口人, 见 `docs/01-principles.md` | `docs/05-platform-selection.md` | `[待验证]` |

#### 用量和入口

| 谁 | 问题 | 来源文件 | 标记 |
|---|---|---|---|
| 平台接口人 | 选定平台是否提供每个 skill 的调用量和资源消耗 | `docs/09-scaling.md` | `[待验证：平台是否提供]` |
| 平台接口人 | WeLink CLI 怎么接入. 注: GDE Claw 那一行也有 WeLink 接入. `templates/00-implementation-master.md` 第 292 行复述接法是 `[待验证]`, 仍不写接法 | `docs/03-workflow.md` | `[待验证：WeLink CLI 接入方式]` |
| 平台接口人 | 平台能不能提供使用日志, 以及能不能用日志算周活. 注: `docs/08-evaluation.md` 把周活的采集写成平台日志. 模板把"能否提供"标成待验证 | `templates/00-implementation-master.md` | `[待验证]` |

### 信息安全接口人

| 谁 | 问题 | 来源文件 | 标记 |
|---|---|---|---|
| 信息安全接口人 | 公司批准的真实开发工具清单有哪些. 文档举例是内部 AI 平台、华为云码道 / CodeArts, 举例不是已经批准 | `docs/01-principles.md` | `[待验证：具体可用工具清单找信息安全接口人确认]` |
| 信息安全接口人 | 屏幕录制的存储位置和保留期. 注: `templates/00-implementation-master.md` 第 168 行只写了存储位置 `[TBD]`, 保留期仍以 docs 这句为准, 两处都不改成已确认 | `docs/04-discovery-playbook.md` | `[TBD：存储位置和保留期找信息安全确认]` |
| 信息安全接口人 | 还没有联系. 需要数据接入的审批流程 | `docs/11-stakeholders.md` | `[TBD]` |
| 信息安全接口人 | 华为云码道 / CodeArts 是否在批准的开发工具里. 注: 同一问也在平台接口人下, 标记在平台候选表 | `docs/05-platform-selection.md` | `[待验证]` |

### HRBP

| 谁 | 问题 | 来源文件 | 标记 |
|---|---|---|---|
| HRBP | 还没有联系. 请说明每日轻量问题怎么推动, 以及 IP 确认是不是由 HRBP 做. 注: `docs/04-discovery-playbook.md` 建议由 Sponsor 或 HRBP 发起, 该句的标记指向南非团队 | `docs/11-stakeholders.md` | `[TBD]` |

### FDE 自己可先做、不必等人

| 谁 | 问题 | 来源文件 | 标记 |
|---|---|---|---|
| FDE | 四类模式只是预期, 不要当成已确认: 文档生成、问答、检查、汇总. 等真实场景做完再逐条核对 | `docs/09-scaling.md` | `[待验证]` |
| FDE | 启动日按实际启动改文档. 注: 是否改期同一条在张清涛（清涛总）下. 未回复前保持 `[TBD]` | `docs/10-roadmap.md` | `[TBD：按实际启动调整]` |
| FDE | 接口人未定之前, 可以先按 `docs/05-platform-selection.md` 列出候选, 并准备空的打分表. 不在本包填写公司数据, 也不把 `[待验证]` 改成 `[已验证]`. 注: 人选同一条在平台接口人和张清涛（清涛总）下 | `docs/02-operating-model.md` | `[TBD]` |

### 实施总模板里的标记

`templates/00-implementation-master.md` 的 26 个 `[待验证]` 和 22 个 `[TBD]` 分三类.

1. 用法、示例、条件空白. 包括文件开头的标记定义, 以及第 4 节里"没核对就标、示例日期、不要把标记改成已确认"的句子. 这些是怎么填, 不是新的事实.
2. 复述 docs 的同一条. 已写在上面各人的表里, 标记保持原样.
3. 预约日期和 Sponsor 决定栏是模板上的空格, 见下表.

| 谁 | 问题 | 来源文件 | 标记 |
|---|---|---|---|
| 张向向; Chua Boon Hoe; 南非团队; 晁彦德（彦德总） | 实施总模板里这 4 人的约谈日期还是空的. 状态列只复述 `docs/11-stakeholders.md` | `templates/00-implementation-master.md` | `[TBD]` |
| 信息安全接口人; 平台接口人; HRBP | 这 3 个约谈日期也是空的. 文档没有给出姓名 | `templates/00-implementation-master.md` | `[TBD]` |
| 张清涛（清涛总） | 模板第 636 到 641 行把四条时间冲突都标成 `[待验证]`, 决定人写成 Sponsor. 第 649 行写决定没填之前保持 `[TBD]`. 其中第 639 行对 L4 的转述, 和 `docs/09-scaling.md` 的 L4 格原文不是同一句, 见 `questions/consistency.md` | `templates/00-implementation-master.md` | `[待验证]` 与 `[TBD]` |

## D. 本周可发出的问题

今天是 2026-12-02 (周三, 新加坡). `docs/10-roadmap.md` 写的启动日是 2026-12-08, 并写成周一, 标记仍是 `[TBD：按实际启动调整]`. 公历 2026-12-08 是周二. 下面 5 条是这周可以发出的问题, 不是答案, 也不表示第 1 周已经开始. 发出时不要附带公司数据、客户资料或内部链接.

平台接口人和信息安全接口人在文档里没有姓名, 状态仍是 `[TBD]`. 这 5 条因此不把他们写成已经有收件人. 他们的问题在 C 节.

1. 动作: 约谈机灵平台怎么做的、数据从哪来、准确率怎么提升、踩过哪些坑、哪些可以复用.
   谁: 张向向.
   模板: `templates/interview-notes.md`.
   期望产出: 一份取经类访谈记录, 不预填对方的回答.
2. 动作: 问 APAC presales 的 PoC 小工具有哪些、哪些被反复使用、为什么.
   谁: Chua Boon Hoe.
   模板: `templates/interview-notes.md`.
   期望产出: 一份取经类访谈记录, 不预填对方的回答.
3. 动作: 联系对方, 问作业记录怎么推动、怎么让大家愿意写、skill 拆分粒度、效果数据.
   谁: 南非团队.
   模板: `templates/interview-notes.md`.
   期望产出: 一份取经类访谈记录. 联系状态仍是 `[TBD]`.
4. 动作: 问 NATD 高耗能作业点梳理到了哪一步, 有哪些可以当作首批候选.
   谁: 晁彦德（彦德总）.
   模板: `templates/interview-notes.md`.
   期望产出: 访谈记录里的进度. 模板的取经名单没有写彦德总, 这里只用这份记录页, 不新造模板. `docs/11-stakeholders.md` 的状态仍是梳理进行中 `[已验证]`, 本条不把结果写成已经拿到.
5. 动作: 请确认启动日是否仍是 2026-12-08, 以及括号里的"周一"是否要改. 公历这一天是周二, 当周的周一是 2026-12-07. 这里只提问, 不选定日期.
   谁: 张清涛（清涛总）.
   模板: `templates/interview-notes.md`.
   期望产出: 对方确认的日期, 记在一句话总结里. 未回复前, `docs/10-roadmap.md` 的启动日保持 `[TBD]`.
