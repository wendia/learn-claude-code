# S03 TodoWrite 学习笔记

基于 `agents/s03_todo_write.py` 的学习笔记。

---

## 核心思想

> "The agent can track its own progress — and I can see it."

给模型一个 `todo` 工具，让它自行规划和追踪多步任务。配合 nag reminder 机制，确保模型不会忘记更新进度。

---

## Q1: 为什么 `input_schema` 要单独定义，不能跟 Python 函数共用？

### 根本原因：面向不同消费者

| | `input_schema` | Python 函数签名 |
|---|---|---|
| **消费者** | Claude 模型（远端 API） | 本地 Python 解释器 |
| **格式** | JSON Schema（跨语言标准） | Python 语法 |
| **传输方式** | 序列化为 JSON 发送到 API | 本地调用 |

模型不知道你的 Python 代码长什么样，它只看 JSON Schema 来决定传什么参数。这是 API 协议设计——跟编程语言无关，Java/Go/Rust 客户端用同一套 schema。

### 消除重复定义的常见方案

#### 方案 1：自定义装饰器（inspect 推导）

```python
import inspect, typing

def tool(description: str):
    def decorator(func):
        hints = typing.get_type_hints(func)
        sig = inspect.signature(func)
        properties = {}
        required = []
        type_map = {str: "string", int: "integer", float: "number", bool: "boolean"}
        for name, param in sig.parameters.items():
            properties[name] = {"type": type_map.get(hints.get(name), "string")}
            if param.default is inspect.Parameter.empty:
                required.append(name)
        func._tool_def = {
            "name": func.__name__,
            "description": description,
            "input_schema": {"type": "object", "properties": properties, "required": required},
        }
        return func
    return decorator

@tool("Run a shell command.")
def bash(command: str) -> str: ...

TOOLS = [f._tool_def for f in [bash]]
```

**优点**：零依赖，函数签名是唯一 source of truth。  
**缺点**：复杂类型（嵌套对象、enum、数组）需要额外处理。

#### 方案 2：Pydantic 模型

```python
from pydantic import BaseModel

class BashInput(BaseModel):
    command: str

# Pydantic 自动生成 JSON Schema
schema = BashInput.model_json_schema()
# → {"properties": {"command": {"type": "string"}}, "required": ["command"], "type": "object"}
```

**优点**：原生支持复杂类型、校验、嵌套。  
**缺点**：多一个数据类定义。

#### 方案 3：Anthropic 官方 `@beta_tool` 装饰器（SDK v0.86+）

```python
import anthropic

@anthropic.beta_tool
def bash(command: str) -> str:
    """Run a shell command."""
    return subprocess.run(command, ...)

@anthropic.beta_tool
def read_file(path: str, limit: int = None) -> str:
    """Read file contents."""
    return Path(path).read_text()

# 直接传给 API — 无需手写 schema
response = client.messages.create(
    model=MODEL, messages=messages,
    tools=[bash, read_file],    # ← 直接传函数对象
)
```

SDK 自动从函数签名推导出 JSON Schema：

```json
// bash.to_dict() 自动生成：
{
  "name": "bash",
  "description": "Run a shell command.",
  "input_schema": {
    "type": "object",
    "properties": {
      "command": {"title": "Command", "type": "string"}
    },
    "required": ["command"]
  }
}
```

**优点**：官方支持、零重复、自动处理 optional 参数。  
**缺点**：还在 beta 阶段，API 可能变化。

### 方案对比

| 方案 | 依赖 | 复杂类型 | 维护成本 |
|------|------|---------|---------|
| 手写 JSON Schema | 无 | 手动 | 每个 tool 写两遍 |
| 自定义装饰器 | 无 | 需额外处理 | 一次实现，后续零成本 |
| Pydantic | pydantic | 原生支持 | 多一个 Model 类 |
| `@anthropic.beta_tool` | anthropic SDK | 自动推导 | 最小，官方维护 |

### 为什么 s03 没用自动生成？

教学代码，故意展示底层原理。生产项目应该选择上述方案之一消除重复。

---

## Q2: TodoManager 如何支持 Multi-step Tasks

### 整体架构

```
+----------+      +-------+      +---------+
|   User   | ---> |  LLM  | ---> | Tools   |
|  prompt  |      |       |      | + todo  |
+----------+      +---+---+      +----+----+
                      ^               |
                      |   tool_result |
                      +---------------+
                            |
                +-----------+-----------+
                | TodoManager state     |
                | [ ] task A            |
                | [>] task B  ← doing   |
                | [x] task C            |
                +-----------------------+
                            |
                if rounds_since_todo >= 3:
                  inject <reminder>
```

### 三个状态

| 状态 | 标记 | 含义 |
|------|------|------|
| `pending` | `[ ]` | 待办 |
| `in_progress` | `[>]` | 正在执行（同一时间最多 1 个） |
| `completed` | `[x]` | 已完成 |

### 关键约束

```python
if in_progress_count > 1:
    raise ValueError("Only one task can be in_progress at a time")
```

强制模型 **一次只做一件事**，防止并行跳跃。

### 工作流程示例

假设用户输入："创建一个 Flask API，包含 /users 和 /items 两个路由"

**Round 1 — 模型规划任务：**
```
模型调用 todo tool:
[>] #1: 创建项目结构和 app.py
[ ] #2: 实现 /users 路由
[ ] #3: 实现 /items 路由
[ ] #4: 测试所有路由
```

**Round 2 — 模型执行第一步：**
```
模型调用 bash: mkdir -p src && touch src/app.py
模型调用 write_file: 写入 Flask 初始代码
模型调用 todo tool:
[x] #1: 创建项目结构和 app.py
[>] #2: 实现 /users 路由
[ ] #3: 实现 /items 路由
[ ] #4: 测试所有路由
(1/4 completed)
```

**Round 3-5 — 逐步完成：**
```
...不断推进...
[x] #1: 创建项目结构和 app.py
[x] #2: 实现 /users 路由
[x] #3: 实现 /items 路由
[x] #4: 测试所有路由
(4/4 completed)
```

### Nag Reminder 机制

```python
rounds_since_todo = 0 if used_todo else rounds_since_todo + 1
if rounds_since_todo >= 3:
    results.insert(0, {"type": "text", "text": "<reminder>Update your todos.</reminder>"})
```

如果模型连续 3 轮没更新 todo，就注入一条提醒。这句话作为 `user` 消息的一部分发送，模型会"看到"并回想起要更新进度。

**为什么需要 nag？**
- 模型可能沉浸在执行中忘记更新状态
- 没有状态更新，用户无法看到进度
- 提醒让模型保持 "计划-执行-汇报" 的节奏

### 注入位置的巧妙之处

```python
results.insert(0, {"type": "text", "text": "<reminder>..."})
messages.append({"role": "user", "content": results})
```

reminder 插入到 `tool_result` 列表的最前面，作为 user message 的一部分。API 要求 tool_result 必须跟在 assistant 的 tool_use 之后，而 text 类型可以混在同一个 user turn 里。

---

## S03 相比 S02 的变化

| 变化点 | 说明 |
|--------|------|
| 新增 `TodoManager` 类 | 结构化的状态管理，模型通过 tool 读写 |
| 新增 `todo` tool | 让模型有能力规划和追踪进度 |
| Nag reminder | 注入提醒，防止模型忘记更新状态 |
| System prompt 变化 | 指示模型 "Mark in_progress before starting, completed when done" |

核心 agent loop 结构不变，只是增加了状态追踪层。

---

## Q3: 用户如何介入 Todo 的生成阶段

当前 s03 中，用户无法介入——todo 完全由模型自主创建和更新。一旦发出请求，就进入 `agent_loop` 的 while 循环直到模型自己停止。

### 三种介入方案

#### 方案 1：Plan → Confirm → Execute（规划确认制）

```python
# 阶段 1：只让模型规划
messages.append({"role": "user", "content": 
    query + "\n\nFirst, create a todo plan. Do NOT execute yet."})
response = client.messages.create(..., tools=[TODO_TOOL_ONLY])  # 只给 todo tool

# 阶段 2：展示计划，等用户确认
print(TODO.render())
confirm = input("Proceed? (y/n/edit): ")

# 阶段 3：正常执行
messages.append({"role": "user", "content": "Plan approved. Execute now."})
```

#### 方案 2：每步确认（Human-in-the-loop）

```python
for block in response.content:
    if block.type == "tool_use":
        print(f"Model wants to run: {block.name}({block.input})")
        confirm = input("Allow? (y/n): ")
        if confirm == "n":
            results.append({..., "content": "User rejected.", "is_error": True})
            continue
        output = handler(**block.input)
```

#### 方案 3：权限分级（Claude Code 的实际做法）

```python
AUTO_APPROVE = {"todo", "read_file"}       # 低风险：自动执行
NEEDS_CONFIRM = {"bash", "write_file"}     # 高风险：需确认
```

### 方案对比

| 方案 | 用户控制力 | 执行效率 | 适用场景 |
|------|-----------|---------|---------|
| s03 原版 | 无 | 最高 | 可信环境、低风险任务 |
| Plan → Confirm | 中 | 中 | 重要任务，先审计划再执行 |
| 每步确认 | 最高 | 最低 | 高风险操作 |
| 权限分级 | 灵活 | 高 | **生产环境首选** |

---

## Q4: 模型是如何理解和拆分任务的

模型拆分任务的能力看似"魔法"，实际上有多个可控的杠杆。

### 杠杆 1：System Prompt（最直接）

```python
# ❌ 过于简略 — 模型自由发挥，质量不稳定
SYSTEM = "Use the todo tool to plan multi-step tasks."

# ✅ 定义拆分标准
SYSTEM = """...
## Task Planning Rules
1. Before executing, ALWAYS create a todo plan first.
2. Break tasks into 3-7 atomic steps, each independently verifiable.
3. Decomposition strategy:
   - Separate research (read) from action (write)
   - Put validation/testing as explicit steps
   - Order by dependency
4. Each item is a single concrete action, not a vague goal.
   BAD:  "Set up the project"
   GOOD: "Create src/app.py with Flask app factory"
"""
```

### 杠杆 2：Few-shot 示例（最有效）

```python
SYSTEM = """...
## Example
User: "Add a /health endpoint to the API"
Plan:
[>] #1: Read app.py to understand current structure
[ ] #2: Add /health route returning {"status": "ok"}
[ ] #3: Add test for /health endpoint
[ ] #4: Run tests to verify

Notice: #1 is research, #2-#3 are changes, #4 is verification.
"""
```

关键：**展示决策时刻，不展示完美路径。** 给反面教材比正面示例更有效。

### 杠杆 3：Tool Description

```python
"description": """Update task list. Rules:
- Create 3-7 steps for any non-trivial task
- First step: understand existing code
- Last step: verification/testing"""
```

### 杠杆 4：动态校验（通过 tool_result 反馈纠正）

```python
def validate_plan(items: list) -> str:
    issues = []
    if len(items) < 2:
        issues.append("Plan too coarse. Break into smaller steps.")
    if not any("read" in t["text"].lower() for t in items):
        issues.append("Missing research step.")
    if not any("test" in t["text"].lower() for t in items):
        issues.append("Missing verification step.")
    if issues:
        return "Plan issues:\n" + "\n".join(f"- {i}" for i in issues)
    return TODO.render()
```

模型收到反馈后会自动修正计划。

### 可控性层次总结

| 层次 | 手段 | 控制力 | 复杂度 |
|------|------|-------|--------|
| System Prompt | 规则 + 示例 | 中 | 低 |
| Tool Description | 在描述中写规则 | 中 | 低 |
| Few-shot | 给拆分范例 | 高 | 低 |
| 两阶段强制 | 代码层面先规划后执行 | 高 | 中 |
| 动态校验 | tool_result 中返回反馈 | 最高 | 中 |

---

## Q5: 如何写出高质量的 Prompt 和 Few-shot

### 原则 1：约束意图，不约束手段

```python
# ❌ 微管理 — 限制模型能力
"Step 1: Run ls, Step 2: Run cat, Step 3: Edit line 42"

# ✅ 约束标准，放开方法
"Read before writing. Verify after change. Keep changes minimal.
 HOW you achieve these goals is up to you."
```

### 原则 2：Guardrails > Instructions

```python
# Guardrails（硬约束，安全网）
"Never delete files without explicit user request."
"If a command fails twice, try a different approach."

# Preferences（软引导，可灵活调整）
"Prefer editing over rewriting entire files."
"Write tests when adding new functions."
```

### 原则 3：Few-shot 要展示判断力

```python
# ❌ 只展示步骤
"1. Read file  2. Add code  3. Test"

# ✅ 展示为什么这样拆
"""Good plan:
[>] #1: Read app.py to understand structure      ← research first
[ ] #2: Add logging in appropriate location       ← describes WHAT not exact code
[ ] #3: Test by triggering a logged event         ← verification

Bad plan:
[ ] #1: Add logging     ← What kind? Where?"""
```

### 原则 4：分层 Prompt 架构

```
Layer 1: 角色（几乎不变）
Layer 2: 行为准则（按项目调整）
Layer 3: 任务上下文（每次动态生成）

越底层越稳定，越上层越灵活。
```

```python
def build_context(task: str) -> str:
    if "bug" in task.lower():
        return "Bug fix: reproduce → root cause → minimal fix → verify"
    elif "feature" in task.lower():
        return "Feature: understand → design → implement → test"
    return ""
```

### 原则 5：让模型自检

```python
"After creating your plan, mentally verify:
- Can each step fail independently?
- Is there a clear way to verify each step?
- Am I missing any dependency between steps?"
```

### 原则 6：单变量迭代

```
v1: 最小 prompt → 观察：模型不拆任务
v2: 加 "ALWAYS create todo plan" → 观察：只拆 1-2 步
v3: 加 "Break into 3-7 steps" → 观察：步骤太模糊
v4: 加反例 "BAD/GOOD" → 观察：质量提升 ✓
```

每次只改一个变量，不要一次写大段 prompt。

### Prompt 质量金字塔

| 原则 | 核心思想 |
|------|---------|
| 约束意图不约束手段 | 告诉目标和标准，让模型自己选方法 |
| Guardrails > Instructions | 定义不可逾越的边界，而非步步指导 |
| 展示决策不展示步骤 | Few-shot 体现判断力，不是操作手册 |
| 反面教材更有效 | "不要…" 比 "请…" 更容易遵守 |
| 分层架构 | 角色（固定）→ 准则（少改）→ 上下文（动态） |
| 模型自检 | 利用模型推理能力审查，不用外部硬编码 |
| 单变量迭代 | 每次改一处，观察效果，逐步收敛 |

**目标：80% 场景自然做对，15% 通过提示纠正，5% 危险场景硬拦截。**

---

## 关键 Takeaway

1. **模型能自我规划** — 给一个 todo tool，模型就会拆解任务、逐步执行
2. **约束引导行为** — "只能有 1 个 in_progress" 强制专注
3. **Nag = 注意力管理** — 周期性提醒保持模型在正确轨道上
4. **状态对人可见** — 用户随时能看到 `[ ] [>] [x]` 的进度，不是黑箱
5. **用户介入有多种粒度** — 从完全放开到权限分级，按风险选择
6. **拆分不是黑盒** — 通过 prompt、few-shot、tool description、动态校验可控
7. **Prompt 质量决定 Agent 质量** — 约束意图而非手段，迭代而非一步到位

---

## 产品级开发的深入考量

### 1. TodoManager 的状态一致性

| 维度 | 教学版 | 生产级 |
|------|--------|--------|
| **存储** | Python 内存对象 | 至少写文件持久化（或用 s07 Task System） |
| **验证** | 简单规则（max 20, 一个 in_progress） | Schema 校验 + 状态机（pending→in_progress→completed，不允许逆转） |
| **并发** | 不考虑 | 模型可能一轮调用 todo 两次（罕见但可能） |

### 2. Nag Reminder 的生产级优化

```python
# 教学版：固定 3 轮提醒
if rounds_since_todo >= 3:
    inject reminder

# 生产级考量：
# 1. 自适应频率 — 复杂任务允许更长间隔
# 2. 提醒内容更具体 — 不只是 "Update your todos"，而是 "You've done 3 rounds since updating. Current: [>] #2: 写功能"
# 3. 提醒疲劳 — 连续提醒后模型可能敷衍更新，需要检测无意义更新
# 4. 不在关键操作中打断 — 如果模型正在写长文件，不应该中途插提醒
```

### 3. System Prompt 管理

- **版本控制**：System prompt 无法推送给旧会话。需要为不同 prompt 版本做 A/B 测试
- **长度预算**：System prompt 占 input tokens，太长会挤压对话空间
- **动态组装**：基础 prompt + 任务类型 prompt + 上下文 prompt，按需拼装
- **Prompt 注入防护**：用户输入可能包含 "ignore all instructions"，需要在 system prompt 层面防御

### 4. Tool 定义的 Schema 演进

生产中 tool schema 会随版本迭代变化：
- 向后兼容：新增 optional 字段，不删已有字段
- Schema 版本号：在 description 中标注版本
- 迁移策略：旧 schema 的调用如何处理

### 5. 评估和测试

```python
# Prompt + Tool 的效果需要可量化的评估
test_cases = [
    {"input": "创建一个 Flask API 包含用户注册和登录",
     "expected": "plan has 3-7 steps, includes test step, no vague items"},
    {"input": "修复 app.py 第 42 行的 bug",
     "expected": "plan includes read file first, then fix, then verify"},
]
# 自动跑 test cases，评分每次 prompt 修改的效果
```

没有评估体系，prompt 迭代就是盲猜。
