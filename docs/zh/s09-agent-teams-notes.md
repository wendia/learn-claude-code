# S09 Agent Teams 学习笔记

基于 `agents/s09_agent_teams.py` 的学习笔记。

---

## Q1: 模型如何自主生成 team？

**Lead agent 通过 tool_use 自主决定生成队友**，人类只输入一句话，拆分任务、决定几个 teammate、分配角色和 prompt，全是模型做的。

```
用户输入: "帮我重构认证模块并写测试"
    ↓
Lead agent 看到 spawn_teammate 在 TOOLS 列表里
    ↓
模型自主决定调用:
    tool_use: spawn_teammate(name="alice", role="coder", prompt="重构auth模块")
    tool_use: spawn_teammate(name="bob", role="tester", prompt="写auth测试")
    ↓
TEAM.spawn() 被调用 → 启动新线程 → 每个线程跑独立的 agent_loop
```

### 与 s04 Subagent 的区别

```
s04 Subagent:
    Lead 调用 spawn → 子agent执行 → 返回结果 → 子agent销毁
    (同步，一次性，函数调用语义)

s09 Teammate:
    Lead 调用 spawn_teammate → 队友启动 → 持续运行，可收发消息 → 空闲等待 → 再次被激活
    (异步，持久化，独立线程)
```

关键区别：teammate **不会执行完就销毁**，而是变成 `idle` 状态，可以通过 inbox 被再次激活。

---

## Q2: threading 库

Python 标准库，提供**多线程**能力 — 让多段代码在同一进程内并发运行。

```python
thread = threading.Thread(
    target=self._teammate_loop,    # 线程执行的函数
    args=(name, role, prompt),     # 传入参数
    daemon=True,                   # 主进程退出时自动终止
)
thread.start()  # alice 的 agent_loop 开始在后台运行
```

### Python 线程的局限：GIL

Python 有 **GIL（全局解释器锁）**，同一时刻只有一个线程能执行 Python 字节码：

```
适合：I/O 密集型（等待 API 响应、读写文件）  ← s09 就是这种场景
不适合：CPU 密集型（大量计算）               ← 用 multiprocessing 代替
```

s09 中每个 teammate 大部分时间在等待 API 响应（I/O），GIL 不是瓶颈。

---

## Q3: multiprocessing 与 CPU 密集型任务

`multiprocessing` 也是标准库，启动**独立的 Python 进程**，每个进程有自己的内存空间和 GIL。

| 对比 | threading | multiprocessing |
|------|-----------|-----------------|
| 内存空间 | 共享（同一进程） | 隔离（各自独立） |
| GIL | 受限 | 不受限（每个进程有自己的 GIL） |
| 启动开销 | 轻（微秒级） | 重（毫秒级） |
| 通信方式 | 直接共享变量（需加锁） | Queue / Pipe / 共享内存 |
| 适合 | I/O 密集型 | CPU 密集型 |

**CPU 密集型** = CPU 大部分时间在计算而不是等待：图像处理、视频编码、科学计算、模型训练。

**I/O 密集型** = CPU 大部分时间在等外部响应：API 调用、读写磁盘、网络请求。Agent 场景几乎全是 I/O 密集型。

---

## Q4: teammate_loop 和 agent_loop 可以整合

两者核心骨架几乎一样，差异只在：

| 差异点 | agent_loop (lead) | _teammate_loop (teammate) |
|--------|-------------------|---------------------------|
| 循环方式 | `while True`（无上限） | `for _ in range(50)`（有上限） |
| system prompt | 固定（lead 角色） | 动态生成（含 name + role） |
| tools 列表 | 9 个（含 spawn/broadcast） | 6 个（只有基础 tool + 消息） |
| tool dispatch | 字典 | if-else 方法 |

可以合并为带参数的通用函数，但**教程故意不合并**，让两个角色各自可读。教学代码优先可读性。

---

## Q5: agent 层级 — 2-3 层是甜区

### 为什么 2 层通常最优

**协调成本随层级指数增长：**

```
2 层: Lead → 3 个 teammate，通信路径 3 条
3 层: Lead → 2 Coordinator → 6 Worker，通信路径 8 条
```

**LLM 的信息传递失真：**

```
Lead: "修改 auth 模块的密码验证逻辑"
  ↓ Coordinator 理解后转述
Worker: "把 bcrypt 换成 argon2"  ← 可能完全不是 Lead 的意思
```

每经过一层 LLM "翻译"，意图就损失一些。

### 3 层仅在所有条件满足时值得

1. 任务有天然的两级分解
2. 子任务之间高度独立
3. 中间层有明确的专业角色（不只是转发消息）

**核心结论：加层不如加拆分粒度。横向扩展（更多 teammate）几乎总是优于纵向加深。**

---

## Q6: 如何把任务拆更细

### 好拆分的标准

```
✅ 单文件或少数相关文件（1-3个）
✅ 目标明确到可以验证
✅ 10-15 轮内能完成
✅ 不依赖其他 teammate 的中间产物
```

### 拆分的四个维度

| 维度 | 拆法 |
|------|------|
| 按文件 | 每个文件/文件组一个 teammate |
| 按操作类型 | 改类型、改配置、改测试 分开 |
| 按阶段 | schema → API → 测试，串行执行 |
| 按读写 | subagent 做调研（只读），teammate 做修改（读写） |

### 经验公式

```
任务数 = 需要修改的独立文件组数
粒度单位 = 一个文件（组）的一个完整功能变更
```

不够细就在单位内描述更具体的要求，而不是把一个文件的工作拆给多个 teammate。

---

## Q7: 任务分配中人和模型的分工

### 模型做的

- 看代码后决定怎么拆
- 决定生成几个 teammate
- 写每个 teammate 的 prompt
- 决定执行顺序（并行/串行）

### 人做的（通过 system prompt 提前写好原则）

```python
SYSTEM = """When given a complex task:
1. First spawn a read-only subagent to survey the codebase
2. Split work by file group (1 teammate per file group)
3. Each teammate's prompt must include specific files and verification conditions
4. Do NOT split work on the same file across teammates
"""
```

默认让模型自主拆，**只在明显不对时纠正**。纠正的经验再沉淀回 system prompt：

```
迭代闭环：模型拆错 → 人纠正 → 规则加进 prompt → 下次自动做对
```

---

## Q8: 模型执行后纠错应该调整什么

### 三层纠错，从快到慢

**第 1 层：当场纠正**（即时，本次对话）

直接在对话中告诉 lead agent。只影响当前对话。

**第 2 层：改 prompt / tool description**（持久，影响所有后续对话）

| 错误类型 | 改什么 |
|----------|--------|
| 拆分策略错 | System prompt 的拆分原则 |
| 文件操作错 | Tool description |
| 角色定义错 | spawn 时的 role prompt 模板 |
| 协调流程错 | System prompt 的执行流程 |

**第 3 层：改代码逻辑**（硬编码防护）

prompt 解决不了的问题，在代码层面拦截（文件锁、轮次限制等）。

### 决策流程

```
偶发错误 → 当场纠正，观察
再犯 → 系统性的 → prompt 能描述清楚？
  能 → 改 system prompt / tool description
  不能 / 仍犯 → 代码层面强制拦截
```

**核心原则：prompt 管"应该怎么做"，代码管"不允许怎么做"。Guardrails > Instructions。**

---

## Q9: 人的当场纠正可能导致模型走偏

### 风险来源

模型没有能力判断"用户的纠正是否正确"。用户是最高权威，模型不会质疑。

| 纠正类型 | 风险 |
|----------|------|
| 范围纠正（缩小范围） | 低 |
| 顺序纠正 | 中 |
| 方案纠正 | 高 |
| 否定模型判断 | 很高 |

### 防御机制

1. **让模型回嘴** — 执行前先说原方案理由和新方案风险，用户二次确认
2. **纠正范围隔离** — 只影响出问题的 teammate，不全部重来
3. **可回滚** — 每个阶段自动 git commit，发现错了可以 revert
4. **纠正日志** — 记录每次人类介入，方便回溯

### 最本质的解法

提高人发出纠正前的信息量：

```
❌ 看到模型在做 → 觉得不对 → 立即纠正（信息不足的直觉反应）
✅ 看到模型在做 → 觉得不对 → 先问"为什么这样拆" → 理解后再决定
```

TodoWrite（s03）的价值：**让人看到完整计划后再介入，而不是执行中凭片段冲动纠正。**

---

## Q10: 0→1 阶段的 agent 工作流

### 为什么 todo 计划在 0→1 阶段不管用

```
成熟项目：需求明确 → 文件清楚 → 拆 todo 自然
0→1 项目：需求模糊 → 技术未定 → 架构没有 → 文件不存在
```

### 正确的四阶段流程

**Phase 1：对话探索（消除不确定性）**

```
"我想做 X，帮我分析：核心功能最小集、技术选型决策点、最大不确定性"
```

用 agent 的对话能力，不是执行能力。

**Phase 2：Spike 验证（原型期）**

```
"验证 FastAPI + SQLite 能否跑通最简 CRUD，不超过 50 行"
```

一次性代码，验证技术可行性，做完就扔。

**Phase 3：定架构（决策期）**

```
"基于 spike 结果，定义项目结构：目录布局、核心模型、API 列表。不写代码，只输出结构文档"
```

**Phase 4：才开始 todo 和执行**

这时候 todo 才有意义——每条都具体、可验证、基于已确定的架构。

### 关键心智模型

```
不确定性高 → 用对话能力（探索、分析、对比）
不确定性中 → 用执行能力做 spike（验证、原型）
不确定性低 → 用工程能力（todo、teammate、完整实现）
```

---

## Q11: 使用痛点转化为 agent 开发切入点

| 使用痛点 | agent 产品切入点 | 核心机制 |
|----------|-----------------|---------|
| 0→1 不知道怎么拆 | **需求探索 agent** | 状态机：explore → spike → decide → implement |
| brief todo 没法发现问题 | **计划审查 agent** | 每条 todo 必须有目标文件、验证条件、预估轮次 |
| 人的纠正可能是错的 | **纠正缓冲 agent** | 模型先说理由和风险，用户二次确认 |
| 拆分质量不稳定 | **拆分校验器** | 规则：同文件不分多人、测试和源码同组、无环依赖 |
| 执行中不知道进展 | **实时看板 agent** | 监听 inbox + config，实时渲染进度 |
| 高不确定性时直接执行 | **阶段门禁** | 检测模糊词，强制回到探索 |

### 市场定位

```
现有 coding agent → 优化"执行阶段"的效率，假设用户知道要做什么
痛点切入点       → 优化"决策阶段"的质量，假设用户还不知道要做什么
两者互补，不竞争
```

---

## Q12: 通过修改文件让 agent 重新读取和推理

### 为什么改文件比 chat 纠正更好

```
Chat 纠正: 自然语言 → 模型理解 → 执行（可能理解错）
改文件纠正: 你直接改 → 模型 diff 发现差异 → 无歧义
```

**文件是精确的，自然语言是模糊的。**

### 三种实现方案

1. **手动触发**：改完文件后说 "plan 更新了"，agent 重新读取
2. **file watcher**：自动检测文件变化，注入消息到 agent loop
3. **diff 驱动**：agent 看到具体改了什么（unified diff），理解意图后调整

### 可以协作的文件类型

| 文件 | 作用 |
|------|------|
| plan.md | 计划（人和 agent 都可改） |
| constraints.md | 约束（只有人改，agent 只读） |
| decisions.md | 决策记录（agent 写，人审阅） |
| tests/test_*.py | 测试用例（人写，agent 让实现通过） |
| .agent/constraints.yaml | 行为规则（人改，agent 遵守） |

### 协作模式的演进

```
Level 1: 纯 chat — 自然语言模糊，上下文丢失
Level 2: chat + 文件审查 — 精确，可 git 追踪
Level 3: 文件即接口 — plan 是合同，代码是交付物，测试是验收标准
```

---

## Q13: Level 3 在 Claude Code 中的实现

**大部分已内置**，只需少量配置：

| Level 3 所需 | Claude Code 现状 | 要做的 |
|-------------|-----------------|--------|
| 读写文件 | ✅ 内置 | 无 |
| 持久规则 | ✅ copilot-instructions.md | 写 1 个文件 |
| 约束文件 | ✅ 能读，需 prompt 引导 | 写 constraints.md |
| 计划文件 | ✅ 能读写 | 约定 docs/plan.md |
| 自动检测变化 | ❌ 不内置 | 说一句"更新了"触发 |
| Skill 封装 | ✅ 内置 | 可选写 SKILL.md |

**总工作量：创建 2-3 个 markdown 文件 + 一次 copilot-instructions.md。不需要写代码。**

---

## 产品级开发的深入考量

### 1. MessageBus 的可靠性

| 维度 | 教学版 | 生产级 |
|------|--------|--------|
| 存储 | JSONL 文件追加 | 消息队列（Redis Stream / RabbitMQ） |
| 并发 | 无锁 | 文件锁或原子操作 |
| 消息丢失 | read 后清空，崩溃则丢失 | ACK 机制，消费确认后才删除 |
| 顺序保证 | 文件内有序 | 分布式场景需要序列号 |

### 2. Teammate 生命周期管理

- **僵尸线程**：teammate 的 API 调用卡住 → 线程永不结束 → 需要超时 watchdog
- **资源泄漏**：每个 teammate 占一个线程 + 一个 API 连接 → 需要线程池限制
- **优雅关闭**：s10 会引入 shutdown 协议，但教学版没有处理线程中断

### 3. 文件冲突

多个 teammate 同时写同一个文件 → 后写的覆盖先写的。解决方案：
- 文件锁（简单）
- 每个 teammate 隔离工作目录 + 最后合并（s12 worktree）
- 写前读后比对，发现冲突报告给 lead

### 4. Token 成本爆炸

```
Lead: 每轮发完整 messages
Alice: 每轮发完整 messages（独立的）
Bob: 每轮发完整 messages（独立的）

3 个 agent 各跑 10 轮 ≈ 30 次 API 调用
如果平均每次 5000 input tokens → 150K tokens
```

成本随 teammate 数量线性增长。需要对每个 teammate 设置 token 预算。

### 5. 可观测性

```python
# 生产级需要追踪：
{
    "team_id": "team_abc",
    "teammate": "alice",
    "round": 5,
    "tool_called": "edit_file",
    "files_modified": ["src/auth.py"],
    "tokens_used": 3200,
    "inbox_messages_processed": 1,
    "status": "working",
    "elapsed_ms": 4500,
}
```

用于：调试 teammate 间协作问题、成本分析、死锁检测。

---

## 关键 Takeaway

1. **模型自主组建 team** — 拆分任务、分配角色、生成 prompt 全是模型决策
2. **2 层是甜区** — 横向扩展优于纵向加深，加层不如加拆分粒度
3. **拆分粒度 = 一个文件组的一个完整功能** — 不要把一个文件的工作拆给多人
4. **纠错三层：当场说 → 改 prompt → 改代码** — Guardrails > Instructions
5. **人的纠正也会出错** — 让模型有反驳权但没否决权
6. **0→1 阶段先探索后执行** — 不确定性高时用对话，不确定性低时才用工程能力
7. **文件即接口 > chat 纠正** — 精确、可追踪、无歧义
8. **使用痛点就是开发切入点** — 优化决策阶段而非执行阶段，市场空白
