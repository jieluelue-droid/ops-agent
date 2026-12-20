# 个人 Agent 后端

## 启动与配置

个人 Agent 启动时读取 [模型配置](config/model.toml)。将 `url` 改为模型服务的完整请求地址，`name` 改为提供方指定的模型 ID。修改后重启 Agent。已有 Chat Completions 配置可以继续使用。

| 模型配置项 | 用途 |
|---|---|
| `api` | 可选，显式设置 `openai-responses` 或 `openai-completions` 时优先使用指定协议。省略时，路径以 `/responses` 结尾的地址使用 Responses，其他地址使用 Chat Completions。 |
| `url` | 完整的请求地址。程序不会自动添加或替换接口路径。 |
| `name` | 请求中的模型 ID。 |
| `api_key_env` | 存放 API Key 的环境变量名，默认是 `AGENT_MODEL_API_KEY`。无需鉴权的服务可省略。 |
| `temperature`、`max_tokens` | 可选的采样温度和最大输出 token 数。若模型不接受温度参数，请删除 `temperature`。Responses 请求会把 `max_tokens` 转为 `max_output_tokens`。 |
| `request_timeout_seconds` | 单次模型请求的超时秒数，仍受本轮剩余时间预算约束。 |
| `parallel_tool_calls` | 可选，默认 `false`。设为 `true` 后向模型声明支持并行工具调用，并允许同批只读工具并发执行。 |

可用 `AGENT_P0_MODEL_CONFIG` 指定另一份 TOML 文件。使用 HTTP 工具时，设置 `AGENT_P0_TOOLS` 指向 JSON 配置文件，`AGENT_P0_TOOL_URL` 指向服务根地址。只用 Python 工具或纯对话时，这两个变量都可以省略。

使用 Responses API 时，可将模型配置改成下面这样，并在启动环境里设置 `AGENT_MODEL_API_KEY`。

```toml
[model]
api = "openai-responses"
url = "https://api.openai.com/v1/responses"
name = "your-model-id"
api_key_env = "AGENT_MODEL_API_KEY"
max_tokens = 1024
request_timeout_seconds = 15
```

现有 Python 和 HTTP 工具无需改写。Responses 适配器使用 `store=false`，由应用按原顺序回传工具调用及其关联的推理项，再按 `call_id` 追加工具结果。当前支持非流式 JSON 请求和自定义函数工具。

```powershell
.\.venv\Scripts\python.exe -m uvicorn desk.personal:create_app --factory --host 127.0.0.1 --port 8765
```

## 自定义工具

Python 工具用 `@tool` 声明，显式注册后才对模型可见。可以先在 PyCharm 中运行以下示例，查看模型将收到的工具定义和本地执行结果。此示例不需要 API Key。

```python
from typing import Annotated

from pydantic import Field

from desk.tools import ToolRegistry, tool


@tool
def convert_temperature(
    celsius: Annotated[float, Field(description="摄氏温度")],
    digits: Annotated[int, Field(ge=0, le=4)] = 1,
):
    """将摄氏温度转换成华氏温度，按指定的小数位数四舍五入。"""
    return {"fahrenheit": round(celsius * 1.8 + 32, digits)}


registry = ToolRegistry()
registry.register(convert_temperature)
print(registry.definitions())
print(registry.execute("convert_temperature", {"celsius": 20}, timeout=2))
```

接入会话服务时，把工具定义和下面的代码保存在根目录的 `my_agent.py`，可省略示例中创建注册表和打印结果的部分。配置好外部模型后，运行 `uv run uvicorn my_agent:app`。应用会同时加载配置中的 HTTP 工具。

```python
from desk.personal import create_app

app = create_app(local_tools=[convert_temperature])
```

工具函数需要给每个输入参数标明类型。函数名和文档字符串默认用作名称和描述，也能用 `@tool(name="...", description="...")` 指定。参数支持整数、浮点数、布尔值、列表、Literal 枚举、嵌套 Pydantic 模型和默认值。工具返回可转换为 JSON 的业务数据，注册表统一包装成 `status` 和 `data`。

需要手写参数结构或报告进度时，继承 [AgentTool](desk/tools/base.py)，声明 `name`、`description`、`parameters`，再实现 `execute(self, arguments)`。异步工具也可以实现 `async def execute(self, arguments, *, context)`，通过 `context.call_id`、`context.timeout` 获取调用信息，通过 `await context.update({"progress": 50})` 报告进度。注册时传入工具实例。

### HTTP 工具配置

配置文件是 JSON 数组。旧版 `fields` 仍支持必填非空字符串和枚举。新版使用 `parameters` 指定 JSON Schema，两者只能选一个。

```json
[
  {
    "name": "search_documents",
    "description": "按关键词搜索文档",
    "path": "/search",
    "read_only": true,
    "parameters": {
      "type": "object",
      "properties": {
        "query": {"type": "string", "minLength": 1},
        "limit": {"type": "integer", "minimum": 1, "maximum": 20}
      },
      "required": ["query"]
    }
  }
]
```

注册表默认拒绝未声明的顶层参数，只允许引用同一份 Schema 中的定义。HTTP 工具把实际收到的参数作为 JSON 发送，省略可选参数时由服务端处理默认值。具体模型对 JSON Schema 关键字的支持范围可能不同。

### 执行规则

- 工具名不能重复。`ask_user` 和 `set_task_context` 由 Agent 保留，必须各自单独调用。混合调用时整批拒绝。
- 只注册可信的只读工具。Python 工具默认声明为只读，`read_only=False` 的工具会被跳过。该标记无法限制 Python 代码实际访问的资源。
- 开启并行后，同一批次中只要有一个工具设置 `execution_mode="sequential"`，整批都按顺序执行。

### 按需建立任务上下文

`prompt()` 用本次用户原文初始化 [TaskContext](desk/agent/context.py) 的 `original_request` 和 `goal`。简单问题可以直接回答。复杂任务中，同一个模型可以单独调用内置工具 `set_task_context`，每次调用占用一轮模型决策。例如模型可提交以下参数。

```json
{
  "goal": "排查 order-api 返回 502 的原因",
  "scope": {"service": "order-api", "environment": "生产", "time_hint": "今天上午十点左右"},
  "constraints": {"read_only": true},
  "missing_fields": [],
  "expected_output": ["故障原因", "相关依据"]
}
```

程序校验后按字段合并，省略的字段保留原值。模型无法改写用户原文、来源或只读限制。普通描述保存在 `scope`，来源 `scope_sources` 标记为 `model`。模糊时间仅作描述。

**需要限制访问范围的工具必须声明 `scope_bindings`。** 例如，以下 HTTP 工具把任务字段 `environment` 绑定到请求参数 `env`。

```json
[
  {
    "name": "inspect",
    "description": "查询指定环境的实例状态",
    "path": "/inspect",
    "fields": {"env": ["生产", "测试"]},
    "scope_bindings": {"environment": "env"},
    "read_only": true
  }
]
```

Python 工具使用 `@tool(scope_bindings={"environment": "env"})`，类工具使用同名属性。当前只支持顶层字符串参数，要求显式传值并精确匹配。所有访问同一受限资源的工具都要配置相应映射。直接调用注册表不会经过 Agent 的任务范围检查。

1. 模型提交受限字段时，程序把未验证的值放进 `pending_scope`，返回 `waiting_input` 并展示具体范围。用户回复“确认”后，程序才写入 `scope` 并标记来源为 `user`。其他回复会清除待确认值，交给模型继续处理。
2. 如果调用方有可信的范围解析逻辑，可向 `Agent`、`build_personal_app` 或 `create_app` 传入同步函数 `scope_resolver(text)`。它只接收本任务的新用户输入，返回已核实的字符串字典，无法判断时返回 `{}`。解析结果标记为 `host`，无需重复确认。避免仅凭文本中出现某个词就授权。返回值会进入任务快照，请勿放入密钥。
3. 即使模型直接请求工具，程序也会在执行前检查。缺少可信范围时返回 `missing_scope`，参数不一致时返回 `scope_mismatch`。模型可以补充上下文或修正调用。用户新输入经宿主解析后与已确认范围冲突时，本任务停止，需要新建任务。

可通过 `state.task_context` 或会话回复的 `task_context` 查看快照。`resume()`、`steer()` 和模型失败重试沿用当前上下文。`prompt()` 和排队的 `follow_up()` 各自建立新上下文。历史消息、模型回答和工具数据都不会自动授予新任务访问范围。

## 代码模块

| 路径 | 职责 |
|---|---|
| `desk/personal.py` | FastAPI 应用入口，加载配置并组装各模块。 |
| `desk/agent/` | 原生 Python 异步循环、任务状态、消息队列、事件和工具调用。 |
| `desk/conversations/` | 会话 API、Cookie 校验和内存存储。 |
| `desk/models/` | 模型配置、Chat Completions 和 Responses 协议适配。 |
| `desk/tools/` | Python 函数与类工具、HTTP 工具、统一注册和 JSON Schema 校验。 |
| `desk/transport/` | 模型和工具共用的 HTTP 请求与超时处理。 |

## Agent Core

可从 [Agent](desk/agent/agent.py) 进入 [双层循环](desk/agent/loop.py)。内层处理模型返回的工具调用和用户中途补充的消息，外层在回答完成后取出排队的后续请求。每次调用模型消耗一步。一个任务默认最多 8 步，追问恢复沿用剩余步数。每次启动、恢复或重试有 20 秒处理时间，用户等待时间不计入。

下例直接使用 Python 接口。调用方提供模型和工具注册表实例，FastAPI 应用在 [personal.py](desk/personal.py) 中装配相同依赖。

```python
from desk.agent import Agent


async def run(model, tools, text):
    agent = Agent(model, tools)
    unsubscribe = agent.subscribe(lambda e: print(e.task_id, e.step, e.type))
    try:
        state = await agent.prompt(text)
        if state.phase == "waiting_input":
            print(state.reply)
            state = await agent.resume("测试")
        return state
    finally:
        unsubscribe()
```

一个 Agent 同时只运行一个任务。`prompt()` 以传入的 `history` 开始新任务。`resume(text)` 回答追问，保留已获得的工具结果。`continue_run()` 在失败且消息以用户输入或工具结果结束时重试，步数耗尽、范围冲突或解析失败后不能继续。返回的状态是快照。

同一事件循环里的其他协程可调用 `steer(text)` 在下一次推理前补充要求、`follow_up(text)` 在本次回答后追加任务，或用 `abort()` 取消运行。补充消息不会中止已发出的请求。取消可中止异步等待，无法回滚外部操作或强制停止线程中的同步函数。

| 扩展点 | 约定 |
|---|---|
| [消息与决策](desk/agent/types.py) | 模型返回 `Reply`、`Call` 或 `ToolCalls`。两种协议单轮最多接受 16 个调用，调用编号必须唯一。工具结果按请求顺序回填。`ask_user` 必须单独调用。 |
| `Hooks` | `transform_context(messages)` 返回模型所需的消息副本。`before_tool_call(call)` 返回拒绝代码或 `None`。`after_tool_call(call, result)` 返回处理后的结果。 |
| [事件订阅](desk/agent/events.py) | 可订阅运行、轮次、消息和工具执行的开始与结束事件，以及 `waiting_input`。监听器可同步或异步，须及时返回。 |
| 增量更新 | 自定义模型异步生成器可先产生文本增量，最后产生完整决策。工具异步生成器可先产生进度字典，最后产生带 `status` 的结果。只有最终消息写入上下文。 |

两种模型适配器目前都读取完整 JSON。HTTP 接口仍返回完整回复。中途控制、事件订阅和主动重试通过 Python 接口使用。会话和暂停任务保存在单进程内存中，重启后清空。

## 会话 API

| 接口 | 用途 |
|---|---|
| GET `/health` | 查看服务状态。 |
| POST `/conversations` | 创建会话，保留响应中的会话 cookie。 |
| POST `/conversations/{cid}/messages` | 用 `message_id` 和 `text` 发消息。同编号同内容重发时返回已记录的回复。 |
| GET `/conversations/{cid}` | 查询当前会话的对话历史。 |
| GET `/conversations/{cid}/tasks/{task}` | 查看任务最近的回复和执行轨迹。 |

Agent 追问时返回 `waiting_input`。用新消息编号在原会话中补充信息，Agent 沿用原任务编号。

## 本地回归

在包含本地 `tests/` 目录的工作副本中执行以下命令。

```powershell
uv sync --frozen
.\.venv\Scripts\python.exe -m pytest -q
```
