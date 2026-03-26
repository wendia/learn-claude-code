# S10 Team Protocols 学习笔记

基于 `agents/s10_team_protocols.py` 的学习笔记。

---

## Q1: 什么是模型蒸馏，如何做到

**用大模型（teacher）的输出来训练小模型（student），让小模型学到大模型的能力。**

```
传统训练:  数据 → 小模型 → 学习数据中的模式
蒸馏训练:  数据 → 大模型 → 大模型的输出 → 小模型 → 学习大模型的"思维方式"
```

### 为什么有效

大模型的输出比原始标签**信息量更大**（软标签 vs 硬标签）：

```
原始标签:     "这是一只猫"            → 只有对/错
大模型输出:   "猫: 0.85, 狗: 0.12"    → 含有类别间的相似度关系
```

### LLM 时代的蒸馏

不看概率分布（API 通常不给），直接用大模型的**文本输出**当训练数据：

```
Step 1: 准备大量 prompt
Step 2: 用大模型（如 Opus）对每个 prompt 生成高质量回答
Step 3: 用 (prompt, 回答) 对来微调小模型（如 Llama 8B）
```

### 实际应用场景

| 场景 | Teacher | Student | 目的 |
|------|---------|---------|------|
| 降成本 | Opus ($15/M) | Haiku 微调版 ($0.25/M) | 60x 成本降低 |
| 降延迟 | 大模型 2s | 小模型 100ms | 实时交互 |
| 本地部署 | 云端 API | 本地 7B 模型 | 隐私/离线 |
| 专业化 | 通用大模型 | 领域小模型 | 法律/医疗/代码 |

### 蒸馏的局限

```
✅ 能蒸馏：特定任务的能力（代码生成、分类、特定格式输出）
❌ 难蒸馏：通用推理能力、世界知识、长上下文理解
```

---

## Q2: 专业数据 + 大模型蒸馏更专业的模型

### 三种策略

**策略 1：数据直接微调（不经过大模型）**

```
专业数据 → 直接微调小模型
问题: 原始语料不是 QA 格式，小模型只学到表面词汇
```

**策略 2：大模型 + 专业数据 → 蒸馏（最优解）**

```
专业数据 → 喂给大模型生成高质量 QA → 用 QA 对微调小模型
```

大模型做了三件事：
1. **理解**：把专业语料转化为可学习的 QA 格式
2. **扩展**：从一篇文档生成 N 种场景的问答（数据增强）
3. **推理链**：展示从问题到答案的思考过程

**策略 3：大模型推理链蒸馏（最高质量）**

```
专业问题 → 大模型开启 extended thinking → 输出 thinking + answer
→ 用 (问题, thinking, answer) 三元组训练小模型
→ 小模型学会了"怎么想"而不只是"答案是什么"
```

### 在 agent team 中的应用

```
Lead: Opus（通用推理强，做决策和规划）
Teammates: 蒸馏自 Opus + 领域数据的小模型（便宜快速，做执行）
成本: Opus * 1 + 蒸馏模型 * N ≈ Opus * 1.5（而不是 Opus * (N+1)）
```

### 实际做法

```
Phase 1: 先用大模型 API 跑通业务（验证可行性）
Phase 2: 收集大模型输入输出作为训练数据（自然积累）
Phase 3: 用积累的数据蒸馏专业小模型（降成本）
Phase 4: 小模型上线，大模型只在难题时被调用（混合策略）
```

**不要一开始就蒸馏。** 先跑起来积累真实场景数据，再蒸馏。

---

## Q3: 小模型本地部署硬件要求

### 按模型规模分级

| 模型大小 | 最低显存 | 推荐硬件 | 典型模型 |
|---------|---------|---------|---------|
| 1-3B | 2-4 GB | 任何现代笔记本 | Phi-3-mini, Llama-3.2-1B |
| 7-8B | 6-8 GB | M1/M2 Mac 16GB / RTX 3060 | Llama-3-8B, Qwen2.5-7B |
| 13-14B | 10-16 GB | M2 Pro 32GB / RTX 4090 | Llama-2-13B, Qwen2.5-14B |
| 30-34B | 20-24 GB | M3 Max 64GB / A100 40GB | CodeLlama-34B |
| 70B | 40-48 GB | M3 Ultra 128GB / 2×A100 | Llama-3-70B |

### 量化降低要求

```
Llama-3-8B:
  FP16 (原始): ~16 GB
  INT8 (8bit): ~8 GB
  INT4 (4bit): ~4 GB  ← 大多数本地部署用这个
```

### Mac 统一内存优势

Mac 的统一内存直接给 GPU 用，不需要专门显卡：

```
16GB Mac: 7B INT4 流畅（~20 tokens/s），13B INT4 可用
32GB Mac: 13B INT4 流畅，34B INT4 可用
64GB Mac: 70B INT4 可用
```

### 最简部署

```bash
brew install ollama
ollama run llama3:8b          # 下载+运行
ollama run qwen2.5-coder:7b   # 代码专用
```

---

## Q4: Lead agent 能力增强 — Skill vs 训练

### 对比

| 维度 | Skill（prompt 增强） | 训练（微调/蒸馏） |
|------|---------------------|---------------------|
| 成本 | 几乎为零 | 高 |
| 生效速度 | 即时 | 数天到数周 |
| 可调性 | 随时改 SKILL.md | 重新训练 |
| 能力上限 | 受限于基座模型 | 可超越基座模型在特定领域 |
| 适合 | 行为模式、流程规范 | 领域知识、专业判断 |

### Skill 能解决的（优先用）

Lead agent 需要的大部分"项目管理能力"是**流程和框架**，不是知识：
- 任务拆分规则
- 风险评估框架
- Plan review 标准
- Shutdown 时机判断

大模型已经理解这些概念，只需要 Skill 告诉它具体规则。

### Skill 解决不了的（需要训练）

| 需要训练的能力 | 原因 |
|---------------|------|
| 估算任务需要多少轮 | 需要历史数据 |
| 判断代码是否符合团队风格 | 需要 review 数据 |
| 理解特定领域模型 | Skill 写不完所有领域知识 |

### 决策路径

```
能力能用"如果X则Y"的规则描述？
  能 → 写 Skill
  不能 → 有训练数据吗？
    有 → 微调/蒸馏
    没有 → 先用 Skill 撑着，同时积累数据
```

### 演进策略

```
Phase 1: Skill 优先 — 写 SKILL.md（成本 0，即时生效）
Phase 2: Skill + RAG — 历史案例存向量库，检索参考
Phase 3: 蒸馏专用模型 — 用积累的数据训练
```

**大部分人高估了训练的必要性，低估了 prompt engineering 的上限。**

---

## Q5: 什么是 multi-agent 编排

### 定义

**Multi-agent 编排 = 决定多个 agent 之间"谁在什么时候做什么"的控制逻辑。**

### 四种编排模式

**模式 1：顺序链（Pipeline）**

```
Agent A → Agent B → Agent C → 结果
写代码      写测试     做 review
```

**模式 2：并行扇出/汇聚（Fan-out / Fan-in）**

```
         ┌→ Agent A ──┐
Lead ────┤→ Agent B ──┤→ Lead 汇总
         └→ Agent C ──┘
```

s09 的 `spawn_teammate` 就是这种。

**模式 3：条件路由（Router）**

```
Router → 判断任务类型 → 简单用 Haiku / 复杂用 Opus+Team
```

**模式 4：循环协商（Negotiation Loop）**

```
Agent A (写代码) ←→ Agent B (review) → 反复直到通过
```

s10 的 plan_approval 是简化版。

### 三种架构风格

| 风格 | 特点 | s09/s10 |
|------|------|---------|
| 集中式（Orchestrator） | 一个中心控制所有 | Lead agent |
| 去中心化（Choreography） | 每个 agent 自己决定，事件驱动 | 无 |
| 混合式（推荐） | 大框架集中定义，内部自由协作 | Lead 定义任务 + Teammate 自主执行 |

### 编排和 agent loop 的关系

```
Agent Loop = 单个 agent 的内部循环
编排       = 多个 agent loop 之间的外部协调

类比: Agent Loop = 一个人怎么干活，编排 = 项目经理怎么安排多个人
```

### LLM 驱动编排 vs 框架式编排

```
框架式（LangGraph）: 开发者定义 DAG → 确定性但不灵活
LLM 驱动（s09/s10）: Lead agent 自主决定 → 灵活但不确定
混合式（生产最优）: 关键路径用代码 + 子任务内部让 LLM 自由
```

---

## Q6: multi-agent 编排需要掌握的理论和技术

### 理论基础

**1. 分布式系统理论**

| 概念 | 在 agent 中的体现 |
|------|------------------|
| CAP 定理 | agent 间通信断了怎么办 |
| 共识算法 | 多个 agent 对"任务完成了吗"达成一致 |
| 最终一致性 | agent A 写了文件，B 什么时候能看到 |
| 幂等性 | 消息丢了重发，结果应该一样 |

**2. 并发理论**

- 竞态条件：两个 agent 同时改一个文件
- 死锁：A 等 B 的消息，B 等 A 的消息
- 饥饿：某个 agent 永远得不到执行机会
- 临界区：同一时刻只能有一个 agent 操作的资源

**3. 状态机与工作流理论**

```
FSM: s10 的 shutdown 协议
  pending → approved → shutdown
  pending → rejected → (继续)

Petri Net: 能表达并行、汇聚、分支、资源竞争
```

**4. 通信模型**

| 模型 | s09/s10 对应 |
|------|-------------|
| Actor Model | MessageBus + inbox |
| Pub-Sub | broadcast |
| Request-Reply | shutdown_request + request_id |
| Blackboard | 共享文件系统 |

### 技术架构

**完整架构四层：**

```
编排层: 任务拆分 + 调度策略 + 协议管理
通信层: 消息路由 + 请求关联 + 广播订阅
执行层: Agent A/B/C (各自的 thread + tools)
资源层: 文件系统 + LLM API + 外部服务
```

### 技术栈

```
必须掌握:
  Python 并发 (threading, asyncio)
  消息格式 (JSON, JSONL)
  状态管理 (FSM, 文件锁)
  LLM API (messages, tool_use, streaming)

建议掌握:
  消息队列 (Redis Streams)
  异步编程 (asyncio + FastAPI)
  容器化 (Docker)
  可观测性 (结构化日志)

进阶:
  分布式追踪 (OpenTelemetry)
  事件溯源 (Event Sourcing)
  CRDT (无冲突分布式数据结构)
```

### 学习路径

```
Phase 1: 单 agent loop 精通（s01-s08）              ✅ 已完成
Phase 2: 多 agent 基础（s09-s10）                   ← 当前
Phase 3: 并发和通信（Redis 替换 JSONL, asyncio 替换 threading）
Phase 4: 编排模式（Pipeline/Fan-out/Router/Negotiation）
Phase 5: 生产化（可观测性、容错、成本控制）
```

**核心洞察：multi-agent 编排的本质是分布式系统 + LLM 的特殊约束（非确定性输出、token 成本、上下文限制）。** 分布式系统理论积累了 40 年，大部分问题有成熟解法，只需适配到 LLM agent 场景。

---

## 产品级开发的深入考量

### 1. 协议的可靠性

| 维度 | 教学版 | 生产级 |
|------|--------|--------|
| 请求超时 | 无超时，可能永远 pending | 超时后自动取消或重发 |
| 消息重复 | 不处理 | 幂等性检查（request_id 去重） |
| 状态持久化 | 内存字典，进程退出丢失 | 持久化到数据库 |
| 并发冲突 | 单 Lock 简单互斥 | 更细粒度的锁或乐观并发控制 |

### 2. 协议扩展

教学版只有 2 个协议（shutdown + plan_approval），生产级可能需要：
- **资源申请协议**：teammate 申请写某个文件 → lead 批准
- **进度汇报协议**：teammate 定期上报进度
- **错误上报协议**：teammate 遭遇不可恢复错误 → 上报 lead 决策
- **优先级调整协议**：lead 通知 teammate 优先级变化

### 3. 协议的形式化

```
教学版: 协议逻辑散落在代码各处
生产级: 协议定义为独立的、可复用的模块

class Protocol:
    name: str
    states: list  # FSM 状态列表
    transitions: dict  # 状态转换规则
    timeout: int  # 超时时间
    on_timeout: Callable  # 超时处理

shutdown_protocol = Protocol(
    name="shutdown",
    states=["pending", "approved", "rejected"],
    transitions={
        "pending": {"approve": "approved", "reject": "rejected"},
    },
    timeout=60,
    on_timeout=lambda: force_shutdown(),
)
```

### 4. request_id 的进化

教学版用 `uuid[:8]`，生产级考虑：
- **可追踪性**：request_id 包含时间戳 + agent 名，方便日志排查
- **层级关联**：parent_request_id 关联父任务，形成调用链
- **全局唯一**：分布式环境下需要更强的唯一性保证（完整 UUID 或 snowflake）

### 5. Teammate 的自治性边界

s10 的关键设计决策：plan_approval 让 teammate **先想再做**，但存在权衡：
- 审批太严（每步都审）→ 效率低，teammate 变成了受控执行器
- 审批太松（最终才审）→ 风险高，错误可能蔓延
- 生产级建议：按风险分级，高风险操作（删文件、改配置）必须审批，低风险操作（读文件、运行测试）自主执行

---

## 关键 Takeaway

1. **蒸馏 = 用大模型当老师** — 牺牲通用性换特定场景的高性价比
2. **先跑起来再蒸馏** — 用大模型 API 积累数据，再用数据蒸馏小模型
3. **Skill 优先于训练** — 大部分 Lead 能力通过 prompt 规则即可实现
4. **编排的四种模式** — Pipeline / Fan-out / Router / Negotiation
5. **request_id 是协议的核心** — 关联请求和响应，实现异步握手
6. **编排本质是分布式系统** — 40 年的成熟理论可以直接借鉴
7. **混合编排最优** — 关键路径代码定义 + 子任务 LLM 自由发挥
8. **按风险分级审批** — 不是所有操作都需要 plan_approval
