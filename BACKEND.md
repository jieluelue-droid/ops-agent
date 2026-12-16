# 个人 Agent 后端

## 启动与配置

个人 Agent 启动时读取 [模型配置](config/model.toml)。将 `url` 改为模型服务的完整 Chat Completions 请求地址，`name` 改为提供方指定的模型 ID。切换模型时编辑文件并重启 Agent。

| 模型配置项 | 用途 |
|---|---|
| `url` | 完整的请求地址，例如以 `/v1/chat/completions` 结尾的 URL。 |
| `name` | 请求中的模型 ID。 |
| `api_key_env` | 存放 API Key 的环境变量名，默认是 `AGENT_MODEL_API_KEY`。无需鉴权的服务可省略。 |
| `temperature`、`max_tokens` | 可选的采样温度和最大输出 token 数。 |
| `request_timeout_seconds` | 单次模型请求的超时秒数，仍受本轮剩余时间预算约束。 |
| `parallel_tool_calls` | 可选，默认 `false`。设为 `true` 后向模型声明支持并行工具调用，并允许同批只读工具并发执行。 |

可用 `AGENT_P0_MODEL_CONFIG` 指定另一份 TOML 文件。`AGENT_P0_TOOLS` 指向测试工具配置，`AGENT_P0_TOOL_URL` 指向独立测试服务。

```powershell
.\.venv\Scripts\python.exe -m uvicorn desk.personal:create_app --factory --host 127.0.0.1 --port 8765
```

工具配置文件是 JSON 数组。每项包含 `name`、`description`、`path`、`fields` 和 `read_only`。暂不使用工具时，可将文件内容设为 `[]`，仍需设置 `AGENT_P0_TOOL_URL` 为有效的 HTTP 服务根地址。独立测试服务、测试数据和回放脚本保留在本地。

## 代码模块

| 路径 | 职责 |
|---|---|
| `desk/personal.py` | FastAPI 应用入口，加载配置并组装各模块。 |
| `desk/agent/` | 原生 Python 异步循环、任务状态、消息队列、事件和工具调用。 |
| `desk/conversations/` | 会话 API、Cookie 校验和内存存储。 |
| `desk/models/` | 模型配置和 Chat Completions 适配。 |
| `desk/tools/` | 只读工具注册、参数校验和执行。 |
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

一个 Agent 同时只运行一个任务。`prompt()` 以传入的 `history` 开始新任务。`resume(text)` 回答追问，保留已获得的工具结果。`continue_run()` 在失败且消息以用户输入或工具结果结束时重试，步数耗尽后不能继续。返回的状态是快照。

同一事件循环里的其他协程可调用 `steer(text)` 在下一次推理前补充要求、`follow_up(text)` 在本次回答后追加任务，或用 `abort()` 取消运行。补充消息不会中止已发出的请求。取消可中止异步等待，无法回滚外部操作或强制停止线程中的同步函数。

| 扩展点 | 约定 |
|---|---|
| [消息与决策](desk/agent/types.py) | 模型返回 `Reply`、`Call` 或 `ToolCalls`。Chat Completions 适配器单轮最多接受 16 个调用，调用编号必须唯一。工具结果按请求顺序回填。`ask_user` 必须单独调用。 |
| `Hooks` | `transform_context(messages)` 返回模型所需的消息副本。`before_tool_call(call)` 返回拒绝代码或 `None`。`after_tool_call(call, result)` 返回处理后的结果。 |
| [事件订阅](desk/agent/events.py) | 可订阅运行、轮次、消息和工具执行的开始与结束事件，以及 `waiting_input`。监听器可同步或异步，须及时返回。 |
| 增量更新 | 自定义模型异步生成器可先产生文本增量，最后产生完整决策。工具异步生成器可先产生进度字典，最后产生带 `status` 的结果。只有最终消息写入上下文。 |

内置 Chat Completions 适配器目前读取完整 JSON。HTTP 接口仍返回完整回复。中途控制、事件订阅和主动重试通过 Python 接口使用。会话和暂停任务保存在单进程内存中，重启后清空。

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
