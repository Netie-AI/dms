# R7：WeLink 集成

阶段 1 保留 `crew_runner.py` 里的 CLI 适配，只替换团队确认过的命令和群 ID。公开的华为云 WeLink 能按用户发通知和卡片，权限表里另有一条发到固定群的路径，但请求字段没有公开页。群里 @ 后再回调到我们的服务：无公开资料，待确认。公司内部 WeLink 和华为云开放平台是不是同一套，同样待确认。

查阅日期：2026-12-02。下文「已验证」均指当天能打开的华为云或 WeLink 开放平台页面。

## 结论

1. **已验证。** 按用户发通知的现行接口是 `POST https://open.welink.huaweicloud.com/api/messages/v3/send`。先 `POST /api/auth/v2/tickets`，用应用的 client_id、client_secret 换 access_token。请求头名是 `x-wlk-Authorization`，值是返回的 token。标题不超过 128 字节，正文不超过 512 字节，超出由平台截断。`toUserList` 单次最多 1000 人。权限名是「公众号消息」，在开发者后台的企业内部应用、版本管理、接口权限里勾选。未授权返回 501，提示「第三方接口无权限」。新权限生效后要重新取 token。
2. **已验证。** 同一份权限表把发群和发人拆开。发群的接口名是「发消息到群组」，路径 `/welinkim/v1/im-service/chat/group-chat`，说明是以系统名义发到固定群或讨论组，可以是文本或卡片。2026-05-18 开发指引只写「具体可参考群消息」，目录里没有这一节的字段。请求体和群消息长度：无公开资料，待确认。
3. **已验证。** 公开 HTTP 回调推的是通讯录和企业事件。body 为 `encrypt`，算法 AES-GCM，事件有 test、人员、部门、企业授权。事件列表里没有群消息，也没有 @。群内 @ 回调：无公开资料，待确认。
4. **待确认。** 华为云开放平台和公司内部 WeLink 的差别。公开产品页只写华为云 WeLink 源自内部实践。华为云消息通知服务把订阅协议分成「Welink（红版）」和「Welink机器人」，没有写红版就是员工客户端。内部 CLI 的语法、群 ID、应用密钥：无公开资料。仓库里的 `welink message send --group --text` 是配置占位。
5. **推断。** 阶段 1 的 CLI 适配够用。命令在 crew 配置里，失败写入频道且不打断协作链，符合 ADR-06 和阶段 1 的本机 CLI。它只会发，不会收。阶段 3 要另加常驻 HTTPS、队列、token 缓存，以及平台确认过的入站合同。

## 和现有设计对照

| 项 | 判断 | 依据 |
|---|---|---|
| crew 里的 `welink.command`、`{group}` 与 `{text}` 替换、失败写入频道 | 建议保留 | 阶段 1 只填真实命令。写法仍是 `docs/10` 第 4 项 |
| 频道 jsonl 作为交接记录，WeLink 是同步副本 | 建议保留 | 发送失败不停止后续步骤，失败必须看见（ADR-06） |
| 把阶段 3 的回推理解成直接调用 `/api/messages/v3/send` | 建议修改 | 该接口的接收者是 `toUserList`，进通知中心或公众号。项目群对应群消息那条路径，字段未公开 |
| 在回调请求里同步跑完整条协作链 | 建议修改 | `docs/07` 阶段 3 已要求 HTTP 服务、队列、异步，做完再回推 |
| 入站合同、token 缓存、群消息字段核对 | 建议新增 | 密钥放环境变量，不写进 crew json（`docs/08`） |

## 接入方案

### 阶段 1：CLI

建议保留现有适配。`post()` 在写频道时，若配置了 `welink.command`，用 `subprocess` 调用，超时 30 秒。`{group}`、`{text}` 做字符串替换。返回码非 0 或抛错时，频道字段写「发送失败：原因」并打印。`--no-welink` 可关。测试用的是假的 `welink` 可执行文件。

本机只做三件事：

1. 向本人团队要到真实命令和群 ID，替换 `crews/工勘到移交.json` 里的占位。
2. 发一条交接，看频道是「已发送」还是失败原因。
3. CLI 不存在或没权限时，协作链继续，人看频道。这是现有行为。

发出去的正文是「发送者 → 接收者｜类型」加上内容前 200 字。频道里的内容最多 300 字。CLI 自己的长度上限无公开资料，待确认。

### 阶段 3：HTTP 回调需要什么

前提是平台管理员确认公司 WeLink 走哪份合同。确认前不写 HTTP 客户端。

出站（结果回推），若合同就是华为云开放平台：

1. 企业内部应用。client_id、client_secret 放环境变量。
2. 缓存 access_token。示例里 `expires_in` 为 7200 秒。2026-05-18 开发指引写这个秒数会变，缓存时间为返回值减 300 秒，失效则清缓存重取。
3. 勾选「公众号消息」或「群消息服务」。前者对应 v3/send，按人推送。后者对应 group-chat，字段待确认后再接。
4. 交接用卡片：标题、短正文、链接。普通卡片正文 512 字节，发送方名称不超过 18 字节。应用卡片正文最多 5 行，可带按钮。当前 200 个汉字按 UTF-8 约 600 字节，可能被截断。这是推断，上线前用一条中文实测。
5. 频率：每个 client_id 对单个接口不超过 40 次/秒，或 1500 次/分。每个 IP 调用全部开放接口合计不超过 20 秒 3000 次。超限错误码 48503，等一会儿再试。试点交接远低于此。小微推送是强提醒，每个企业每天 100 次，出处是 start-13。错误码 58604 在已打开的频率页上没有看到，改为待确认。不用于每条交接。

入站（群里 @ 之后调我们）。公开事件回调不能当作群消息入口。若平台另给 @ 回调，服务需要：

1. 平台能够访问的 HTTPS 地址。
2. 用 client_secret 做 AES-GCM 解密，校验 timestamp（文档建议与服务器相差在 30 分钟内），再加密返回 `msg=success`。Python 标准库没有 AES。这和 ADR-07 冲突，要单独批准依赖，或继续用平台 CLI 转发，不在本仓库解密。
3. 回调里只入队。协作链仍按固定顺序，L2 人审，调度名字必须在清单里（ADR-04、ADR-05）。
4. 失败写入频道或日志。
5. 信息安全确认群内容能否进模型。

华为云消息通知服务可以把告警推到 Welink机器人，并写明该协议目前只支持文本（`msgType` 为 text）。订阅终端要群号、client_id、client_secret，值从 WeLink 侧获取。这是消息通知服务的出站，不是本项目的收消息接口。

## 公开接口对照

| 能力 | 路径 | 限制 | 标签 |
|---|---|---|---|
| 换 token | POST `/api/auth/v2/tickets` | JSON。过期重取。示例有效期 7200 秒，指引写该值会变 | 已验证 |
| 按用户发通知 | POST `/api/messages/v3/send` | 标题 128 字节，正文 512 字节，最多 1000 人。文档写 v1、v2 仍可用，不再推荐 | 已验证 |
| 普通卡片 | POST `/api/messages/v2/card/common` | 正文 512 字节。权限表写的是 `/messages/v1/card/common` | 已验证两处不一致，以哪条为准待确认 |
| 应用卡片 | POST `/api/messages/v1/card/wecode` | 正文最多 5 行。图文接口 `/api/messages/v1/news` 最多 5 条，标题 18 字节，描述 140 字节 | 已验证 |
| 发到群 | `/welinkim/v1/im-service/chat/group-chat` | 字段与长度无公开资料 | 待确认 |

旧版 We码文档仍写 `/api/messages/v2/send`，其中一条 curl 示例打到 v1，缺权限的错误码写成 510。以 open-doc 的 v3 和 2026-05-18 开发指引为准。旧页只作对照。

## 待确认

| # | 事项 | 问谁 |
|---|---|---|
| 1 | 团队 CLI 的真实命令、群 ID、只能发还是也能收 | 本人团队 |
| 2 | 公司内部 WeLink 是否等于华为云开放平台。SMN 的「Welink（红版）」是不是员工客户端 | WeLink 平台管理员，IT |
| 3 | 项目群 @ 应用或机器人有没有回调。公开文档没有 | WeLink 平台管理员 |
| 4 | group-chat 的请求字段、文本长度、卡片能否进群。普通卡片 v1 与 v2 哪条还在线 | WeLink 平台管理员 |
| 5 | 应用密钥放哪，回调地址是否允许，群内容能否进模型。阶段 3 是否开机器人 | IT，信息安全。推广范围问主管 |

这五项应补进 `docs/10_待确认事项与风险.md` 第 4 项旁边。本次只写本文件。

## 来源

认证、通知、权限：

- https://open-doc.welink.huaweicloud.com/docs/serverapi/authorization/token_internal.html
- https://open-doc.welink.huaweicloud.com/docs/serverapi/message/message_README.html
- https://open-doc.welink.huaweicloud.com/docs/serverapi/readme/frequency.html
- https://open-doc.welink.huaweicloud.com/docs/serverapi/authorization/permission_internal.html
- https://support.huaweicloud.com/devg-welink/start-10.html （权限清单含群消息路径，页面更新 2023-12-18）

卡片、群组说明、开发指引：

- https://support.huaweicloud.com/devg-welink/start-141.html （普通卡片，2023-12-18）
- https://support.huaweicloud.com/devg-welink/start-142.html （应用卡片，2023-12-18）
- https://support.huaweicloud.com/devg-welink/start-13.html （公众号、小微、群组三类，2023-12-18）
- https://support.huaweicloud.com/devg-welink/devg-welink-pdf.pdf （开发指引版本 08，2026-05-18）
- https://www.huaweicloud.com/zhishi/welink16.html （华为云 WeLink 源自内部实践，页面时间 2020-09-08）

回调，以及红版与机器人是两种订阅协议：

- https://open-doc.welink.huaweicloud.com/docs/serverapi/authorization/http_callback_readme_contact.html
- https://open-doc.welink.huaweicloud.com/docs/serverapi/authorization/http_callback_contact.html
- https://support.huaweicloud.com/usermanual-smn/zh-cn_topic_0043961402.html （SMN 订阅，页面更新 2026-08-27）
- https://support.huaweicloud.com/api-smn/PublishMessage.html （welink 机器人暂仅文本，页面更新 2026-09-15）

未采用：观测云 2025-12-08 的 webhook 示例，华为云开发者社区里用户关于双向机器人的提问，2020 年媒体对红版、蓝版功能比例的描述。这些不是接口规范。华为云消息中心指向 `open.welink.huaweicloud.com/docs/#/990hh0/whokyc/0h2n3h` 作为机器人 webhook 说明，本次打开超时，正文未核对。

仓库对照：`src/agent_platform/crew_runner.py`，`src/agent_platform/crews/工勘到移交.json`，`docs/05_系统架构.md`，`docs/07_规模化路线.md`，`docs/10_待确认事项与风险.md` 第 4 项，`docs/11_决策记录.md` 的 ADR-04、ADR-05、ADR-06、ADR-07。
