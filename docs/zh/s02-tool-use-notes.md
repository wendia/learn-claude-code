# S02 Tool Use 学习笔记

基于 `agents/s02_tool_use.py` 的学习笔记。

---

## 核心思想

> "The loop didn't change at all. I just added tools."

Agent loop（s01）本身没变，s02 只是扩展了 tool 数组和 dispatch map，从而让模型的能力从只会 bash 扩展到文件读写和编辑。

---

## Q1: `subprocess` 库的作用

`subprocess` 是 Python 标准库，用于**从 Python 中启动和管理外部进程**（即运行系统命令）。

| 函数 | 用途 |
|------|------|
| `subprocess.run()` | 运行命令，等待完成，返回结果（最常用） |
| `subprocess.Popen()` | 更底层的接口，支持异步交互、管道等高级场景 |

在本项目中的用法：

```python
r = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=120)
# shell=True       → 通过 shell 解释命令（支持管道、通配符等）
# capture_output   → 捕获 stdout 和 stderr
# text=True        → 返回字符串而非 bytes
# timeout          → 超时限制
```

简单说：**`subprocess` 是让 Python 执行 bash 命令的桥梁**，agent 通过它把模型生成的命令实际跑在系统上。

---

## Q2: `lambda **kw` 语法解析

```python
lambda **kw: expression
```

- `lambda` — 定义匿名函数
- `**kw` — 把所有关键字参数收集到一个字典 `kw` 中

等价于：

```python
def anonymous(**kw):
    return expression
```

举例：

```python
f = lambda **kw: print(kw)
f(name="alice", age=30)
# 输出: {'name': 'alice', 'age': 30}
```

---

## Q3: 为什么用 `lambda **kw` + dispatch map（策略模式）

### 问题背景

模型返回的 `block.input` 是一个字典，不同 tool 的参数各不相同：

```python
# bash tool
block.input = {"command": "ls -la"}

# edit_file tool
block.input = {"path": "main.py", "old_text": "foo", "new_text": "bar"}
```

### 策略模式的实现

```python
# 1. 定义 dispatch map — 每个 tool 对应一个 handler
TOOL_HANDLERS = {
    "bash":       lambda **kw: run_bash(kw["command"]),
    "read_file":  lambda **kw: run_read(kw["path"], kw.get("limit")),
    "write_file": lambda **kw: run_write(kw["path"], kw["content"]),
    "edit_file":  lambda **kw: run_edit(kw["path"], kw["old_text"], kw["new_text"]),
}

# 2. 统一调度 — 所有 tool 用同一行代码调用
handler = TOOL_HANDLERS.get(block.name)
output = handler(**block.input)
```

`**block.input` 把字典展开为关键字参数，`lambda **kw` 再接住，从中提取对应参数转发给实际函数。

### 对比：不用策略模式的写法

```python
# if-else 写法 — 笨重且不易扩展
if block.name == "bash":
    output = run_bash(block.input["command"])
elif block.name == "read_file":
    output = run_read(block.input["path"], block.input.get("limit"))
elif block.name == "edit_file":
    output = run_edit(block.input["path"], block.input["old_text"], block.input["new_text"])
else:
    output = f"Unknown tool: {block.name}"
```

### 策略模式的优势

| 方面 | dispatch map | if-else |
|------|-------------|---------|
| **新增 tool** | 加一行到字典 | 加一个 elif 分支 |
| **调用处** | 固定一行，不需改动 | 每次都要改调度逻辑 |
| **可读性** | 一目了然，tool ↔ handler 关系清晰 | 分支越多越难读 |
| **可测试性** | 可单独测试每个 handler | 调度和执行耦合 |

### 策略模式的一般形式

这是 Python 中经典的 **策略模式（Strategy Pattern）** / **dispatch pattern**：

```python
# 通用模式
strategies = {
    "策略名": 处理函数,
    "策略名": 处理函数,
}

# 调用
result = strategies[name](**params)
```

Python 中函数是一等公民，可以直接存入字典，不需要像 Java 那样用接口 + 类来实现策略模式。这也是为什么 Python 的策略模式通常只需要一个字典即可。

### 完整数据流

```
模型返回 ToolUseBlock:
    block.name = "edit_file"
    block.input = {"path": "main.py", "old_text": "foo", "new_text": "bar"}
              ↓
handler = TOOL_HANDLERS["edit_file"]
    → lambda **kw: run_edit(kw["path"], kw["old_text"], kw["new_text"])
              ↓
handler(**block.input)
    → handler(path="main.py", old_text="foo", new_text="bar")
              ↓
lambda 内部: kw = {"path": "main.py", "old_text": "foo", "new_text": "bar"}
    → run_edit("main.py", "foo", "bar")
              ↓
返回 "Edited main.py"
```

---

## S02 架构总结

```
+----------+      +-------+      +------------------+
|   User   | ---> |  LLM  | ---> | Tool Dispatch    |
|  prompt  |      |       |      | {                |
+----------+      +---+---+      |   bash: run_bash |
                      ^          |   read: run_read |
                      |          |   write: run_wr  |
                      +----------+   edit: run_edit |
                      tool_result| }                |
                                 +------------------+
```

相比 s01 的变化：
- **s01**: 只有 `bash` 一个工具，调度写死在循环里
- **s02**: 4 个工具 + dispatch map，调度逻辑与业务逻辑分离

关键 takeaway：**扩展 agent 的能力 = 定义新 tool + 注册到 dispatch map**，核心循环不需要改动。

---

## 产品级开发的深入考量

### 1. Tool 执行的安全沙箱

| 维度 | 教学版 | 生产级 |
|------|--------|--------|
| **bash** | 黑名单过滤几个关键词 | 容器/沙箱执行 + 白名单 |
| **read_file** | 只检查路径不逃逸 | 文件大小限制 + 敏感文件过滤（.env、密钥） |
| **write_file** | 无限制写入 | 写入速率限制 + 磁盘配额 + 敏感路径保护 |
| **edit_file** | 只替换一次 | 原子写入（先写临时文件再 rename）+ 备份 |

```python
# 教学版的安全检查太弱
dangerous = ["rm -rf /", "sudo"]
# "rm -rf ./" 就绕过了
# "s]u]d]o" 也绕过了

# 生产级：沙箱 + 严格白名单
def run_bash(command):
    # 1. AST 分析命令（不是字符串匹配）
    # 2. 在受限容器中执行
    # 3. 限制网络访问、文件系统挂载
    # 4. 资源限制（CPU/内存/时间）
```

### 2. Tool 数量与模型选择质量

- **Tool 越多，模型选错概率越高**
- 经验值：5-15 个 tool 效果最佳，超过 20 个开始劣化
- 解法：按场景动态加载 tool 子集（如 s05 Skill Loading），而不是一次性全部给模型

### 3. Tool 返回值设计

```python
# 教学版：返回原始字符串
return out[:50000]

# 生产级：结构化返回
return json.dumps({
    "success": True,
    "output": out[:5000],
    "truncated": len(out) > 5000,
    "exit_code": r.returncode,
    "duration_ms": elapsed,
})
```

结构化返回让模型能更准确地判断执行结果。

### 4. 幂等性和原子性

- **edit_file**：如果 `old_text` 在文件中出现多次怎么办？教学版 `replace(..., 1)` 只替换第一个，但模型不知道改了哪个
- **write_file**：写入中途崩溃 → 文件损坏。生产级应先写 `.tmp` 再 `rename`
- **bash**：同一命令跑两次结果可能不同（非幂等），需要考虑重试语义

### 5. 并发调用

模型可能在一轮中返回多个 tool_use block。教学版串行执行，但生产级可以：
- 无依赖的 tool 调用并行执行
- 有文件冲突的 tool 调用串行执行
- 这需要依赖分析逻辑

### 6. 可观测性

```python
# 每次 tool 调用都应该记录
{
    "timestamp": "...",
    "tool_name": "bash",
    "input": {"command": "ls"},
    "output_length": 450,
    "duration_ms": 123,
    "success": True,
    "round": 5,
}
```

用于调试、计费、审计。
