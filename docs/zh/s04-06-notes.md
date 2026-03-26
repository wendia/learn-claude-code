# S04-S06 学习笔记

基于 `agents/s04_subagent.py`、`s05_skill_loading.py`、`s06_context_compact.py` 的学习笔记。

---

## S04: Subagent — 上下文隔离

### 核心思想

> "Process isolation gives context isolation for free."

派生一个 child agent，拥有独立的 `messages=[]`，执行完后只返回摘要给 parent。Child 的完整上下文被丢弃，Parent 的上下文保持干净。

```
Parent agent                     Subagent
+------------------+             +------------------+
| messages=[...]   |             | messages=[]      |  ← 全新上下文
|                  |  dispatch   |                  |
| tool: task       | ---------->| while tool_use:  |
|   prompt="..."   |            |   call tools     |
|                  |  summary   |                  |
|   result = "..." | <--------- | return last text |
+------------------+             +------------------+
```

### 关键设计

- Child **不能再派生 subagent**（防递归爆炸）
- Child 和 Parent **共享文件系统**，但不共享对话历史
- 只返回最终文本摘要，child 的所有中间过程对 parent 不可见

### S04 教学版 vs 生产版的差距

| 维度 | s04 教学版 | 生产级方案 |
|------|-----------|-----------|
| Agent 类型 | 固定 1 种 subagent | 多种专业化 agent |
| 创建决策 | 模型只能调 `task` tool | 模型选择合适的 agent 类型 |
| 层级 | 固定 2 层，child 不能嵌套 | 可递归或按需编排 |
| 协作 | 无协作，各自独立执行 | 可共享状态、同步结果 |
| 并发 | 串行 | 可并行执行多个 subagent |

### 生产中的三种演进路径

#### 路径 1：模型选择预定义 Agent 类型

```python
AGENT_REGISTRY = {
    "researcher": {
        "system": "You are a code researcher. Read and analyze, never modify files.",
        "tools": [bash_readonly, read_file],
    },
    "coder": {
        "system": "You are a coder. Implement the described change.",
        "tools": [bash, read_file, write_file, edit_file],
    },
    "reviewer": {
        "system": "You are a code reviewer. Check for bugs and correctness.",
        "tools": [bash_readonly, read_file],
    },
}

# task tool 让模型选择 agent 类型
{"name": "task", "input_schema": {
    "properties": {
        "agent_type": {"enum": ["researcher", "coder", "reviewer"]},
        "prompt": {"type": "string"},
    }
}}
```

谁做什么是模型决定的，但**角色菜单是你定义的**。

#### 路径 2：模型动态定义 Agent 的能力

```python
{"name": "spawn_agent", "input_schema": {
    "properties": {
        "role": {"type": "string"},           # 模型自定义角色
        "instructions": {"type": "string"},    # 模型自定义指令
        "tools": {"type": "array"},            # 模型选择工具集
        "prompt": {"type": "string"},
    }
}}
```

模型可以说"我需要一个只有 read_file 权限的安全审计 agent"——**动态创建专用 agent**。

#### 路径 3：多 Agent 协作

```python
# 编排模式：parent 协调多个 agent 的工作流
plan = [("researcher", "分析代码"), ("coder", "实现功能"), ("reviewer", "审查代码")]
context = ""
for agent_type, subtask in plan:
    result = run_subagent(agent_type, f"{subtask}\nContext:\n{context}")
    context = result
```

### 完全交给模型编排的风险

模型擅长：判断需要什么 agent、拆分子任务、整合结果。

模型不擅长：**资源管理**（无限派生 agent）、**死锁检测**（互相等待）、**失败恢复**、**文件冲突**。

所以生产方案是混合架构：

```
人定义的（硬编码）：
├── Agent 类型注册表
├── 安全约束（递归深度、并发数、超时）
├── 资源限制（最多 N 个 subagent、总 token 预算）
└── 冲突解决策略

模型决定的（动态）：
├── 用哪些 agent
├── 任务怎么拆
├── 每个 agent 的具体指令
└── 结果如何整合
```

**人搭框架定边界，模型在框架内自主决策。**

---

## S06: Context Compact — 无限会话的记忆管理

### 核心思想

> "The agent can forget strategically and keep working forever."

### 三层压缩管道

```
Every turn:
[Layer 1: micro_compact]        ← 静默，每轮执行
  替换旧 tool_result 为 "[Previous: used {tool_name}]"
  只保留最近 3 个 tool_result 的完整内容
        ↓
[Check: tokens > 50000?]
   否 → 继续
   是 → [Layer 2: auto_compact]
          保存完整 transcript 到 .transcripts/
          让 LLM 摘要对话
          用 [summary] 替换所有 messages
        ↓
[Layer 3: compact tool]
  模型主动调用 → 立即触发摘要（同 Layer 2）
```

### Q: LLM 如何实现 Summarize

LLM 做摘要**不是传统的抽取/压缩算法**，而是**生成式摘要**：

```
输入完整文本 → Transformer attention 编码语义 → 用自己的话重新生成更短的文本
```

#### 底层机制

1. **编码阶段** — 所有 input tokens 通过多层 self-attention，建立 token 间的关联权重
2. **生成阶段** — 逐 token 生成摘要，每个 token attend to 所有输入
3. **关键信息浮现** — 高频主题、因果关系、结论性语句获得更高 attention weight

#### Summarize 方法对比

| 方法 | 原理 | LLM 用的 |
|------|------|----------|
| 抽取式 | 从原文选关键句 | 否 |
| 压缩式 | 删减冗余部分 | 否 |
| 生成式 | 理解后重写 | **是** |

#### S06 的实现细节

```python
response = client.messages.create(
    model=MODEL,
    messages=[{"role": "user", "content":
        "Summarize this conversation for continuity. Include: "
        "1) What was accomplished, 2) Current state, 3) Key decisions made. "
        "Be concise but preserve critical details.\n\n" + conversation_text}],
    max_tokens=2000,
)
```

关键设计：
- **结构化指令** — 告诉模型保留什么（accomplished / state / decisions）
- **max_tokens=2000** — 限制输出长度，强制压缩
- **输入截断** — `[:80000]` 避免超过 context window

#### 信息损失是不可避免的

```
原始对话（200K tokens）→ 摘要（2K tokens）→ 压缩率 1%
```

丢失的典型信息：具体文件路径和行号、失败的尝试、精确的错误信息、工具调用完整输出。

所以三层策略的设计：
- **Layer 1** 只丢弃信息量最低的部分（旧 tool_result）
- **Layer 2** 先保存完整 transcript 到磁盘，再压缩工作记忆
- 如果后续需要精确信息，可以用 `read_file` 回翻 transcript

#### 可选的压缩方案

| 方案 | 优点 | 缺点 |
|------|------|------|
| LLM summarize（s06 用的） | 语义理解、灵活 | 有损、需 API 调用 |
| 向量数据库 RAG | 可检索具体细节 | 需额外基础设施 |
| 滑动窗口 | 零损失保留最近内容 | 丢失所有早期上下文 |
| 层级摘要 | 逐级压缩减少损失 | 复杂、多次 API 调用 |

生产中 Claude Code 会结合多种策略——比如用 memory tool 主动记住关键信息，而不是全靠 summarize。

---

## 关键 Takeaway

1. **Subagent 的核心价值是上下文隔离** — 防止长任务污染 parent 的对话历史
2. **生产级 multi-agent 是混合架构** — 人定义框架和约束，模型在框架内自主编排
3. **Summarize 是有损的生成式压缩** — LLM 理解语义后重新表达，不是抽取关键句
4. **三层压缩策略** — 从轻量（替换旧 tool_result）到重量（全对话摘要），渐进压缩
5. **完整记录保存在文件系统** — LLM 只压缩工作记忆，磁盘是永久存储
6. **后续章节的预告** — s09/s10 展开多 agent 协作，s11 自主 agent，s12 git worktree 隔离

---

## 产品级开发的深入考量

### S04 Subagent 生产级考量

#### 1. 递归和资源爆炸

| 维度 | 教学版 | 生产级 |
|------|--------|--------|
| **递归深度** | 硬编码 2 层 | 可配置深度限制 + 全局计数 |
| **并发 subagent** | 串行一个 | 并发上限 + 排队 |
| **Token 预算** | 无限制 | 每个 subagent 分配独立预算 |
| **超时** | 30 轮 safety limit | 时间超时 + 轮数超时 |

```python
# 生产级：全局资源追踪
class AgentResourceTracker:
    total_tokens = 0
    active_agents = 0
    MAX_AGENTS = 5
    MAX_TOTAL_TOKENS = 500000
    MAX_DEPTH = 3
```

#### 2. Subagent 的结果质量

- 教学版只返回最后一段文本 → 可能是无意义的收尾语
- 生产级：强制 subagent 按结构化格式返回（摘要 + 关键发现 + 修改的文件列表）
- 验证 subagent 返回：长度检查、关键词检查、是否回答了原始问题

#### 3. 文件冲突

- Parent 和 Subagent 共享文件系统 → 可能同时修改同一文件
- 生产级：文件锁 或 Subagent 使用独立工作目录（s12 Worktree 方案）

### S05 Skill Loading 生产级考量（补充）

- **Skill 缓存**：避免每次都重新读取 skill 文件
- **Skill 冲突**：两个 skill 给出矛盾的指令怎么办 → 优先级机制
- **Skill 数量**：太多 skill 加载进 system prompt 会挤压对话空间 → 按需加载
- **Skill 版本**：skill 内容更新后，已有会话如何处理

### S06 Context Compact 生产级考量

#### 1. 摘要质量的可靠性

```python
# 教学版：直接信任 LLM 的摘要
summary = response.content[0].text

# 生产级考量：
# - 摘要可能遗漏关键信息 → 让模型先列出 "critical facts" 再摘要
# - 摘要可能产生幻觉 → 对比原文验证（成本高但安全）
# - 不同模型的摘要质量差异大 → 用专门的摘要模型
```

#### 2. Token 计数的准确性

```python
# 教学版：粗略估算
def estimate_tokens(messages): return len(str(messages)) // 4

# 生产级：用 API 的 token 计数
# Anthropic SDK 的 response.usage 提供精确计数
# 或使用 client.count_tokens() API
```

4 字符 ≈ 1 token 在英文下大致成立，但中文/代码/JSON 差异很大，可能差 2-3 倍。

#### 3. 压缩时机

- **太早压缩**：丢失了还在用的上下文
- **太晚压缩**：API 调用已经超长，浪费成本
- 生产级：基于精确 token 计数 + 预测下一轮增长量来决定

#### 4. Transcript 存储

- `.transcripts/` 会无限增长 → 定期清理或归档
- 敏感信息可能在 transcript 中（API 密钥、密码等）→ 脱敏处理
- 多会话并发时 transcript 文件命名冲突 → 加入 session_id
