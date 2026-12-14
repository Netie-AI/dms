# 研究任务

每个任务一个文件，交给指定的 Cursor 子 agent。结果写到 `findings/` 下同名文件。可以并行。

| 任务 | 子 agent | 目标 |
|---|---|---|
| [R1_内部平台盘点](tasks/R1_内部平台盘点.md) | platform-mapper | 弄清楚本项目要用的华为内部平台：已知什么、不知道什么、该问谁。 |
| [R2_Agent底座与多agent编排选型](tasks/R2_Agent底座与多agent编排选型.md) | researcher | 决定阶段 3 以后 agent 和协作链跑在什么底座上：继续自研轻量运行器，还是接入现成框架或公司平台。 |
| [R3_昇腾本地推理部署](tasks/R3_昇腾本地推理部署.md) | researcher | 为数据不能出局的局点（例如印尼）和可能的本地部署，估算昇腾推理服务的形态和规模。 |
| [R4_录屏与任务挖掘](tasks/R4_录屏与任务挖掘.md) | researcher | 改进录屏转 SOP 流程，并参考任务挖掘（task mining）的成熟做法。 |
| [R5_企业知识检索](tasks/R5_企业知识检索.md) | researcher | 设计知识库从 BM25 升级到混合检索的路径，支撑 Support、3MS、资料投放。 |
| [R6_度量与采纳](tasks/R6_度量与采纳.md) | researcher | 怎么证明 AI 真的省了时间，怎么让大家愿意用。 |
| [R7_WeLink集成](tasks/R7_WeLink集成.md) | researcher | 弄清楚 agent 怎么接入 WeLink：收消息、发消息、群机器人。 |
