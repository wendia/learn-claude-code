# s_full.py 最终学习笔记 — 从教学骨架到生产级 Agent

基于 `agents/s_full.py`（~750 行），系统分析其作为 mini Claude Code 的完整性，
以及走向生产级 Agent 产品需要补全的技术栈、理论知识和工程实践。

---

## 一、s_full 架构总览

### 1.1 代码结构（按 SECTION 切分）

```
s_full.py (~750 行)
├── base_tools        — bash / read / write / edit （安全路径校验）
├── todos (s03)       — TodoManager（内存 list，状态机 pending→in_progress→completed）
├── subagent (s04)    — run_subagent()（独立 agent loop，30 轮上限）
├── skills (s05)      — SkillLoader（扫描 SKILL.md，YAML front-matter 解析）
├── compression (s06) — microcompact + auto_compact（len(json)//4 估算 token）
├── file_tasks (s07)  — TaskManager（JSON 文件持久化，blockedBy/blocks 依赖）
├── background (s08)  — BackgroundManager（threading + Queue 通知）
├── messaging (s09)   — MessageBus（JSONL append-only 信箱）
├── protocols (s10)   — shutdown_request + plan_approval（request_id 关联）
├── team (s09/s11)    — TeammateManager（spawn→work→idle→claim→shutdown）
├── tool_dispatch      — 25 个 tool 的统一 dispatch 表
├── agent_loop         — 主循环：压缩→排空通知→收信箱→LLM→tool执行→nag
└── repl               — /compact /tasks /team /inbox 命令
```

### 1.2 核心循环流程

```
用户输入
  ↓
agent_loop:
  ├── microcompact（清理旧 tool_result）
  ├── auto_compact（超 100K token 自动压缩）
  ├── drain background（排空后台任务通知）
  ├── check inbox（读取 lead 信箱）
  ├── LLM call（system + messages + tools）
  ├── tool dispatch（25 个 handler）
  ├── nag reminder（3 轮未更新 todo 则提醒）
  └── loop / return
```

### 1.3 25 个 Tool 清单

| 类别 | Tool 名 | 来源 |
|------|---------|------|
| 基础 | bash, read_file, write_file, edit_file | s01-02 |
| 追踪 | TodoWrite | s03 |
| 委派 | task (subagent) | s04 |
| 知识 | load_skill | s05 |
| 压缩 | compress | s06 |
| 任务 | task_create, task_get, task_update, task_list, claim_task | s07 |
| 后台 | background_run, check_background | s08 |
| 团队 | spawn_teammate, list_teammates, send_message, read_inbox, broadcast | s09 |
| 协议 | shutdown_request, plan_approval | s10 |
| 自治 | idle | s11 |

---

## 二、s_full 与生产级产品的差距全景

### 2.1 总览对比

```
维度              s_full.py            生产级 Claude Code
─────────────────────────────────────────────────────────
代码规模          ~750 行              ~100,000+ 行
Tool 数量         25                   100+
并发模型          threading            async/多进程/沙箱
Token 计算        len(json)//4         tokenizer 精确计数
Streaming         ❌                   ✅ SSE 逐 token
Prompt Caching    ❌                   ✅ 省 90% 重复 token
Extended Thinking ❌                   ✅ 思维链可见
权限控制          字符串黑名单          多层沙箱 + 用户确认
错误处理          基础 try/except       重试/降级/断路器
会话管理          内存 list             持久化 + resume
用户界面          raw input()          TUI + 语法高亮 + diff
Git 集成          bash 调 git           原生 git 操作
可观测性          print()              结构化日志 + metrics
测试覆盖          ❌                   完整测试套件
```

### 2.2 逐维度深入分析

以下按重要性排序，每个维度包含：差距描述、涉及的技术栈、理论知识、实现方向。

---

## 三、Streaming — 实时响应

### 3.1 差距

```python
# s_full: 阻塞式调用，用户看到完整响应前什么都看不到
response = client.messages.create(...)

# 生产级: Server-Sent Events 逐 token 推送
with client.messages.stream(...) as stream:
    for event in stream:
        if event.type == "content_block_delta":
            print(event.delta.text, end="", flush=True)
```

### 3.2 技术栈

| 技术 | 用途 |
|------|------|
| **SSE (Server-Sent Events)** | HTTP 长连接，服务端单向推送 |
| **asyncio / aiohttp** | Python 异步 I/O，非阻塞处理流 |
| **事件驱动架构 (EDA)** | 基于事件类型分发处理逻辑 |
| **背压控制 (Backpressure)** | 消费者处理不过来时通知生产者减速 |
| **增量 JSON 解析** | tool_use 的参数是分块到达的，需要流式解析 |

### 3.3 理论知识

- **事件驱动 vs 请求-响应模型**：传统 HTTP 是 request→response，streaming 需要切换到事件驱动思维。每个 event 有类型（message_start / content_block_delta / message_stop），需要状态机来追踪当前在解析什么。
- **协程与事件循环**：Python asyncio 的核心是单线程事件循环 + 协程切换。理解 await 的含义：不是"等待"，是"让出控制权直到 I/O 完成"。
- **流式处理的 tool_use 难点**：tool_use block 的 JSON 参数是增量到达的（每次来一小段字符串），需要拼接完整后才能 json.loads 执行。这是 streaming agent 最复杂的部分。

### 3.4 实现方向

```
1. 替换 client.messages.create → client.messages.stream
2. 实现 event dispatcher：按 event.type 分发
3. 实现 tool_use 增量 JSON 拼接器
4. 文本 block 直接 print，tool_use block 拼接完后执行
5. 处理 stop_reason 的流式版本
```

---

## 四、Prompt Caching — 成本优化

### 4.1 差距

```python
# s_full: 每次调用都传完整 system + messages，全部重新计算
response = client.messages.create(
    model=MODEL, system=SYSTEM, messages=messages, ...
)

# 生产级: 标记不变的前缀，只计算增量
response = client.messages.create(
    model=MODEL,
    system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
    messages=messages,  # 前面不变的部分命中缓存
    ...
)
```

### 4.2 技术栈

| 技术 | 用途 |
|------|------|
| **Anthropic cache_control API** | 标记可缓存的 prompt 前缀 |
| **Prefix matching** | 缓存要求前缀完全匹配，不能插入内容 |
| **TTL 管理** | 缓存有效期 5 分钟，需要 heartbeat 保持 |
| **分层 prompt 设计** | system（最稳定）→ skill（较稳定）→ conversation（变化） |

### 4.3 理论知识

- **KV Cache 原理**：Transformer 推理时计算 Key-Value 矩阵，前缀不变的部分可以复用已计算的 KV。这就是 prompt caching 在 GPU 层面的实现。
- **前缀匹配约束**：缓存必须从头开始连续匹配。`[A, B, C]` 缓存后，`[A, B, D]` 只能复用 A, B（不能跳过 C 用 D 后面的部分）。
- **经济学**：缓存读取价格 = 正常价格的 10%，写入 = 正常价格的 125%。只要同一前缀被复用 2 次以上就省钱。长对话场景（agent loop 几十轮）省 80-90%。

### 4.4 实现方向

```
1. system prompt 加 cache_control: ephemeral
2. skill 内容加载后也标记为 cacheable
3. 消息列表中识别"不变前缀"的边界
4. 监控 cache_creation_input_tokens vs cache_read_input_tokens
5. 考虑 heartbeat 机制（每 4 分钟发一个小请求保持缓存）
```

---

## 五、Extended Thinking — 推理透明

### 5.1 差距

s_full 无法使用模型的 extended thinking 能力（深度推理、思维链输出）。

### 5.2 技术栈

| 技术 | 用途 |
|------|------|
| **thinking block** | response 中的 `type: "thinking"` block |
| **budget_tokens** | 控制模型思考的 token 预算 |
| **思维链保持规则** | 跨轮次必须保留 thinking block，不能篡改 |
| **streaming + thinking** | 思维过程流式输出 |

### 5.3 理论知识

- **Chain-of-Thought (CoT)**：让模型"说出"推理过程可以显著提升复杂任务的准确率。Extended thinking 是 CoT 的系统级实现。
- **token 预算控制**：思考越多质量越高但成本越高。需要根据任务复杂度动态调整 budget_tokens。
- **不可篡改约束**：API 要求保留完整 thinking block，不能修改内容。这影响压缩策略 — auto_compact 不能丢弃 thinking。

---

## 六、安全与权限 — 最大差距

### 6.1 差距

```python
# s_full: 简单字符串黑名单
dangerous = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]
if any(d in command for d in dangerous):
    return "Error: Dangerous command blocked"

# 生产级需要:
# 1. 沙箱隔离（容器/namespace）
# 2. 文件系统权限（只能访问 workspace）
# 3. 网络权限（限制出站请求）
# 4. 用户确认流程（高危操作弹窗）
# 5. 操作审计日志
```

### 6.2 技术栈

| 技术 | 用途 |
|------|------|
| **Linux namespace / cgroup** | 进程级沙箱隔离 |
| **Docker / OCI 容器** | 完整的文件系统 + 网络 + 进程隔离 |
| **seccomp-bpf** | 系统调用白名单，禁止危险 syscall |
| **AppArmor / SELinux** | 强制访问控制（MAC） |
| **chroot / pivot_root** | 文件系统根目录隔离 |
| **RBAC (Role-Based Access Control)** | 基于角色的权限模型 |
| **AST 解析** | 解析 bash 命令的 AST 而非字符串匹配 |
| **操作分级框架** | read（自动）→ write（需确认）→ destructive（需人工审批） |

### 6.3 理论知识

- **最小权限原则 (Principle of Least Privilege)**：agent 只应拥有完成当前任务所需的最小权限集。s_full 的 bash 几乎是 root 权限。
- **纵深防御 (Defense in Depth)**：不依赖单一安全层。字符串黑名单 + 沙箱 + 网络限制 + 用户确认 = 多层防护。
- **OWASP 注入攻击**：模型可能被 prompt injection 诱导执行恶意命令。字符串匹配无法防御 `r\m -r\f /` 这类变形。需要 AST 级别的命令解析。
- **Capability-based security**：不是"禁止什么"（黑名单），而是"只允许什么"（白名单/能力模型）。每个 tool 声明它需要的 capabilities。

### 6.4 实现方向

```
Layer 1: 命令解析（AST 解析 bash 命令，分析实际操作）
Layer 2: 权限检查（操作类型 × 目标路径 → 允许/确认/拒绝）
Layer 3: 沙箱执行（容器内运行，限制 fs/network/syscall）
Layer 4: 用户确认（高危操作暂停，展示即将执行的操作）
Layer 5: 审计日志（所有操作写入不可篡改日志）
```

---

## 七、Token 管理 — 精确计费

### 7.1 差距

```python
# s_full: 粗略估算
def estimate_tokens(messages):
    return len(json.dumps(messages, default=str)) // 4  # 极不精确

# 生产级: 使用 tokenizer 精确计数
import anthropic
token_count = anthropic.count_tokens(text)  # 精确值
# 或用 response.usage 反馈:
# input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens
```

### 7.2 技术栈

| 技术 | 用途 |
|------|------|
| **BPE Tokenizer** | Byte Pair Encoding，LLM 的标准分词算法 |
| **tiktoken / anthropic tokenizer** | 各家模型的官方 tokenizer 库 |
| **response.usage** | API 返回的精确 token 使用量 |
| **成本计算器** | input_tokens × 价格 + output_tokens × 价格 + cache 差价 |
| **预算管理** | 单次会话/单个任务/单日的 token 上限 |

### 7.3 理论知识

- **BPE 算法**：从字符级开始，迭代合并最频繁的字符对。"tokenization" → ["token", "ization"]。不同模型的词表不同，导致 token 数不同。
- **上下文窗口管理**：200K token 窗口不是免费的 — 越长的上下文推理质量可能下降（"lost in the middle"问题），且成本线性增长。需要主动管理，不是越多越好。
- **s_full 的 `//4` 估算误差**：英文约 4 字符/token，但中文约 1.5-2 字符/token，JSON 结构字符也有开销。实际误差可达 30-50%。

---

## 八、错误处理与容错 — 工程健壮性

### 8.1 差距

```python
# s_full: 裸 try/except
try:
    response = client.messages.create(...)
except Exception:
    self._set_status(name, "shutdown")
    return  # 直接放弃

# 生产级:
# 1. 分类错误（可重试 vs 不可重试）
# 2. 指数退避重试
# 3. 断路器（连续失败 N 次后暂停调用）
# 4. 降级策略（主模型不可用时切换备选）
# 5. 结构化错误上报
```

### 8.2 技术栈

| 技术 | 用途 |
|------|------|
| **指数退避 (Exponential Backoff)** | 重试间隔 1s → 2s → 4s → 8s，防止雪崩 |
| **断路器模式 (Circuit Breaker)** | 连续失败后切断调用，定期探测恢复 |
| **降级 (Graceful Degradation)** | Sonnet 不可用 → 降级到 Haiku |
| **幂等性 (Idempotency)** | 同一操作重试多次结果不变 |
| **Dead Letter Queue** | 反复失败的消息存入死信队列，人工处理 |
| **tenacity / backoff** | Python 重试库 |

### 8.3 理论知识

- **瞬态故障 vs 永久故障**：429 (rate limit) / 503 (service unavailable) 是瞬态的，可重试；400 (bad request) / 401 (auth failure) 是永久的，重试无意义。s_full 不区分。
- **断路器三态**：Closed（正常）→ Open（断开，快速失败）→ Half-Open（试探性恢复）。防止持续向不可用服务发送请求。
- **级联失败**：一个 agent 的超时可能导致依赖它的所有 agent 超时。需要 timeout + 降级的组合防御。
- **可观测性与错误分类**：生产环境需要区分 model_error / tool_error / timeout / rate_limit / budget_exceeded，每种有不同的处理策略。

---

## 九、并发模型 — 从 threading 到生产架构

### 9.1 差距

```python
# s_full: 简单 threading
threading.Thread(target=self._loop, args=(...), daemon=True).start()
# 问题: GIL 限制、daemon 线程不可靠关闭、无异常传播

# 生产级需要考虑:
# 1. asyncio 协程（I/O 密集型最佳）
# 2. multiprocessing（CPU 密集型/真正并行）
# 3. 进程池管理
# 4. 优雅关闭（graceful shutdown）
```

### 9.2 技术栈

| 技术 | 用途 |
|------|------|
| **asyncio** | Python 异步 I/O，单线程高并发 |
| **concurrent.futures** | 线程池/进程池的统一接口 |
| **multiprocessing** | 绕过 GIL 的真并行 |
| **信号处理 (signal)** | SIGTERM/SIGINT 优雅关闭 |
| **structured concurrency** | anyio/trio 的结构化并发模型 |
| **Actor 模型** | 每个 agent 是独立 actor，通过消息通信 |

### 9.3 理论知识

- **GIL (Global Interpreter Lock)**：CPython 的一次只执行一个线程限制。对于 I/O 密集型（API 调用）影响不大，对 CPU 密集型是瓶颈。s_full 的 agent 都是 I/O 密集型，所以 threading 勉强可用。
- **协程 vs 线程**：线程是 OS 调度（~8KB 栈），协程是用户态调度（~1KB）。10000 个协程没问题，10000 个线程会崩。Agent 系统如果规模大应该用协程。
- **Actor 模型**：每个 actor 有自己的状态和信箱，只通过消息通信。天然适合 agent 系统 — s09 的 JSONL 信箱本质就是简化版 actor 模型。正式实现可参考 Erlang/OTP 的 supervisor tree。
- **结构化并发**：任务树形组织，parent 等待所有 child 完成。解决"fire and forget"线程的异常丢失问题。s_full 的 daemon 线程就是典型的非结构化并发。

---

## 十、持久化与会话管理

### 10.1 差距

```python
# s_full: 内存中的 list，进程退出全丢
history = []
history.append({"role": "user", "content": query})
# Ctrl+C → 全部消失

# 生产级: 会话持久化 + resume
# 1. 对话历史持久化到磁盘/数据库
# 2. 支持 resume 上次会话
# 3. 会话索引和检索
# 4. 工作区状态快照
```

### 10.2 技术栈

| 技术 | 用途 |
|------|------|
| **SQLite** | 轻量级本地数据库，适合单用户 agent |
| **JSONL 日志** | 追加式持久化，s_full 的 transcript 就是雏形 |
| **会话快照** | 定期保存 messages + todos + tasks 的完整状态 |
| **WAL (Write-Ahead Logging)** | 数据库崩溃恢复机制 |
| **断点续传** | 从上次中断的位置恢复执行 |

### 10.3 理论知识

- **事件溯源 (Event Sourcing)**：不存储当前状态，而是存储所有事件序列。从事件序列可重建任意时刻的状态。s_full 的 transcript JSONL 是事件溯源的雏形，但没有重建逻辑。
- **CQRS (Command Query Responsibility Segregation)**：写入（追加消息）和读取（查询历史）走不同的路径。适合高并发场景。
- **会话恢复的挑战**：不只是恢复消息列表 — 还需要恢复文件系统状态、正在运行的后台任务、团队成员状态。需要一个完整的 checkpoint 机制。

---

## 十一、用户界面 — TUI 层

### 11.1 差距

```python
# s_full: 原始 input
query = input("\033[36ms_full >> \033[0m")

# 生产级 TUI:
# 1. 语法高亮的代码输出
# 2. Diff 预览（编辑前/后对比）
# 3. 文件树导航
# 4. 进度条（streaming 时）
# 5. 多面板（代码 + 对话 + 任务）
# 6. 自动补全
```

### 11.2 技术栈

| 技术 | 用途 |
|------|------|
| **Rich / Textual** | Python 终端 UI 框架 |
| **Ink (React)** | Claude Code 实际使用的 Node.js 终端 UI |
| **blessed / blessed-contrib** | 终端 dashboard 组件 |
| **ANSI escape codes** | 终端颜色和格式控制 |
| **readline / prompt_toolkit** | 命令行编辑、历史、自动补全 |
| **Tree-sitter** | 增量语法解析，用于代码高亮和语义理解 |
| **diff-match-patch** | Google 的 diff 算法库 |

### 11.3 理论知识

- **终端模拟器协议**：TUI 不是 GUI — 它通过发送 ANSI 控制序列模拟图形界面。理解 CSI (Control Sequence Introducer) 序列是 TUI 开发的基础。
- **增量渲染**：streaming 时不能每个 token 都重绘整个屏幕。需要维护一个虚拟终端缓冲区，只更新变化的部分（类似 React 的 Virtual DOM，但用于终端）。

---

## 十二、Git 集成 — 版本控制

### 12.1 差距

```python
# s_full: 通过 bash 间接操作
run_bash("git add . && git commit -m 'fix'")
# 没有 worktree、branch 管理、merge 冲突解决

# 生产级: 原生 git 集成 (s12 teaches this)
# 1. Worktree 创建/管理（多 agent 并行）
# 2. Branch 策略（wt/<task-name>）
# 3. 冲突检测和解决
# 4. PR 创建和管理
```

### 12.2 技术栈

| 技术 | 用途 |
|------|------|
| **git worktree** | 同一仓库多个工作目录，核心隔离机制 |
| **libgit2 / pygit2** | Git 的 C 库和 Python 绑定，比 shell 调用更可靠 |
| **git plumbing commands** | 底层命令（hash-object, update-index），精确控制 |
| **Three-way merge** | 合并算法（base + ours + theirs） |
| **GitHub/GitLab API** | PR 创建、review、merge |

### 12.3 理论知识

- **Worktree 隔离原理**：git worktree 共享 `.git` 目录但有独立工作区和索引。每个 worktree 在不同 branch 上，互不干扰。这是 s12 解决并发安全的核心。
- **乐观并发控制**：多个 agent 各自在 worktree 中工作（乐观假设不冲突），最后 merge 时才检测冲突。比悲观锁更适合 agent 场景。

---

## 十三、可观测性 — 日志/指标/追踪

### 13.1 差距

```python
# s_full: print 输出
print(f"> {block.name}: {str(output)[:200]}")
print(f"  [{name}] {block.name}: {str(output)[:120]}")

# 生产级: 结构化可观测性
# 1. 结构化日志（JSON）
# 2. 指标收集（token 使用、延迟、错误率）
# 3. 分布式追踪（跨 agent 调用链）
# 4. 告警系统
```

### 13.2 技术栈

| 技术 | 用途 |
|------|------|
| **structlog** | Python 结构化日志 |
| **OpenTelemetry** | 可观测性标准：traces + metrics + logs |
| **Prometheus + Grafana** | 指标收集和可视化 |
| **Jaeger / Zipkin** | 分布式追踪 |
| **PagerDuty / OpsGenie** | 告警和 on-call |

### 13.3 理论知识

- **可观测性三支柱**：Logs（离散事件）、Metrics（聚合数值）、Traces（因果链）。Agent 系统尤其需要 Traces — 一个用户请求可能触发 lead → subagent → tool chain 的调用链，需要关联追踪。
- **Agent 特有指标**：
  ```
  agent_rounds_total      — 每次任务的循环轮数
  agent_tokens_input      — 输入 token（含缓存）
  agent_tokens_output     — 输出 token
  agent_cost_usd          — 单次任务美元成本
  agent_tool_calls_total  — 按 tool 分类的调用次数
  agent_tool_errors_total — 按 tool 分类的错误次数
  agent_latency_seconds   — 端到端延迟
  agent_context_utilization — 上下文窗口使用率
  ```
- **SLI/SLO**：定义 agent 的服务水平指标（如 95% 的任务在 5 分钟内完成），基于 SLI 设置 SLO 和告警阈值。

---

## 十四、测试策略

### 14.1 差距

s_full 没有任何测试。生产级 agent 需要多层测试策略。

### 14.2 测试金字塔

```
             /\
            /  \   E2E 测试
           / 5% \  完整对话 → 验证最终输出
          /------\
         /  15%   \ 集成测试
        /   Tool   \ tool 调用 → 验证副作用
       /   chains   \
      /--------------\
     /     80%        \ 单元测试
    /   Pure logic     \ tokenizer / parser / task manager
   /____________________\
```

### 14.3 技术栈

| 技术 | 用途 |
|------|------|
| **pytest** | Python 测试框架 |
| **unittest.mock / responses** | Mock API 调用 |
| **VCR.py / pytest-recording** | 录制/回放 HTTP 交互 |
| **Eval framework** | 专门评估 LLM 输出质量的框架 |
| **Snapshot testing** | 对比"黄金输出"检测回归 |
| **Property-based testing (Hypothesis)** | 自动生成边界输入 |

### 14.4 Agent 特有测试挑战

- **非确定性**：同一输入，模型可能给不同输出。测试不能断言精确输出，而是断言**属性**（如"文件被创建"、"包含关键函数"）。
- **工具副作用**：bash/write_file 有真实副作用。测试需要沙箱环境或 mock。
- **多轮对话**：一个 bug 可能需要 5 轮对话才能复现。需要录制/回放机制。
- **成本控制**：每次测试都调 API 很贵。cold path 用 mock，hot path 定期跑真实 API。

---

## 十五、多模型管理 — 模型选择与降级

### 15.1 差距

```python
# s_full: 单一模型，环境变量配置
MODEL = os.environ["MODEL_ID"]

# 生产级: 动态模型路由
# 简单任务 → Haiku（快/便宜）
# 复杂任务 → Sonnet（平衡）
# 超难任务 → Opus（强/贵）
# 主模型不可用 → 自动降级
```

### 15.2 技术栈

| 技术 | 用途 |
|------|------|
| **模型路由器** | 根据任务复杂度选择模型 |
| **负载均衡** | 多个 API key / 多个 provider 分散请求 |
| **降级链** | Opus → Sonnet → Haiku → 本地模型 |
| **A/B 测试** | 新模型上线前对比旧模型 |

### 15.3 理论知识

- **级联模型 (Model Cascade)**：先用便宜模型尝试，置信度不够再用贵模型。可节省 60-80% 成本。
- **模型选择信号**：任务描述长度、tool 调用复杂度、是否需要多步推理 — 这些都可以作为路由信号。
- **蒸馏优化**：用大模型的输出训练小模型处理特定任务。s10 讨论过的 distillation 在这里直接应用。

---

## 十六、通信层的生产化 — 从 JSONL 到消息队列

### 16.1 差距

```python
# s_full: 文件追加式信箱
with open(INBOX_DIR / f"{to}.jsonl", "a") as f:
    f.write(json.dumps(msg) + "\n")

# 问题: 并发写入可能冲突、无持久化保证、无消息确认、无死信处理

# 生产级: 消息队列
# Redis Streams / RabbitMQ / ZeroMQ
```

### 16.2 技术栈

| 技术 | 适用场景 |
|------|----------|
| **Redis Streams** | 轻量级，适合单机多 agent |
| **RabbitMQ** | 可靠消息传递，支持 ack/nack |
| **ZeroMQ** | 进程间通信，无 broker，极低延迟 |
| **NATS** | 云原生消息系统，轻量但功能完整 |
| **文件锁 (fcntl.flock)** | 如果坚持用文件，至少加文件锁 |

### 16.3 理论知识

- **消息传递语义**：at-most-once（可能丢失）、at-least-once（可能重复）、exactly-once（最理想但最难实现）。s_full 的文件追加大致是 at-most-once。
- **消息确认 (Acknowledgment)**：消费者读取后发 ack，broker 才删除消息。s_full 的 `read_inbox` 读完即清空 — 如果处理到一半崩溃就丢了。
- **背压和流控**：当消费者跟不上生产者时如何处理？丢弃/缓冲/通知生产者减速。agent 场景中，如果 subagent 产出太快 lead 处理不过来，就需要流控。

---

## 十七、知识体系总图

把所有需要学习的内容按领域分类：

### 17.1 计算机科学基础

```
分布式系统:     CAP 定理、消息传递语义、共识算法（概念）、事件溯源
并发编程:       线程/协程/进程、GIL、Actor 模型、结构化并发
操作系统:       namespace/cgroup、文件锁、信号处理、进程管理
网络:           HTTP SSE、WebSocket、消息队列协议
安全:           沙箱、最小权限、纵深防御、注入攻击防御
```

### 17.2 软件工程

```
架构模式:       事件驱动、CQRS、微服务、Actor
设计模式:       断路器、重试、策略模式、观察者
测试策略:       测试金字塔、Mock/Stub/Spy、属性测试
可观测性:       结构化日志、指标、分布式追踪
CI/CD:          自动测试、渐进发布、Canary 部署
```

### 17.3 LLM/Agent 专项

```
模型层:         Tokenizer (BPE)、KV Cache、上下文窗口、CoT推理
API 层:         Streaming (SSE)、Prompt Caching、Extended Thinking
Prompt 工程:    System prompt 设计、Tool description 优化、Few-shot
Agent 模式:     ReAct、Plan-and-Execute、Tree of Thoughts
多 Agent:       层级调度、消息协议、任务分配、隔离并行
评估:           Eval framework、能力边界检测、A/B 测试
成本优化:       模型级联、缓存、上下文压缩、蒸馏
```

### 17.4 管理学（当前阶段适用）

```
任务管理:       WBS 工作分解结构、关键路径法
团队管理:       管理幅度、委派与检查、错误升级
流程设计:       审批流程、状态机、SOP
人才评估:       能力边界识别（→ 模型评估）、人岗匹配（→ 模型选型）
```

---

## 十八、从 s_full 到产品的路线图

### Phase 0: 可用（当前 s_full）
```
✅ 基础工具链  ✅ Agent loop  ✅ 多 agent 通信  ✅ 任务系统
缺失: 一切健壮性
```

### Phase 1: 可靠（1-2 人月）
```
优先级最高:
  □ Streaming（用户体验质变）
  □ 错误处理 + 重试（不再随机崩溃）
  □ Token 精确计数 + 预算控制（不再烧钱失控）
  □ 基础安全（路径白名单 + 操作确认）
```

### Phase 2: 高效（2-4 人月）
```
  □ Prompt Caching（成本降 80%）
  □ 模型路由（简单任务用 Haiku）
  □ 会话持久化 + resume
  □ 结构化日志和指标
  □ 基础测试套件
```

### Phase 3: 生产就绪（4-8 人月）
```
  □ 沙箱安全（容器隔离）
  □ Extended Thinking
  □ TUI（代码高亮 + diff 预览）
  □ Git worktree 集成 (s12)
  □ 完整测试 + Eval 框架
  □ 告警和监控 Dashboard
```

### Phase 4: 规模化（持续迭代）
```
  □ 消息队列替代文件通信
  □ 多用户支持
  □ 插件系统（自定义 tool）
  □ 模型蒸馏管线
  □ A/B 测试框架
```

---

## 十九、关键 Takeaway

1. **s_full 是骨架不是产品** — 750 行覆盖了 Claude Code 的全部核心机制，但生产化还需要 100 倍的工程量
2. **安全是最大差距** — 字符串黑名单 vs 多层沙箱，这不是量的差距是质的差距
3. **Streaming 是体验分水岭** — 用户感知从"等 30 秒看结果"变成"实时看进展"
4. **Prompt Caching 是成本分水岭** — 长对话省 80-90% 成本，决定产品能否可持续运营
5. **错误处理决定可用性** — 没有重试/降级/断路器的 agent 遇到瞬态故障就死
6. **可观测性决定可运维性** — print 调试在多 agent 场景完全不够用
7. **并发模型需要升级** — threading 能 demo，asyncio/Actor 才能生产
8. **知识跨三个域** — CS 基础 + 软件工程 + LLM 专项，缺一不可
9. **管理学现阶段比分布式更重要** — 先学会管人（管 agent），再学分布式系统
10. **路线图的核心是排优先级** — Streaming → 错误处理 → Caching → 安全 → 其他
