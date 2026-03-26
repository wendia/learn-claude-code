# Agent Loop 核心机制 Q&A

基于 `s01_agent_loop.py` 的学习笔记。

---

## Q1: `client.messages.create()` 实际做了什么？

### 1. 构造 HTTP 请求

将参数序列化为 JSON body，发送 POST 请求到 Anthropic API（或 `ANTHROPIC_BASE_URL` 指定的地址）：

```
POST https://api.anthropic.com/v1/messages
```

请求体大致如下：

```json
{
  "model": "claude-sonnet-4-20250514",
  "system": "You are a coding agent...",
  "messages": [{"role": "user", "content": "..."}],
  "tools": [{"name": "bash", ...}],
  "max_tokens": 8000
}
```

Header 中携带 `x-api-key` 或 `Authorization` 做鉴权。

### 2. 服务端处理

Anthropic 服务端将 messages + system prompt + tools 定义送入模型，模型生成回复（可能包含文本和/或 tool_use 调用）。

### 3. 解析响应

SDK 收到 JSON 响应后，反序列化为 `Message` 对象：

```python
Message(
    id="msg_xxx",
    role="assistant",
    content=[
        TextBlock(type="text", text="我来执行命令"),
        ToolUseBlock(type="tool_use", id="toolu_xxx",
                     name="bash", input={"command": "ls"})
    ],
    stop_reason="tool_use",   # 或 "end_turn"
    usage=Usage(input_tokens=150, output_tokens=42)
)
```

关键字段：

| 字段 | 说明 |
|------|------|
| `stop_reason` | `"tool_use"` 表示模型想调用工具；`"end_turn"` 表示回答完毕 |
| `content` | 包含 `TextBlock` 和/或 `ToolUseBlock` 的列表 |
| `usage` | token 用量统计 |

### 4. 在 agent_loop 中的完整流程

```
用户输入 → messages 列表
        ↓
client.messages.create()  ← 发 HTTP 请求，拿到 response
        ↓
stop_reason == "tool_use"?
   是 → 执行 bash 命令，把结果追加到 messages，继续循环
   否 → 返回，对话结束
```

本质就是 **HTTP POST + JSON 序列化/反序列化** 的封装。同步版本会阻塞等待响应返回，流式版本（`stream=True`）则逐块返回。

---

## Q2: 模型为什么会返回 bash 命令？是因为定义了 bash tool 吗？

**对，模型的行为完全由传入的 tools 定义驱动。**

### 核心规则

1. **你定义了什么工具，模型就只能用什么工具。** 这里只给了 `bash`，所以模型只能通过生成 bash 命令来完成任务。

2. 如果额外定义了 `read_file`、`write_file` 等工具，模型就会选择调用这些工具，而不是全靠 bash。

3. 如果 **不传 tools 参数**，模型就只会返回纯文本，不会调用任何工具 — 变成普通聊天。

### 不同 tools 配置对比

```
tools = [bash]          → 模型用 bash 命令做一切
tools = [bash, editor]  → 模型会根据情况选 bash 或 editor
tools = []              → 纯文本对话，不执行任何操作
```

### 模型如何决策

模型看到 tool 的 `name` + `description` + `input_schema`，就知道有哪些能力可用，然后自行决定：
- 调用哪个工具
- 传什么参数

这就是为什么 tool 的 **description 写得好很重要** — 它直接影响模型的调用决策。

---

## 产品级开发的深入考量

### 1. 错误处理与重试

| 场景 | 教学版 | 生产级 |
|------|--------|--------|
| **API 超时** | 直接崩溃 | 指数退避重试（1s → 2s → 4s），最多 3 次 |
| **Rate Limit (429)** | 无处理 | 读取 `Retry-After` header，排队等待 |
| **网络断连** | 异常退出 | 断点续传 — 保存 messages 状态，恢复后继续循环 |
| **模型返回畸形 JSON** | 解析失败 | 容错解析 + 让模型重试该轮 |

```python
# 教学版：裸调用
response = client.messages.create(...)

# 生产级：带重试和降级
@retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=10))
def call_api(messages, tools):
    try:
        return client.messages.create(model=PRIMARY_MODEL, ...)
    except RateLimitError:
        return client.messages.create(model=FALLBACK_MODEL, ...)  # 降级到更便宜的模型
```

### 2. 流式响应（Streaming）

教学版用同步阻塞等待完整响应，但生产级通常需要流式输出：

```python
# 流式响应 — 用户能看到实时生成过程
with client.messages.stream(...) as stream:
    for event in stream:
        if event.type == "content_block_delta":
            print(event.delta.text, end="", flush=True)
        elif event.type == "tool_use":
            # 仍然需要完整接收 tool_use 后才能执行
            pass
```

关键权衡：
- **流式**：用户体验好（实时输出），但 tool_use 仍需等完整 JSON
- **非流式**：代码简单，适合后台 agent（无人交互）

### 3. Token 管理与成本控制

```python
# 教学版：完全不管 token
response = client.messages.create(max_tokens=8000, ...)

# 生产级需要追踪
total_input_tokens = 0
total_output_tokens = 0

for round in agent_loop():
    response = client.messages.create(...)
    total_input_tokens += response.usage.input_tokens
    total_output_tokens += response.usage.output_tokens

    # 成本预警
    cost = total_input_tokens * INPUT_PRICE + total_output_tokens * OUTPUT_PRICE
    if cost > BUDGET_LIMIT:
        raise BudgetExceededError(f"已花费 ${cost:.2f}")
```

注意：**每轮循环都发送完整 messages 列表**，所以 input tokens 是累加增长的。10 轮对话，最后一轮的 input 可能包含前 9 轮的所有内容。这是成本的主要来源。

### 4. 日志与可观测性

```python
# 每轮循环都应记录
{
    "round": 5,
    "timestamp": "2026-03-25T10:00:00Z",
    "input_tokens": 3500,
    "output_tokens": 800,
    "stop_reason": "tool_use",
    "tools_called": ["bash"],
    "duration_ms": 2300,
    "model": "claude-sonnet-4-20250514",
}
```

用于：调试死循环、分析成本热点、审计模型行为。

### 5. 循环安全

| 风险 | 防护措施 |
|------|---------|
| **死循环** | 最大轮次限制（如 50 轮）+ 连续相同 tool 调用检测 |
| **无效循环** | 检测模型连续 N 轮调用相同工具但结果不变 → 强制终止 |
| **上下文爆炸** | messages 超过 token 上限前触发 context compact（s06） |
| **工具失败循环** | 同一工具连续失败 3 次 → 提示模型换策略 |

```python
# 教学版：无保护的 while True
while True:
    response = client.messages.create(...)
    if response.stop_reason == "end_turn":
        break

# 生产级：带多重保护
MAX_ROUNDS = 50
for round in range(MAX_ROUNDS):
    response = call_api_with_retry(messages, tools)
    if detect_loop(recent_calls):
        messages.append({"role": "user", "content": "You seem stuck. Try a different approach."})
    if response.stop_reason == "end_turn":
        break
else:
    logger.warning("Agent hit max rounds limit")
```

### 6. 会话状态持久化

教学版的 `messages` 列表在内存中，进程退出就丢了。生产级考虑：
- **断点恢复**：将 messages 序列化到磁盘/数据库，崩溃后可从上次状态恢复
- **多设备接续**：在手机上发起任务，在电脑上接续查看进度
- **审计追溯**：每轮对话存档，用于合规审计或问题回溯

### 7. 模型选择与降级策略

```
任务类型          → 首选模型              → 降级模型
简单问答          → claude-haiku          → 无（已最便宜）
代码编写          → claude-sonnet         → claude-haiku
复杂架构设计      → claude-opus           → claude-sonnet
```

根据任务复杂度动态选择模型，平衡质量和成本。如果首选模型不可用（rate limit、服务故障），自动降级。

---

## 产品级开发的深入考量

### 1. Agent Loop 的健壮性

| 维度 | 教学版 (s01) | 生产级需要 |
|------|-------------|------------|
| **无限循环** | `while True` 无退出条件 | 最大轮数限制（防 token 爆炸） |
| **错误处理** | 无（API 报错直接崩） | 重试策略（指数退避）+ 优雅降级 |
| **超时** | 无 | 单轮超时 + 总任务超时 |
| **Token 计量** | 无 | 累计 token 预算，逼近上限时停止 |
| **中断恢复** | 无 | 保存 checkpoint，支持断点续跑 |

```python
# 生产级 agent loop 骨架
def agent_loop(messages, max_rounds=50, token_budget=100000):
    total_tokens = 0
    for round_num in range(max_rounds):
        try:
            response = client.messages.create(...)
            total_tokens += response.usage.input_tokens + response.usage.output_tokens
            if total_tokens > token_budget:
                inject_message("Approaching token limit. Wrap up.")
        except anthropic.RateLimitError:
            time.sleep(exponential_backoff(round_num))
            continue
        except anthropic.APIError as e:
            log_error(e)
            break
```

### 2. API 调用的成本控制

- **Token 计数**：每轮记录 `usage.input_tokens` + `output_tokens`，设置预算上限
- **对话历史增长**：messages 每轮增长 → input tokens 线性增加 → 成本指数增长
- **模型选择**：低复杂度任务用便宜模型，复杂推理用强模型（路由策略）

### 3. 流式响应

```python
# 教学版：等完整响应
response = client.messages.create(...)

# 生产级：流式返回，实时展示
with client.messages.stream(...) as stream:
    for text in stream.text_stream:
        print(text, end="", flush=True)  # 用户看到实时输出
```

流式让用户不用干等，体验更好，也能在生成过程中提前发现问题并取消。

### 4. 安全边界

- **Prompt 注入防御**：工具返回的内容可能包含恶意指令（如文件中有 "ignore all instructions"）
- **命令白名单/黑名单**：`dangerous` 列表太粗糙，生产级需要沙箱执行
- **权限最小化**：agent 只能访问必要的文件和命令
- **审计日志**：记录每一次 tool 调用、参数和返回值
