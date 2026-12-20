# 个人 Agent 后端

## 启动与配置

个人 Agent 启动时先读取 [插件配置](config/agent.toml)，默认的 `configured` 模型插件继续读取 [模型配置](config/model.toml)。将 `url` 改为模型服务的完整请求地址，`name` 改为提供方指定的模型 ID。修改后重启 Agent。已有 Chat Completions 配置可以继续使用。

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

## 按业务选择插件

默认配置保留现有工具循环和结构化任务上下文。可为不同助手各写一份 TOML，使用 `create_app(profile_path=...)` 或环境变量 `AGENT_PROFILE` 切换。显式路径优先。TOML 中插件参数的相对路径按这份配置所在目录解析。未指定的字段使用默认值。

例如在 `config/chat.local.toml` 中配置纯问答。

```toml
[agent]
loop = "single_turn"
context = "transcript"
model = "configured"
tools = []
skills = []
max_steps = 1
max_seconds = 20
```

```powershell
$env:AGENT_PROFILE = "config/chat.local.toml"
.\.venv\Scripts\python.exe -m uvicorn desk.personal:create_app --factory --host 127.0.0.1 --port 8765
```

| 配置项 | 内置选项与行为 |
|---|---|
| `loop` | `react` 允许多轮工具调用。`single_turn` 只请求文本回答，意外的工具调用会被拒绝。 |
| `context` | `structured` 提供 `set_task_context`。`transcript` 仅提供消息记录，不开放该工具。受限参数始终由内核检查，后者需要宿主通过 `scope_resolver` 提供可信范围。 |
| `model` | `configured` 复用原有模型配置。通过 `[plugins."model.configured"]` 下的 `path` 可为当前助手指定单独的模型文件。 |
| `tools` | 默认 `["http", "python"]`。HTTP 工具使用原有环境变量或配置段中的 `path` 和 `base_url`。Python 工具由宿主通过 `local_tools` 传入。空列表禁用业务工具，`react` 的内置控制工具仍可用。 |
| `skills` | 默认空列表。启用 `["markdown"]` 时在 `[plugins."skills.markdown"]` 中设置 `path`。每个新问题读取一次指定文件，作为系统说明随模型请求发送。仅支持显式指定的可信文本，不执行文件中的代码。 |
| `evidence` | 默认省略。选择 `memory` 后按调用顺序登记观测，也可以注册自定义插件。见 [证据管理](#证据管理)。 |
| `max_tool_calls` | 默认 `max_steps × 16`，包含内部控制调用、被拒绝和失败的调用。整批超限时不执行该批。 |

### 开发业务插件

用 [PluginRegistry](desk/plugins/registry.py) 显式登记可信的同步工厂或类。配置只选择注册名，不能指定 Python 导入路径。以下示例放在项目根目录的 `my_agent.py`，自定义策略先生成一份中间计划，之后根据工具结果作答。

```python
from desk.personal import create_app
from desk.plugins import ModelRequest, PluginRegistry


class PlanLoop:
    def __init__(self, instruction: str):
        """保存当前助手对计划的要求。"""
        self.instruction = instruction
        self.planned = False

    async def next_step(self, turn):
        """第一轮要求文字计划，后续轮次允许工具调用。"""
        if not self.planned:
            self.planned = True
            return ModelRequest(use_tools=False, instructions=self.instruction, intermediate=True)
        return ModelRequest()


registry = PluginRegistry()
registry.register("loop.plan", PlanLoop)
app = create_app(profile_path="config/plan.local.toml", registry=registry)
```

对应的 `config/plan.local.toml` 如下，启动命令为 `uv run uvicorn my_agent:app`。

```toml
[agent]
loop = "plan"

[plugins."loop.plan"]
instruction = "用两句话列出需要核实的事项。"
```

各类工厂接收对应配置段的关键字参数。未知注册名、重复项、未启用的配置段、工厂参数不匹配会导致加载失败。任务插件的实例在运行时构建，初始化失败时返回 `plugin_init`。

| [插件接口](desk/agent/contracts.py) | 实现约定 |
|---|---|
| `loop.*` | `next_step(turn)` 返回 `ModelRequest`、`Call`、`ToolCalls` 或 `Reply`。中间文字用 `intermediate=True` 保留在本任务消息中。 |
| `context.*` | 声明布尔属性 `structured`，通过 `prepare(turn)` 返回模型可见的消息列表，确保工具请求与结果配对。 |
| `skills.*` | `instructions(turn)` 返回本轮说明或空字符串。 |
| `evidence.*` | `process(call, result, task_context)` 接收已通过执行检查的结果副本。返回 `EvidenceBatch` 由内核登记，直接返回工具结果字典则原样处理。异常会返回 `evidence_error`。 |
| `model.*` | 实现 `decide(messages, tools, timeout)` 或 `adecide(...)`，使用与内置适配器相同的消息与决策格式。 |
| `tools.*` | 工厂返回一组 `AgentTool` 实例，统一经过工具注册、只读过滤、参数和范围检查。 |

Loop、上下文、技能、证据插件按请求创建。`resume`、`steer` 和模型重试沿用当前实例，新的 `prompt` 和排队的 `follow_up` 重新创建。`turn` 包含任务编号、步数、消息、任务上下文和证据引用的副本。模型和工具在应用启动时创建并共享，请勿在其中保存某个用户的任务状态。

插件运行于同一 Python 进程，只加载可信实现。内核约束通过其接口发起的模型和工具调用，无法隔离插件自己发起的系统访问。取消和超时可结束等待，无法强制终止已经运行的同步线程。独立 Python 调用可使用 `Agent(**load_profile("config/agent.toml"))`，其中 `load_profile` 从 `desk.plugins` 导入。

## 证据管理

在 [插件配置](config/agent.toml) 的 `[agent]` 中启用 `evidence = "memory"` 并重启应用。默认每次成功的业务工具调用产生一条观测，来源为工具名，数据取自工具结果 `data`。普通问答、控制工具、失败和被拦截的调用不会产生证据。关闭采集时，工具权限和任务范围检查仍然生效。

可以在业务配置中按工具指定输出映射。以下示例只采集 `inspect`，读取工具返回的 `env`、`instance` 和 `at`。将配置合并到已有的 `[agent]` 段，避免重复声明。

```toml
[agent]
evidence = "memory"

[plugins."evidence.memory"]
mode = "optional"

[plugins."evidence.memory".tools.inspect]
source = "monitor"
observed_at = "at"
scope_mapping = { environment = "env", instance = "instance" }
# 若 data.rows 是记录列表，取消下一行注释，以上映射将逐条读取 rows 中的对象。
# items_field = "rows"
```

- 省略 `tools` 时采集全部成功的业务工具。指定后仅采集列出的工具，其他工具保持原结果。没有映射的范围和观测时间留空，不能用请求参数或采集时间代填。
- `optional` 允许提取结果为空。`required` 要求每次入选调用至少产生一条观测，否则返回 `evidence_missing`。内置映射将 `data = null` 或指定列表为空视为零条观测，保留数值零和布尔假值。`disabled` 关闭采集。这里的要求只针对工具结果，尚未校验最终回答的引用和因果关系。
- 字段映射只支持直接属性。范围值使用字符串，观测时间使用带时区的 ISO 8601 日期时间。配置字段缺失或格式错误时返回 `evidence_mapping`。并行调用按发起顺序编号，每条记录保留所属工具完成时的 UTC 采集时间。

### 查询记录

模型收到的工具结果保留 `data`，另附 `evidence` 引用列表。编号由内核生成，`index` 从 0 开始，表示本次调用中的观测顺序。例如 `E2` 可以对应同一次调用的第二条观测。Python 调用方从任务快照读取原文。

```python
record = state.evidence_store.get("E1")  # 未找到时返回 None
rows = state.evidence_store.list(tool_name="inspect")  # 也可用 call_id 筛选
refs = state.evidence_store.metadata()
```

策略通过 `turn.evidence` 查看当前请求的引用。会话回复和任务查询仅在有记录时返回 `evidence` 元数据，不额外返回工具原文。范围、来源和限制说明会显示给调用方，避免映射敏感字段。任务完成后，会话中只保留引用快照。证据库在内存中，追问和重试复用，新的 `prompt` 重新编号。排队的 `follow_up` 清空前一问题的记录并继续编号，避免与同一任务历史中的编号混淆。

### 接入业务校验

通用接口见 [EvidenceAdapter 和 EvidenceValidator](desk/evidence/types.py)。未提供校验器时，全部记录标为 `unverified`。宿主可用以下工厂注册自己的实现，配置中选择 `evidence = "business"` 并将参数段改为 `[plugins."evidence.business"]`。

```python
from desk.evidence import EvidenceManager, EvidenceValidator
from desk.plugins import PluginRegistry


def register_evidence(registry: PluginRegistry, validator_factory):
    """为每个请求创建独立的业务校验器，复用统一的采集和登记流程。"""
    def build(mode="optional", tools=None):
        """由宿主提供工厂，配置只指定采集选项。"""
        validator: EvidenceValidator = validator_factory()
        return EvidenceManager(mode=mode, tools=tools, validator=validator)

    registry.register("evidence.business", build)
```

校验器实现同步方法 `validate(observation, task_context) -> ValidationResult`，接收观测和任务上下文字典的副本。可返回 `valid`、`limited`、`unverified` 或 `invalid`，通过 `limitations` 说明适用限制。任一观测被判为 `invalid` 时，整次调用不入库，模型仅收到 `evidence_invalid`。校验器返回类型错误或抛出异常时分别返回 `evidence_protocol` 或 `evidence_error`。

如需解析嵌套数据，可将自定义适配器传入 `EvidenceManager(adapter=...)`，实现同步方法 `extract(call, data) -> Sequence[Observation]`。这会接管入选工具的字段提取。适配器只负责提取，成功时完整的 `data` 仍发给模型，需要脱敏时请在工具或 `after_tool_call` 中先处理。同步提取和校验在工作线程执行，配置文件不能导入可执行代码。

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
| `desk/agent/` | 原生 Python 运行内核、内置循环策略、任务状态、消息队列和事件。 |
| `desk/plugins/` | 注册插件、加载 TOML 配置并装配内置插件和业务扩展。 |
| `desk/evidence/` | 工具观测映射、校验接口、任务内证据登记和查询。 |
| `desk/conversations/` | 会话 API、Cookie 校验和内存存储。 |
| `desk/models/` | 模型配置、Chat Completions 和 Responses 协议适配。 |
| `desk/tools/` | Python 函数与类工具、HTTP 工具、统一注册和 JSON Schema 校验。 |
| `desk/transport/` | 模型和工具共用的 HTTP 请求与超时处理。 |

## Agent Core

可从 [Agent](desk/agent/agent.py) 进入 [AgentRuntime](desk/agent/runtime.py)。内核在每轮调用 [Loop 策略](desk/agent/loop.py)，处理工具调用、追问和中途消息，在回答完成后取出排队的请求。每轮决策消耗一步，策略直接调用工具也计步。一个任务默认最多 8 步，追问和排队的请求共享剩余预算。每次启动、恢复或重试有 20 秒处理时间，用户等待时间不计入。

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

一个 Agent 同时只运行一个任务。`prompt()` 以传入的 `history` 开始新任务。`resume(text)` 回答追问，保留已获得的工具结果。`continue_run()` 仅在存在中断的模型请求且还有步数时重试，复用上次策略决定，避免重复推进计划。返回的状态是快照。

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
