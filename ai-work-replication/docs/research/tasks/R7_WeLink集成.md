# R7：WeLink集成

**交给：** `researcher` 子 agent

**目标：** 弄清楚 agent 怎么接入 WeLink：收消息、发消息、群机器人。

## 要回答的问题

1. WeLink 开放平台的消息接口（例如 /api/messages/v3/send）、认证（access_token）、权限申请流程。
2. 群机器人或应用能否接收群里 @ 消息并回调到我们的服务。
3. 华为云 WeLink（公开）和公司内部 WeLink 的差别（公开资料能查到多少，其余待确认）。
4. 本仓库 crew_runner 的 WeLink CLI 适配方式够不够，阶段 3 改成 HTTP 回调需要什么。
5. 消息长度、频率限制、富文本或卡片消息。

## 先读

- `AGENTS.md`、`docs/00_项目概述.md`、`docs/05_系统架构.md`、`docs/07_规模化路线.md`、`docs/11_决策记录.md`

## 输出要求

- 文件：`docs/research/findings/R7_WeLink集成.md`
- 内容：结论 + 接入方案（阶段 1 用 CLI，阶段 3 用回调）+ 待确认清单。附官方文档链接。
- 每条结论标：已验证（附链接）/ 推断 / 待确认。
- 中文，先结论，不超过 4 页。
