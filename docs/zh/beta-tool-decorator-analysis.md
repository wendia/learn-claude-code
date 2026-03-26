# Anthropic `@beta_tool` 装饰器实现解析

基于 Anthropic Python SDK v0.86 源码 `anthropic/lib/tools/_beta_functions.py`（429 行）的深度分析。

---

## 概述

`@beta_tool` 装饰器的核心目标：**从 Python 函数签名自动推导 JSON Schema，消除手写 `input_schema` 的重复定义**。

```python
# 之前：手写两遍（函数 + schema）
def run_bash(command: str) -> str: ...
TOOLS = [{"name": "bash", "input_schema": {"type": "object", "properties": {"command": {"type": "string"}}, ...}}]

# 之后：写一次
@anthropic.beta_tool
def bash(command: str) -> str:
    """Run a shell command."""
    ...
# 直接传给 API: tools=[bash]
```

---

## 架构分层

```
@beta_tool 装饰器
    ↓
BaseFunctionTool（核心基类）
    ├── name        ← func.__name__
    ├── description ← docstring_parser 解析 docstring
    ├── input_schema ← Pydantic TypeAdapter 推导 JSON Schema
    └── call()      ← pydantic.validate_call 校验 + 调用
    ↓
BetaFunctionTool（同步）/ BetaAsyncFunctionTool（异步）
```

---

## 第 1 层：装饰器入口

```python
def beta_tool(func=None, *, name=None, description=None, input_schema=None, ...):
    def _make(fn):
        return BetaFunctionTool(fn, name=name, description=description, ...)
    
    if func is not None:   # @beta_tool 无括号
        return _make(func)
    return _make           # @beta_tool() 有括号，返回装饰器
```

通过 `@overload` 支持三种用法：

```python
# 用法 1：无括号
@anthropic.beta_tool
def bash(command: str) -> str: ...

# 用法 2：空括号
@anthropic.beta_tool()
def bash(command: str) -> str: ...

# 用法 3：带参数
@anthropic.beta_tool(name="custom_bash", description="Execute shell commands")
def bash(command: str) -> str: ...
```

---

## 第 2 层：`BaseFunctionTool.__init__` — 三路自动推导

```python
class BaseFunctionTool:
    def __init__(self, func, *, name=None, description=None, input_schema=None, ...):
        self.func = func
        self._func_with_validate = pydantic.validate_call(func)  # Pydantic 包装
        
        # 推导 1: name ← 函数名
        self.name = name or func.__name__
        
        # 推导 2: description ← docstring
        self.description = description or self._get_description_from_docstring()
        
        # 推导 3: input_schema ← 函数签名
        if input_schema is not None:
            if isinstance(input_schema, type):  # Pydantic Model
                self.input_schema = input_schema.model_json_schema()
            else:                               # 原始 dict
                self.input_schema = input_schema
        else:
            self.input_schema = self._create_schema_from_function()  # 自动推导
```

| 属性 | 自动来源 | 可手动覆盖 |
|------|---------|-----------|
| `name` | `func.__name__` | `name="custom"` |
| `description` | `docstring_parser` 解析 docstring | `description="..."` |
| `input_schema` | Pydantic `TypeAdapter` 从类型注解推导 | `input_schema={...}` 或 Pydantic Model |

---

## 第 3 层：Schema 自动生成（最关键）

### `_create_schema_from_function()`

```python
def _create_schema_from_function(self) -> InputSchema:
    class CustomGenerateJsonSchema(GenerateJsonSchema):
        def kw_arguments_schema(self, arguments, var_kwargs_schema):
            schema = super().kw_arguments_schema(arguments, var_kwargs_schema)
            # 从 docstring 中注入每个参数的描述
            for param in self._parsed_docstring.params:
                prop_schema = schema["properties"].get(param.arg_name)
                if prop_schema and "description" not in prop_schema:
                    prop_schema["description"] = param.description
            return schema
    
    schema_generator = CustomGenerateJsonSchema(func=self.func, parsed_docstring=self._parsed_docstring)
    return self._adapter.json_schema(schema_generator=schema_generator)
```

### 推导链路

```
def bash(command: str) -> str:
    """Run a shell command."""
        ↓  pydantic.validate_call(func)
包装为可校验函数
        ↓  TypeAdapter(wrapped_func)
Pydantic 内省所有参数的类型注解
        ↓  .json_schema()
生成标准 JSON Schema
        ↓  CustomGenerateJsonSchema
从 docstring Args 注入参数描述
        ↓
{
  "type": "object",
  "properties": {
    "command": {"title": "Command", "type": "string"}
  },
  "required": ["command"],
  "additionalProperties": false
}
```

### Docstring 参数描述注入

```python
@anthropic.beta_tool
def read_file(path: str, limit: int = None) -> str:
    """Read file contents.
    
    Args:
        path: The file path to read.
        limit: Maximum number of lines to return.
    """
    ...
```

`docstring_parser` 库解析 Google/NumPy/reST 风格的 docstring，将 `Args:` 中的描述注入到 JSON Schema 每个 property 的 `description` 字段。模型能看到更丰富的参数说明。

Description 提取逻辑：

```python
def _get_description_from_docstring(self) -> str:
    if self._parsed_docstring.short_description:
        description = self._parsed_docstring.short_description
        if self._parsed_docstring.long_description:
            description += f"\n\n{self._parsed_docstring.long_description}"
        return description
    return ""
```

- **short_description**：docstring 第一行 → tool 的 description
- **long_description**：后续段落 → 追加到 description
- **Args 各参数**：注入到 schema 的 property description

---

## 第 4 层：调用执行

### `BetaFunctionTool.call()`

```python
class BetaFunctionTool(BaseFunctionTool):
    def call(self, input: object):
        if not is_dict(input):
            raise TypeError(f"Input must be a dictionary, got {type(input).__name__}")
        try:
            return self._func_with_validate(**input)
        except pydantic.ValidationError as e:
            raise ValueError(f"Invalid arguments for function {self.name}") from e
```

`pydantic.validate_call` 同时负责：
1. **参数展开** — `**input` 把字典变成关键字参数
2. **类型校验** — 错误类型会抛 `ValidationError`
3. **类型转换** — 比如字符串 `"42"` 自动转 `int`

不再需要 s03 中的 `lambda **kw` 手动路由。

---

## 第 5 层：序列化为 API 格式

### `to_dict()`

```python
def to_dict(self) -> BetaToolParam:
    defn = {
        "name": self.name,
        "description": self.description,
        "input_schema": self.input_schema,
    }
    # 可选字段
    if self._defer_loading is not None:
        defn["defer_loading"] = self._defer_loading
    if self._cache_control is not None:
        defn["cache_control"] = self._cache_control
    if self._strict is not None:
        defn["strict"] = self._strict
    # ... 其他可选字段
    return defn
```

SDK 在 `messages.create(tools=[bash, read_file])` 时，检测到 `BetaFunctionTool` 对象，自动调用 `to_dict()` 转成 API 需要的 JSON 结构。

---

## 完整数据流对比

### 手写方式（s03）

```
定义阶段：
  手写 TOOLS dict ──────────────────→ 传给 API

调用阶段：
  模型返回 block.input
      ↓
  handler = TOOL_HANDLERS[block.name]       ← dispatch map 路由
      ↓
  lambda **kw: run_bash(kw["command"])      ← 手动提取参数
      ↓
  run_bash("ls -la")
```

### `@beta_tool` 方式

```
定义阶段：
  @beta_tool
  def bash(command: str):
      """Run a shell command."""
      ↓
  Pydantic 推导 schema ──→ to_dict() ──→ 传给 API

调用阶段：
  模型返回 block.input = {"command": "ls -la"}
      ↓
  bash.call(block.input)                    ← 统一接口
      ↓
  pydantic.validate_call(**input)           ← 自动校验 + 类型转换
      ↓
  bash(command="ls -la")
```

---

## 额外能力

### 支持的参数

| 参数 | 作用 |
|------|------|
| `name` | 覆盖 tool 名称 |
| `description` | 覆盖描述 |
| `input_schema` | 手动指定 schema（dict 或 Pydantic Model） |
| `defer_loading` | 延迟加载（大量 tool 时优化） |
| `cache_control` | 缓存控制 |
| `strict` | 严格模式 |
| `input_examples` | 输入示例（帮助模型理解） |
| `allowed_callers` | 限制谁可以调用（direct / code_execution） |

### 异步版本

```python
@anthropic.beta_async_tool
async def bash(command: str) -> str:
    """Run a shell command."""
    proc = await asyncio.create_subprocess_shell(command, ...)
    ...
```

### 错误处理：`ToolError`

```python
from anthropic.lib.tools import ToolError

@anthropic.beta_tool
def bash(command: str) -> str:
    """Run a shell command."""
    if "rm -rf" in command:
        raise ToolError("Dangerous command blocked")  # 返回 is_error: True
    ...
```

`ToolError` 会被 tool runner 捕获，将 `content` 作为 `tool_result` 返回，并标记 `is_error: True`。

---

## 关键依赖

| 库 | 用途 |
|----|------|
| `pydantic` (v2) | `validate_call` 包装函数 + `TypeAdapter` 生成 JSON Schema |
| `docstring_parser` | 解析 docstring 提取 description 和参数描述 |
| `pydantic_core` | `CoreSchema`, `ArgumentsParameter` 底层类型 |

`pydantic v1` 不支持，会直接 `raise RuntimeError`。

---

## 总结

`@beta_tool` 的本质是一个 **Pydantic 驱动的反射系统**：

1. `func.__name__` → tool name
2. `docstring` → tool description + param descriptions
3. `类型注解` → Pydantic → JSON Schema → input_schema
4. `pydantic.validate_call` → 运行时类型校验 + 调用

一个装饰器消除了**函数定义、schema 定义、dispatch map、参数提取**四重重复。
