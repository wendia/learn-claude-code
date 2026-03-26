# 附录：Streaming、Prompt Caching、Extended Thinking 深入分析

基于 s01-s08 教学版 agent loop 的延伸，分析三个核心流程级差异。

---

## 背景

教学版的 agent loop 核心骨架：

```python
while True:
    response = client.messages.create(messages=messages, tools=tools, ...)
    if response.stop_reason == "end_turn":
        break
    for block in response.content:
        if block.type == "tool_use":
            result = execute_tool(block.name, block.input)
            messages.append(tool_result)
```

这个骨架在生产系统中保持不变。之前补充的产品级考量（错误处理、安全沙箱、可观测性等）属于**非功能性需求**，不改变循环结构。

但以下三个特性会**改变循环内部的处理模型**：

---

## 1. Streaming（流式响应）

### 为什么需要

同步调用模式下，模型生成完所有内容后才一次性返回。如果生成 2000 tokens 需要 8 秒，用户就盯着空白等 8 秒。流式模式让文本逐字出现。

### 核心概念：从"响应"变成"事件流"

```
同步模式:  request ──── [等待 8s] ──── response（完整 Message 对象）

流式模式:  request ──── event ─ event ─ event ─ event ─ ... ─ final_event
                        │       │       │
                        类型     类型     类型
```

Anthropic 的流式事件类型（按时间顺序）：

```
message_start           ← 消息开始，包含 model、usage 等元数据
├── content_block_start ← 第1个 block 开始（TextBlock 或 ToolUseBlock）
│   ├── content_block_delta  ← 增量内容（text_delta 或 input_json_delta）
│   ├── content_block_delta  ← 增量内容...
│   └── content_block_stop   ← 第1个 block 结束
├── content_block_start ← 第2个 block 开始（可能是另一个 tool_use）
│   ├── content_block_delta
│   └── content_block_stop
└── message_stop        ← 消息结束，包含 stop_reason 和最终 usage
```

### 实现时的关键挑战

**挑战1：tool_use 的 input 是增量 JSON，不能边收边执行**

```python
# 模型返回 tool_use 时，input JSON 是分片到达的：
event 1: {"partial_json": "{\"com"}
event 2: {"partial_json": "mand\":"}
event 3: {"partial_json": " \"ls -la\"}"}
# 必须拼完整才能 json.loads()
```

流式模式下，**text 可以实时输出，但 tool 必须等 block 结束才能执行**。循环需要区分处理：

```python
async with client.messages.stream(...) as stream:
    current_tool_name = None
    tool_json_parts = []

    async for event in stream:
        match event.type:
            case "content_block_start":
                if event.content_block.type == "tool_use":
                    current_tool_name = event.content_block.name
                    tool_json_parts = []

            case "content_block_delta":
                if event.delta.type == "text_delta":
                    # 文本 → 立即输出给用户
                    yield event.delta.text
                elif event.delta.type == "input_json_delta":
                    # tool input → 累积
                    tool_json_parts.append(event.delta.partial_json)

            case "content_block_stop":
                if current_tool_name:
                    full_input = json.loads("".join(tool_json_parts))
                    result = execute_tool(current_tool_name, full_input)
                    # 把 tool_result 追加到 messages，继续下一轮
                    current_tool_name = None
```

**挑战2：同步 vs 异步的选择**

| 方式 | API | 适用场景 |
|------|-----|---------|
| `client.messages.stream()` | 同步上下文管理器 | 简单 CLI 工具 |
| `client.messages.stream()` + 线程 | 同步但不阻塞 UI | Electron/桌面应用 |
| `async_client.messages.stream()` | 原生异步 | Web 服务器（FastAPI/SSE） |

生产系统通常用 async，因为要同时服务多个用户。但这意味着整个 agent loop 都要改成 `async/await`。

**挑战3：错误处理变复杂**

流式模式下，连接可能在中途断开：
- 收到了 text 但没收到 message_stop → 部分响应，需要决定是重试整轮还是保留已收到的部分
- 收到了 tool_use 的一半 input → 必须丢弃，重试

### 学习路径

```
Step 1: 先把教学版的同步循环跑通
Step 2: 把 client.messages.create() 换成 client.messages.stream()
        只处理 text 输出，忽略 tool_use
Step 3: 加入 tool_use 的增量拼接逻辑
Step 4: 用 asyncio 改写为异步版本
Step 5: 加入 SSE 推送给前端（如果做 Web）
```

---

## 2. Prompt Caching

### 为什么需要

Agent loop 每轮都发送**完整的 messages 列表**。假设对话进行了 20 轮：

```
Round 1:  发送 [system + user] → 1000 tokens
Round 2:  发送 [system + user + asst + user] → 2000 tokens
Round 3:  发送 [system + user + asst + user + asst + user] → 3000 tokens
...
Round 20: 发送完整历史 → 20000 tokens
```

总 input tokens = 1000 + 2000 + ... + 20000 = **210,000 tokens**

其中 system prompt + 前几轮对话**每轮都在重复发送**。Prompt Caching 让 API 缓存这些不变的前缀，只对新增部分收费（缓存命中部分只收 10% 费用）。

### 工作原理

```
Round 5 的 messages:
┌─────────────────────────────────┐
│ system prompt                   │ ← 每轮都一样
│ messages[0..3]                  │ ← 前4轮不变
├─────────────────────────────────┤
│ messages[4]  (新增的本轮对话)    │ ← 只有这部分需要完整计算
└─────────────────────────────────┘

用 cache_control 标记不变的边界：
                                ↑
                        cache_control: {"type": "ephemeral"}
```

### 实现方式

```python
# 在 messages 构造时，标记缓存断点
response = client.messages.create(
    model="claude-sonnet-4-20250514",
    system=[
        {
            "type": "text",
            "text": "You are a coding agent...(很长的 system prompt)",
            "cache_control": {"type": "ephemeral"}  # ← 标记：到这里可以缓存
        }
    ],
    messages=[
        # 历史消息...
        {"role": "user", "content": [
            {"type": "text", "text": "...",
             "cache_control": {"type": "ephemeral"}}  # ← 在最后一条旧消息上标记
        ]},
        # 新消息
        {"role": "user", "content": "新问题"}
    ],
    max_tokens=4096,
)

# 响应中可以看到缓存效果
print(response.usage)
# Usage(
#   input_tokens=500,                  ← 新计算的部分
#   cache_creation_input_tokens=3000,  ← 首次创建缓存的 tokens
#   cache_read_input_tokens=3000,      ← 命中缓存的 tokens（后续轮次）
# )
```

### 关键约束和陷阱

| 约束 | 说明 |
|------|------|
| **前缀匹配** | 缓存只对从头开始的连续前缀生效。中间插入一条消息，后面的缓存全部失效 |
| **最小长度** | 缓存前缀至少需要 1024 tokens（Sonnet）或 2048 tokens（Haiku），太短不缓存 |
| **TTL 5分钟** | 缓存创建后 5 分钟过期。用户 5 分钟没新消息，缓存就没了 |
| **最多 4 个断点** | 一次请求最多标记 4 个 `cache_control` 位置 |
| **消息格式** | 标记 `cache_control` 的消息 content 必须用数组格式，不能用纯字符串 |

### 对 agent loop 的影响

核心改动在 **messages 的构造方式**：

```python
# 教学版：content 就是字符串
messages.append({"role": "user", "content": user_input})

# 缓存版：content 要变成带 cache_control 的块数组
# 且只在"上一轮最后一条消息"上标记缓存断点
def build_messages_with_cache(history, new_message):
    msgs = []
    for i, msg in enumerate(history):
        if i == len(history) - 1:
            # 最后一条历史消息：标记缓存断点
            msgs.append({
                "role": msg["role"],
                "content": [{"type": "text", "text": msg["content"],
                             "cache_control": {"type": "ephemeral"}}]
            })
        else:
            msgs.append(msg)
    msgs.append({"role": "user", "content": new_message})
    return msgs
```

### 成本效果示例

假设 system prompt 3000 tokens，20 轮对话：

```
不用缓存：20 轮 × 平均 ~12000 input tokens = 240,000 tokens 全价
用缓存：  首轮 3000 创建缓存 + 后续 19 轮 × 3000 × 0.1 = 8,700 tokens 等价
          节省 system prompt 部分约 90% 费用
```

Agent 场景下缓存的 ROI 非常高，因为 system prompt 通常很长（Claude Code 的超过 10000 tokens）且每轮重复。

### 学习路径

```
Step 1: 先理解 "前缀缓存" 的概念 — 类比 HTTP 的 ETag/304
Step 2: 在现有 agent loop 上加 system prompt 的 cache_control
Step 3: 观察 response.usage 中 cache_read_input_tokens 的变化
Step 4: 把历史消息的缓存断点做成动态的（每轮移动到最后一条旧消息）
Step 5: 与 context compact 结合 — compact 后缓存会全部失效，需要权衡
```

---

## 3. Extended Thinking

### 是什么

让模型在生成最终回答之前，先进行一段**内部推理**（思维链）。推理过程返回在 response 中，用 `thinking` 类型的 block 标记。

```python
response = client.messages.create(
    model="claude-sonnet-4-20250514",
    max_tokens=16000,
    thinking={
        "type": "enabled",
        "budget_tokens": 10000  # 允许模型用最多 10000 tokens 思考
    },
    messages=[...],
)
```

### 返回结构的变化

```python
# 不用 thinking 时：
response.content = [
    TextBlock(type="text", text="答案..."),
]

# 用 thinking 时：
response.content = [
    ThinkingBlock(type="thinking", thinking="让我分析一下...首先...然后..."),
    TextBlock(type="text", text="答案..."),
    # 也可能穿插 tool_use：
    ThinkingBlock(type="thinking", thinking="我需要先看看文件..."),
    ToolUseBlock(type="tool_use", name="read_file", input={...}),
]
```

### 对 agent loop 的影响

**循环内必须处理 3 种 block 类型：**

```python
for block in response.content:
    match block.type:
        case "thinking":
            # 思考过程 — 可以显示给用户（调试），也可以隐藏
            log_thinking(block.thinking)
            # 关键：thinking block 不需要追加到 messages 中
            # API 会自动在后续请求中忽略它

        case "text":
            print(block.text)

        case "tool_use":
            result = execute_tool(block.name, block.input)
            tool_results.append(...)
```

**但 messages 的构造有特殊规则：**

```python
# 追加 assistant 回复时，必须保留 thinking block
messages.append({
    "role": "assistant",
    "content": response.content  # 包含 thinking + text + tool_use 的完整列表
})

# 不能只保留 text 和 tool_use！
# 错误做法：
# messages.append({"role": "assistant",
#     "content": [b for b in response.content if b.type != "thinking"]})
# ← 这会导致 API 报错
```

### 关键约束

| 约束 | 说明 |
|------|------|
| **budget_tokens** | 必须设置，且算在 max_tokens 里。max_tokens=16000, budget_tokens=10000 → 最终文本最多 6000 tokens |
| **不可修改** | 不能编辑或删除历史 messages 中的 thinking block，API 会校验 |
| **token 成本** | thinking tokens 按 output tokens 计费，量可能很大（模型倾向于用满 budget） |
| **temperature** | 启用 thinking 时 temperature 必须为 1（不可调） |
| **流式处理** | thinking 也是流式的，先收到 `thinking_delta` 事件，再收到 `text_delta` |

### 什么时候该用

```
简单任务（改变量名、格式化）      → 不用。浪费 tokens
中等任务（实现一个函数、修 bug）   → 可选。有时能提高一次成功率
复杂任务（架构设计、多文件重构）   → 建议用。模型需要规划空间
调试/推理（分析崩溃日志、找 bug）  → 强烈建议。CoT 对推理任务效果显著
```

### 与 agent loop 的交互

Extended thinking 和 tool_use 组合会产生一个有趣的模式：

```
Round 1: [thinking: "我需要先看看文件结构..."] → [tool_use: bash ls]
Round 2: [thinking: "有3个文件需要改，让我先处理auth.py..."] → [tool_use: read_file auth.py]
Round 3: [thinking: "这里的bug是因为...修复方案是..."] → [tool_use: edit_file auth.py]
```

**没有 thinking 时**，模型的推理过程被压缩在 text block 中（"让我先看看..."），实际上浪费了输出 tokens，因为用户不一定需要看到推理过程。

**有 thinking 时**，推理和输出分离 — 模型可以在 thinking 中充分推理，然后 text 只输出必要信息。这反而可能让 text 更简洁。

### 学习路径

```
Step 1: 在一个简单调用中启用 thinking，观察返回结构
Step 2: 打印 thinking block 内容，理解模型的推理方式
Step 3: 在 agent loop 中处理 thinking block（保留在 messages，但不显示或可选显示）
Step 4: 实验不同 budget_tokens 对质量和成本的影响
Step 5: 与 streaming 结合 — 先流式显示 thinking（可选），再流式显示 text
Step 6: 设计 UI 上的折叠/展开 thinking 体验
```

---

## 三者组合的复杂度

当三者同时启用时，agent loop 的复杂度是乘法关系：

```
基础循环:           request → process blocks → append → next round
+ streaming:        request → process events (增量拼接) → append → next round
+ caching:          构造 messages 时需要管理 cache_control 标记
+ thinking:         block 类型从 2 种变 3 种，messages 保留规则不同
+ 三者组合:         流式事件中有 thinking_delta, text_delta, input_json_delta
                    缓存断点需要跳过 thinking block 的 token 计数
                    thinking 的 budget 影响 max_tokens 的分配
```

### 建议的实现顺序

```
Phase 1: 教学版循环跑通（s01-s08）              ← 已完成
Phase 2: + Extended Thinking（改动最小，只加 block 处理）
Phase 3: + Prompt Caching（改 messages 构造，不改循环结构）
Phase 4: + Streaming（循环结构大改，同步→事件驱动）
Phase 5: 三者组合 + 异步化
```

先加 thinking 是因为它对循环结构的改动最小（只加一个 case 分支），但对模型输出质量提升最直观。Caching 次之，因为只改 messages 构造方式。Streaming 放最后，因为它从根本上改变循环内部的处理模型（批处理→流处理）。
