# S08 Background Tasks 学习笔记

基于 `agents/s08_background_tasks.py` 的学习笔记。

---

## 核心思想

> "Fire and forget — the agent doesn't block while the command runs."

后台线程执行命令，notification queue 在每轮 LLM 调用前投递结果。Agent 不用干等。

```
Main thread                Background thread
+-----------------+        +-----------------+
| agent loop      |        | task executes   |
| ...             |        | ...             |
| [LLM call] <---+------- | enqueue(result) |
|  ^drain queue   |        +-----------------+
+-----------------+
```

---

## 示例代码解析

### BackgroundManager 核心结构

```python
class BackgroundManager:
    self.tasks = {}                # task_id → {status, result, command}
    self._notification_queue = []  # 已完成任务的结果
    self._lock = threading.Lock()  # 线程安全

    def run(command)          # 启后台线程，立刻返回 task_id
    def _execute(task_id)     # 线程内跑 subprocess，完成后入队
    def check(task_id=None)   # 查状态（模型主动拉取）
    def drain_notifications() # 取出所有完成通知（harness 自动推送）
```

### 结果注入机制（Push + Pull 结合）

```python
# agent_loop 中：每轮 LLM 调用前自动推送已完成结果
notifs = BG.drain_notifications()
if notifs:
    messages.append({"role": "user", "content": f"<background-results>\n{notif_text}\n</background-results>"})
    messages.append({"role": "assistant", "content": "Noted background results."})
```

| 模式 | 实现 | 触发 |
|------|------|------|
| **Push** | `drain_notifications()` | 每轮 LLM 调用前自动执行 |
| **Pull** | `check_background` tool | 模型主动调用查询 |

模型不需要记着"去检查后台任务"——harness 自动推送。但模型可以主动 pull 查看还没完成的任务状态。

---

## Q1: 与操作系统概念的映射

不是 Load Balancing，更像异步 I/O + 消息队列。

| 操作系统概念 | s08 对应 | 相似度 |
|-------------|---------|--------|
| 进程/线程调度 | `threading.Thread` 并行执行 | ✅ 高 |
| 异步 I/O | 发起后不阻塞，继续做别的 | ✅ 高 |
| 消息队列 / IPC | `notification_queue` 线程间通信 | ✅ 高 |
| 中断 / 轮询 | `drain_notifications()` 每轮检查 | ✅ 类似轮询 |
| Load Balancing | ❌ 不涉及负载分配到多节点 | ❌ 低 |

**Load Balancing 是"把请求分配到不同节点"，s08 是"一台机器上并行跑多个任务"。**

日常类比：

```
你在厨房做菜：
- 饭放电饭锅 → background_run("make rice")
- 衣服丢洗衣机 → background_run("wash clothes")
- 你继续切菜炒菜 → agent 继续调其他 tool
不是 load balancing（不是分给三个厨师），而是 async parallel（一个人同时做多件不阻塞的事）
```

---

## Q2: 实际开发中的使用场景

### 边改代码边跑测试

```
Agent: edit_file → 修了 bug
       background_run("pytest") → 放后台
       继续改下一个文件...
       drain → "pytest: 2 passed, 1 failed"
       根据结果再修
```

### 并行跑多个独立检查

```
background_run("eslint src/")
background_run("mypy src/ --strict")
background_run("pytest --co -q")
三个同时跑，agent 继续分析代码
结果陆续到达 → 汇总报告
```

### 启动 dev server 后继续工作

```
background_run("npm run dev")   → 长期运行
继续写代码...
background_run("curl localhost:3000/health") → 验证
```

### 编译 + 写文档并行

```
background_run("cargo build --release") → 编译几分钟
write_file("README.md", ...)            → 同时写文档
```

### 共同模式

```
CPU/IO 密集操作 → 放后台
模型思考 + 轻量操作 → 前台继续

本质：不让 LLM API 调用（最贵的资源）等待 subprocess（便宜的资源）
```

---

## Q3: 前台 vs 后台的选择标准

```
命令的输出，现在就需要看？ → 前台同步（bash）
命令的输出，晚点看也行？  → 后台异步（background_run）
```

| 前台 | 后台 |
|------|------|
| `cat app.py` — 读完才知道怎么改 | `pytest` — 跑完再看结果 |
| `git status` — 看完才知道提交什么 | `npm build` — 编译时做别的 |
| `ls src/` — 看完才知道有哪些文件 | `docker build` — 构建时写文档 |

**大多数情况下不需要额外指导模型选择。** 模型从 tool description 的 "blocking" vs "background" 就能理解。只有观察到模型系统性选错时，才改 tool description 添加适用场景说明——优先改 description 而不是加 system prompt 规则。

---

## Q4: 与 Multi-Agent 的区别

| | Background Task (s08) | Multi-Agent (s09) |
|---|---|---|
| **并行的是什么** | 命令/进程（subprocess） | LLM 思维链（多个 agent loop） |
| **智能在哪** | 后台只执行，不思考 | 每个 agent 独立思考、决策 |
| **成本** | ≈ 0（CPU 时间） | 每个 agent 消耗 API token |
| **适用** | 跑测试、编译、启服务 | 需要独立推理的子任务 |

```
Background Task: Agent(有脑子) → subprocess(没脑子)
Multi-Agent:     Agent(有脑子) → Agent(也有脑子)
```

### 可以组合：一个 agent 一个 background task

```python
# 把 subagent 放进 background thread
BG.run_agent(prompt="分析代码结构")   # 后台跑完整 agent loop
BG.run_agent(prompt="检查 TODO 注释") # 另一个后台 agent
# parent 继续做别的事...
```

### 决策树

```
需要并行的工作有没有"思考"需求？
├── 没有（纯执行）→ Background Task
│   例：pytest, eslint, npm build
└── 有（需要推理）→ Multi-Agent
    ├── 子任务独立 → 并行 subagent（background + agent）
    └── 子任务有交互 → 编排 agent（串行/消息传递）
```

**原则：能用 subprocess 解决就不要用 agent。Background Task 是廉价的手，Multi-Agent 是昂贵的脑。**

---

## Q5: BackgroundManager 作为 Tool 的设计

`background_run` 和 `check_background` 都暴露为 tool，**启动和查询都由模型自主决定**：

```python
TOOL_HANDLERS = {
    "background_run":   lambda **kw: BG.run(kw["command"]),
    "check_background": lambda **kw: BG.check(kw.get("task_id")),
}
```

| 谁 | 做什么 |
|---|---|
| **模型** | 决定放后台 vs 前台、跑什么命令、什么时候 check |
| **Harness** | 自动投递完成通知（`drain_notifications`） |

---

## Q6: 生产级的深层考量

### 1. 资源控制（s08 无限制）

```python
# 生产级：并发上限 + 排队
MAX_CONCURRENT = 3
running = sum(1 for t in self.tasks.values() if t["status"] == "running")
if running >= MAX_CONCURRENT:
    return "Error: Too many concurrent tasks."
```

模型不懂资源成本，会毫不犹豫同时起 10 个重型任务。

### 2. 任务取消（s08 未实现）

```python
def cancel(self, task_id):
    task["process"].terminate()
    task["status"] = "cancelled"
```

需要对应的 `cancel_background` tool。

### 3. 进程隔离

| 方案 | 隔离性 | 适用 |
|------|--------|------|
| threading (s08) | 无（一崩全崩） | 教学 |
| subprocess | 进程级 | 大多数生产场景 |
| 容器 | 完全隔离 | 多租户/安全敏感 |

### 4. 结果大小

```python
# s08: 截断到 500 字符
"result": output[:500]

# 生产级：完整结果存磁盘，通知里只放摘要
result_path = f".results/{task_id}.log"
notification = {"summary": summarize(output), "full_result_path": result_path}
```

模型先看摘要，需要细节就 `read_file` 完整日志。

### 5. 任务依赖

```python
# s08: 所有后台任务完全独立
# 生产级: "先 npm install，完成后再 npm build"
def run(self, command, depends_on=None):
    # 等依赖完成后再启动
```

Background task + 依赖图 = 简易 CI/CD pipeline。

### 6. 通知时机

```python
# s08 的问题：模型说"我等结果"→ stop_reason="end_turn" → loop 退出 → 结果没人收

# 生产级：检查是否还有运行中的后台任务
if response.stop_reason != "tool_use":
    running = [t for t in BG.tasks.values() if t["status"] == "running"]
    if running:
        time.sleep(2)
        notifs = BG.drain_notifications()
        if notifs:
            continue  # 注入结果，继续循环
    return
```

### 7. 安全漏洞

```python
# s08: background_run 没经过 dangerous 命令检查！
# bash 有检查，但 BG.run() 直接执行
# 模型可以 background_run("rm -rf /") 绕过安全检查

# 生产级：统一安全层，所有命令执行入口必须走同一个检查
```

### 教学版 vs 生产级总结

| 维度 | s08 | 生产级 |
|------|-----|--------|
| 并发控制 | 无限制 | 上限 + 排队 |
| 取消能力 | 无 | cancel tool |
| 隔离 | thread | subprocess/容器 |
| 结果存储 | 内存 500 字符 | 磁盘完整日志 + 摘要 |
| 任务依赖 | 无 | depends_on |
| 等待机制 | 无（可能丢结果） | 智能等待 |
| 安全 | **有漏洞** | 统一安全层 |

**s08 教的是并发执行概念，生产中 background task 是一个完整的作业调度系统（简化版 Celery / Temporal）。**

---

## 关键 Takeaway

1. **核心价值：不让 LLM 等 subprocess** — 最贵的资源（API 调用）不等最便宜的资源（CPU）
2. **Push + Pull 结合** — harness 自动推送完成通知 + 模型主动查询进度
3. **与 Multi-Agent 互补** — background 跑无脑执行，agent 跑需要推理的任务
4. **前台/后台选择靠 tool description** — 通常不需要额外规则指导
5. **安全必须统一** — 所有命令执行入口走同一个检查，不能有绕过路径
6. **生产级是作业调度系统** — 资源控制、取消、隔离、依赖、可观测性缺一不可
