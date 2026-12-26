# AI 作业复制：新加坡交付与服务

把每个人的作业数据化 → 挑高耗时作业写成 skill → 组装个人 / 角色 agent → 在 WeLink 项目群里接力协作 → 用耗时数据证明成效。方法参考南非 MTN 项目（2026-11-30 分享）。

## 用 Cursor 打开后
1. 打开 `START_HERE_CURSOR.md`，把里面的提示词整段贴进 Cursor Agent。
2. Cursor 会读完所有文档、跑测试、用子 agent 并行做 7 个研究任务，再写规模化架构、实施计划、提案（含 Word 版）和核查报告。
3. 子 agent 定义在 `.cursor/agents/`，项目规矩在 `AGENTS.md` 和 `.cursor/rules/`。

## 目录
```
START_HERE_CURSOR.md   给 Cursor 的总提示词
AGENTS.md              给 AI agent 的项目说明和规矩
.cursor/rules/         Cursor 项目规则（.mdc）
.cursor/agents/        子 agent：researcher、platform-mapper、scaling-architect、proposal-writer、verifier
docs/                  全部文档（Markdown）
  00_项目概述.md        从这里读起
  source/              原始 Word 文档的 Markdown 版（南非案例总结、v1、v2、v3、两张表单）
  research/tasks/      7 个研究任务；结果写到 research/findings/
  proposal/            提案大纲；Cursor 的产出放这里
src/
  agent_platform/      hub、agent 运行器、协作链、知识库连接器、agents / crews / skills
  capture/             活动记录器、录屏转 SOP、团队包汇总
  generators/          生成 Word / Excel / Markdown 的脚本，组织数据 org.py
deliverables/          已生成的 Word、Excel、21 个团队包
tests/run_tests.sh     一条命令跑完全部端到端测试（模拟模型、接口、WeLink）
```

## 本地运行
```bash
pip install -r requirements.txt              # 生成和汇总表格
pip install -r requirements-capture.txt      # 录屏转 SOP（另需 ffmpeg）
bash tests/run_tests.sh                      # 34 项测试
cd src/agent_platform && python3 hub.py list
```
详细见 `docs/06_运行手册.md`。Windows 用 Git Bash 跑测试脚本。

## 状态
- 已验证：所有组件在本地用模拟服务测试通过（34 项）。
- 未接入：真实内网模型、WeLink、Support、3MS（待申请，见 `docs/10_待确认事项与风险.md`）。
- 规则：只写角色不写人名；只接已授权数据源；失败必须可见；L2 输出必须人审。
