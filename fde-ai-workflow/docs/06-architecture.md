# 06 架构

## 分层

```
FDE 作业平台 = 业务上下文层 + Skill 层 + 智能体层 + 交付编排 + 部署记忆
```

```mermaid
flowchart TB
  subgraph Entry[入口]
    W[WeLink / 群机器人]
    A[员工助手]
    G[平台 Web 界面]
  end

  subgraph Agent[智能体层]
    RA[角色智能体\nFAE / PCM / Presales ...]
  end

  subgraph Skill[Skill 层]
    S1[Skill: 工勘报告]
    S2[Skill: PoC 方案]
    S3[Skill: 周报]
    SN[Skill: ...]
  end

  subgraph Context[业务上下文层]
    KB[部门知识库]
    KG[业务本体 / 知识图谱]
    WL[作业逻辑库]
  end

  subgraph Memory[部署记忆]
    PT[模式库 Pattern]
    EV[评估集]
    LOG[使用日志 / 错误案例]
  end

  subgraph Src[数据源（只读接入）]
    M3[3MS]
    WK[weiknow]
    JL[机灵]
    DOC[部门文档]
  end

  Entry --> Agent --> Skill --> Context
  Src --> Context
  Skill --> Memory
  Memory -->|反哺| Skill
```

## 各层说明

### 1. 业务上下文层
最大的短板，也是最大的价值。
- **部门知识库**：各部门资料，按 部门 → 团队 → 角色 组织，每份文档有来源、版本、负责人
- **业务本体**：客户、项目、产品、系统、问题、决策之间的关系。先从简单的标签和关系表开始，不急着上图数据库
- **作业逻辑库**：Phase 1 产出的各角色作业逻辑，是 skill 的设计依据

### 2. Skill 层
- 一个 skill = 一个可复用的作业能力单元
- 组成：指令 + 引用的知识 + 工具调用 + 评估用例 + 负责人
- 规范见 `07-skill-and-agent-spec.md`

### 3. 智能体层
- 按角色组合 skill
- 智能体只负责路由和对话，能力都在 skill 里
- 同一个 skill 可被多个角色智能体复用

### 4. 交付编排
- 多步骤作业的流程编排：计划 → 取数 → 生成 → 检查 → 人工确认 → 输出
- 关键决策点必须有人工确认节点

### 5. 部署记忆
- **模式库**：跨项目重复出现的方案模式
- **评估集**：每个 skill 的测试用例，持续增长
- **使用日志**：谁用了、用了什么、结果对不对，错误案例回流成评估用例

## 数据流

1. 资料从数据源只读接入知识库，标注来源
2. 用户从入口提问或触发作业
3. 智能体路由到对应 skill
4. Skill 检索知识、调用工具、生成结果，附来源
5. 关键输出经用户确认
6. 日志写入部署记忆，错误案例进评估集

## 设计约束

- 全部组件运行在公司批准的平台和内网
- 模型通过平台接入，skill 不写死模型名
- 不确定时明确说"不确定"并给出来源，不编造
- 每个 skill 有 owner，有版本号
