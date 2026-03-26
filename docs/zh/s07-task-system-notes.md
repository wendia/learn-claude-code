# S07 Task System 学习笔记

基于 `agents/s07_task_system.py` 的学习笔记。

---

## 核心思想

> "State that survives compression — because it's outside the conversation."

任务持久化为 JSON 文件，存在 `.tasks/` 目录。不依赖对话历史，context compact 或进程重启后都能恢复。

---

## Q1: Task System 和 TodoManager、Subagent 的关系

三者是同一条演进线上的不同阶段：

```
s03 TodoManager → s04 Subagent → s07 Task System
  (内存状态)        (上下文隔离)     (持久化 + 依赖图)
```

### 核心差异

| | TodoManager (s03) | Subagent (s04) | Task System (s07) |
|---|---|---|---|
| **解决什么** | 模型忘了自己在做什么 | 子任务污染主对话上下文 | 对话压缩后状态丢失 |
| **状态存在哪** | Python 对象（内存） | 无独立状态 | JSON 文件（磁盘） |
| **生命周期** | 随进程死亡而丢失 | 执行完即丢弃 | **永久存在** |
| **能否跨会话** | ❌ | ❌ | ✅ |
| **任务间关系** | 无（平铺列表） | 无（独立子任务） | **有依赖图** |

### 三层可以组合使用

```
Task System（磁盘，跨会话）
    ↓ 定义大的 milestones 和依赖
TodoManager（内存，单任务内）
    ↓ 在单个 task 内拆分详细步骤
Subagent（隔离执行）
    ↓ 执行具体子任务，不污染主上下文
```

**Task System 是战略层（持久），TodoManager 是战术层（临时），Subagent 是执行层（隔离）。**

---

## Q2: Task System 是否需要提前生成

不需要。Task 是**运行时由模型自己创建和管理的**。

```
用户: "重构认证模块，然后更新路由，最后跑测试"
      ↓
模型第 1 轮: task_create × 3 → 创建三个任务
模型第 2 轮: task_update → 设置依赖 blockedBy
模型第 3 轮: task_update → status="in_progress"，开始工作
      ...
模型第 N 轮: 所有 task completed
```

`.tasks/` 一开始是空的，模型通过 tool 逐步创建和推进。

**真正的价值在"恢复"**：context compact 或进程重启后，模型调 `task_list` 就能恢复全局状态。磁盘上的 JSON 文件就是长期记忆。

---

## Q3: Task System 的生产级考量

s07 是最简教学实现，生产级是一个正经的工程问题。

### 教学版的简陋之处

```python
# 线性扫描所有文件查依赖，无索引、无事务、无并发控制、无环检测
def _clear_dependency(self, completed_id):
    for f in self.dir.glob("task_*.json"):  # 遍历所有
        task = json.loads(f.read_text())     # 每次读磁盘
```

### 生产级需要考虑的维度

| 维度 | 教学版 (s07) | 生产级需要 |
|------|-------------|-----------|
| 存储 | JSON 文件，全读全写 | 数据库，索引查询 |
| 依赖图 | 列表遍历，无环检测 | DAG 拓扑排序，环检测 |
| 并发 | 单线程，无锁 | 文件锁/数据库事务 |
| 调度 | 模型自己决定 | 优先级、关键路径 |
| 失败恢复 | 无 | 重试、回滚、补偿 |
| 可观测性 | 文本打印 | 状态机日志、耗时统计 |

### Agent 场景下的特殊之处

但不需要做得像 Jira/Airflow 那么复杂：

1. **消费者是 LLM** — 不需要 UI、搜索、标签
2. **规模小** — 5-20 个任务，不是 10 万个
3. **LLM 自带调度智能** — 看到依赖图后能自己判断顺序
4. **核心价值是持久化和恢复** — 不是高性能

**重心在：Schema 设计、与 LLM 的接口设计、恢复可靠性、防模型误操作。**

---

## Q4: LLM 是否更了解自己适合的接口

是，也不完全是。

### 模型的"偏好"（训练形成的）

**容易用好的接口：**
- CRUD 动词（create / get / update / list）
- 扁平参数（`task_id`, `status`）
- 返回完整 JSON 对象
- 枚举值限定选项

**容易用错的接口：**
- 需要记住之前调用的返回值（跨调用状态依赖）
- 复杂的状态机转换规则
- 选项过多的 tool

### 模型不知道自己的局限

1. 不知道第 15 轮后会忘记第 3 轮的 task_id
2. 不知道返回值太长自己会忽略细节
3. 不知道 tool 太多会降低选择质量

**实践：把模型当 user testing 来做，观察它的调用错误来反推接口问题。模型的错误会告诉你"什么接口不行"。**

---

## Q5: 长期使用后重构是否容易

### 好消息：比传统系统简单

```
传统系统: 改接口 → 改所有调用方代码 → 改文档 → 改测试 → 迁移数据
Agent:    改 tool schema + handler → 改 system prompt → 完了
```

模型不需要"升级客户端"，下一轮自动用新接口。

### 难点：数据迁移和语义漂移

| 改什么 | 难度 | 原因 |
|--------|------|------|
| 加新 tool | 低 | 模型自动发现 |
| 改参数名 | 低 | 模型看 schema |
| 改底层存储 | 低 | 模型不关心 |
| 改状态流转规则 | **中** | 模型可能按旧规则调用 |
| 删 tool | **中** | prompt 还提到就混乱 |
| 同名 tool 改语义 | **高** | 最危险，出隐蔽 bug |

### 降低风险的实践

**1. Tool 语义设计成不可变的：**

```python
# ❌ 语义模糊，以后改了模型不知道
"task_update"

# ✅ 动作明确，不会歧义
"task_set_status"
"task_add_dependency"
"task_remove_dependency"
```

**2. 读取时做兼容：**

```python
def _load(self, task_id):
    task = json.loads(path.read_text())
    task.setdefault("priority", "medium")  # 新字段用默认值
    return task
```

**3. 重构检查清单：**
- □ 改了 tool schema
- □ 改了 handler
- □ 改了 system prompt 中的相关描述
- □ 改了 few-shot 示例
- □ 旧数据兼容处理

---

## Q6: DAG 依赖图是否是最优解

DAG 不是万能的，有明确的适用边界。

### DAG 何时爆炸

| 问题 | 说明 |
|------|------|
| **边数爆炸** | 50 个任务最多 1225 条边，模型管不过来 |
| **依赖链过深** | 20 层串行无法并行，一个失败全部阻塞 |
| **认知负担** | 模型看到 10+ 个互相依赖的任务就接近极限 |

### 替代方案

#### 方案 1：层级分解（最实用）

```
Epic: 搭建用户管理系统
├── Phase 1: 后端基础（task A, B, C）
├── Phase 2: 权限和 API（task D, E）
└── Phase 3: 前端 + 部署（task F, G）
```

Phase 之间有粗粒度顺序，Phase 内部 3-5 个 task。**复杂度从 O(n²) 降到每层 O(k)。**

#### 方案 2：规则基调度（不用依赖图）

```python
# 在 system prompt 里定义规则，而非显式图
"数据库 task 优先于 API task"
"前端 task 等所有后端 API 完成后再开始"
```

更灵活但依赖模型判断力。

#### 方案 3：Milestone + 自由排序

```
Milestone 1: "后端 API 可用" → 包含 task A, B, C（无互相依赖）
Milestone 2: "前端可登录" → 前置：Milestone 1
```

只在 milestone 之间有依赖，内部不限制顺序。

### 推荐

| 复杂度 | 方案 |
|--------|------|
| < 10 task | 平铺列表或简单 DAG（s07 够用） |
| 10-50 task | **层级分解**（Phase → Task） |
| 50+ task | Milestone + 规则 + 自由排序 |
| 超复杂 | 用成熟项目管理工具，agent 只负责执行 |

**核心原则：图的复杂度不应超过模型的认知能力。如果 DAG 大到模型看了会犯错，就分层裁剪——只展示当前相关的部分。和给人用 Jira 一样，你看当前 sprint 的 10 个 ticket 就够了。**

---

## Q7: Task System 的行业定位

### 不是最优解，是基础模式

| 阶段 | 方案 | 代表 |
|------|------|------|
| 最基础 | JSON 文件（s07） | 教学/原型 |
| 框架级 | 状态图 + checkpoint | LangGraph |
| 协议级 | MCP 标准化 tool 协议 | Anthropic MCP |
| 平台级 | 平台托管 agent 状态 | Claude Agent、OpenAI Agents SDK |

### 确定在发展的方向

1. **MCP 替代手写 tool** — Task System 做成标准化 MCP server
2. **平台接管基础设施** — IDE agent 内建 task tracking
3. **Multi-agent 框架成熟** — CrewAI/AutoGen/LangGraph 内置任务分配
4. **Memory 层标准化** — 短期/长期/工作记忆统一架构

### 但核心概念不过时

不管框架怎么变：
- 状态不能只存在对话里
- 任务间有依赖就需要 DAG（或替代方案）
- 持久化 + 恢复是刚需
- Tool 接口设计原则不随框架变化

**教程定位是"理解引擎原理"。学完后应该用成熟框架，但不懂原理用框架也会踩坑。**

---

## 关键 Takeaway

1. **Task System 解决的是"对话之外的持久状态"** — 文件系统就是 LLM 的长期记忆
2. **三层架构可组合** — Task（战略）+ Todo（战术）+ Subagent（执行）
3. **接口设计比算法更关键** — 消费者是 LLM，用 user testing 思维迭代
4. **语义漂移是最大重构风险** — Tool 语义要不可变，加新的而不是改旧的
5. **DAG 有认知上限** — 超过模型处理能力就分层裁剪
6. **原理不过时，实现会被框架替代** — 理解 why 比记住 how 更有价值

---

## 产品级开发的深入考量

### 1. 数据完整性

| 维度 | 教学版 | 生产级 |
|------|--------|--------|
| **写入** | 直接 `write_text` | 原子写入（tmp + rename）防崩溃损坏 |
| **读取** | 无 schema 校验 | JSON Schema 校验 + 版本兼容 |
| **并发** | 无锁 | 文件锁 或 数据库事务 |
| **备份** | 无 | 定期快照 + 操作日志 |

```python
# 教学版
path.write_text(json.dumps(task, indent=2))

# 生产级：原子写入
tmp = path.with_suffix('.tmp')
tmp.write_text(json.dumps(task, indent=2))
tmp.rename(path)  # 原子操作，不会写一半
```

### 2. 依赖图的正确性保证

- **环检测**：教学版没有。模型可以创建 A→B→C→A 的循环依赖导致永远无法推进
- **孤儿任务**：依赖的任务被删除了，blockedBy 里引用失效
- **cascade 行为**：删除一个任务时，依赖它的任务怎么处理

```python
# 生产级：创建/更新依赖时检测环
def _detect_cycle(self, task_id, new_blocked_by):
    visited = set()
    def dfs(tid):
        if tid in visited: return True  # 环！
        visited.add(tid)
        task = self._load(tid)
        for dep in task.get("blockedBy", []):
            if dfs(dep): return True
        return False
    for dep_id in new_blocked_by:
        if dfs(dep_id): raise ValueError("Circular dependency")
```

### 3. 任务状态机

```
pending ──→ in_progress ──→ completed
   │              │              │
   └──→ cancelled ←──────────────┘
         (任何状态都可以取消)
```

教学版只有 3 个状态，生产级可能需要：
- `blocked` — 有未完成的依赖
- `cancelled` — 被取消
- `failed` — 执行过程中失败
- `paused` — 暂停

### 4. 多会话并发

```
会话 A: task_update(id=1, status="in_progress")
会话 B: task_update(id=1, status="completed")
# 谁赢？
```

- 文件级 JSON 方案几乎无法处理并发 → 迁移到 SQLite/Postgres
- 或者：每个会话只能操作自己创建的任务

### 5. Task 的可观测性

```python
# 生产级 task 需要更多元数据
{
    "id": 1,
    "subject": "重构认证模块",
    "status": "completed",
    "created_at": "2026-03-25T10:00:00Z",
    "started_at": "2026-03-25T10:01:00Z",
    "completed_at": "2026-03-25T10:15:00Z",
    "duration_s": 840,
    "rounds_taken": 12,
    "tokens_used": 45000,
    "files_modified": ["src/auth.py", "tests/test_auth.py"],
    "session_id": "sess_abc123",
}
```

用于：计费、性能分析、回溯审计。

### 6. 与外部系统集成

生产级 Task System 可能需要与外部工具双向同步：
- GitHub Issues → 自动创建 agent task
- Agent task completed → 更新 Jira ticket
- Task 日志 → 推送到 Slack/Teams
- 这些是 MCP 正在解决的标准化问题
