# AGENTS.md：给 AI 编程 / 研究 agent 的项目说明

## 这个仓库是什么
新加坡代表处交付与服务的"AI 作业复制"项目：把每个人的作业数据化，写成 skill，组装成个人 / 角色 agent，在 WeLink 项目群里协作。先读 `docs/00_项目概述.md`，再按 `START_HERE_CURSOR.md` 工作。

## 目录
- `docs/`：所有文档（Markdown）。`docs/source/` 是原始 Word 文档的 Markdown 版，不要改，有新结论写到新文件。
- `src/agent_platform/`：hub、agent 运行器、协作链、知识库连接器、agents / crews / skills 配置。
- `src/capture/`：活动记录器、录屏转 SOP、团队包汇总。
- `src/generators/`：生成 Word / Excel / Markdown 的脚本和组织数据 `org.py`。
- `deliverables/`：已经生成的 Word、Excel、团队包（二进制，内容以 docs 为准）。
- `tests/`：`bash tests/run_tests.sh` 一条命令跑完全部测试。

## 写文档的规矩
1. 中文，简短、具体、像人写的；先给结论。不用破折号（—— 或 —），用句号、逗号或括号。
2. 每个非显而易见的说法标明：**已验证**（有来源或测试）、**推断**、**待确认**。
3. 不编造华为内部事实：平台名称、接口、人数、组织、审批人、日期。不知道就写"待确认"并加到 `docs/10_待确认事项与风险.md`。
4. 只写角色，不写人名（组织图是 Restricted Distribution）。已在文档里的发起人和汇报对象除外。
5. 数字保留原始口径（例如"4 小时 → 45 分钟"），不要自己换算成"效率提升 X%"再当事实写。
6. 外部研究必须给来源链接；优先官方文档。

## 写代码的规矩
1. 先读要改的代码和调用链再动手。能复用就不重写；标准库能做就不加依赖。
2. `agent_runner.py`、`crew_runner.py`、`kb_cli.py`、`hub.py`、`window_logger.py` 只用标准库，保持这样。
3. 任何失败或降级都要写进输出、日志或频道，不能静默跳过。
4. 模型输出是不可信输入：调度员选的名字必须校验；L2 必须人审。
5. 只接已授权的数据源，不写绕过登录或权限的抓取代码。
6. 改完代码必须跑 `bash tests/run_tests.sh`，全部通过才算完成。不许为了变绿而删除、跳过或放宽测试；跳过的测试等于失败。
7. 改了 `org.py` 或报告 spec，要重新生成对应的 deliverables 和 `docs/source` Markdown（命令见 `docs/06_运行手册.md`）。
8. 不提交 `.env`、`kb_sources.json`、`运行日志.csv`、`channels/`、`outputs/` 里的内容。Git 只按文件路径暂存，不用 `git add -A`。

## 完成的标准
- 交付的是用户真正拿到的东西（文件、文档），不是日志。
- 已验证的事实和推断分开写。
- 有未提交的改动要说明。
