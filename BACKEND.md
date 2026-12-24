# 通用 Agent 后端

## 启动与配置

平台启动时先读取 [插件配置](config/agent.toml)，默认的 `configured` 模型插件读取 [模型配置](config/model.toml)。部署人员将 `url` 改为完整的请求地址，`name` 改为供应商的模型 ID，在服务端设置密钥环境变量，修改后重启。终端用户只需[选择模型](#选择模型与开始对话)。

首次运行或更新依赖后，在项目根目录执行 `uv sync --locked`。默认不附带业务技能，MCP 需要显式配置。升级到 `0004_conversations` 后，完整服务通过 PostgreSQL 保存会话、执行记录、证据和检查点。Milvus 暂缓。

数据库使用 PostgreSQL 18、SQLAlchemy 2.x 和 asyncpg。新环境按 [建库与迁移说明](sql/README.md) 完成首次初始化。从 `0001_initial` 升级的环境需要先创建认证账号，再执行 `uv run alembic upgrade head`。FastAPI 生命周期管理连接池，启动时不自动建表。默认连接地址、账号和超时见 [数据库配置](config/database.toml)。密码从环境或 PostgreSQL 密码文件读取。

用户认证使用独立的数据库连接池。注册时自动创建个人空间、本人的所有者身份和默认助手。业务请求按空间核实成员关系，将用户、空间和成员 ID 组成 [TenantContext](database/tenant.py)，通过 `request.state.database.transaction(identity)` 开启短事务。应用等待模型和工具时会归还数据库连接。

| 模型配置项 | 用途 |
|---|---|
| `api` | 可选，显式设置 `openai-responses` 或 `openai-completions` 时优先使用指定协议。省略时，路径以 `/responses` 结尾的地址使用 Responses，其他地址使用 Chat Completions。 |
| `url` | 完整的请求地址。程序不会自动添加或替换接口路径。 |
| `name` | 请求中的模型 ID。 |
| `api_key_env` | 存放 API Key 的环境变量名，默认是 `AGENT_MODEL_API_KEY`。无需鉴权的服务可省略。 |
| `trust_env` | 省略时为 `false`。当前 [model.toml](config/model.toml) 设为 `true`，该模型的普通和流式请求均使用 HTTPX 的环境代理及证书设置。可通过 `HTTPS_PROXY` 指定代理，`NO_PROXY` 指定直连地址。Windows 上未设置代理环境变量时可使用系统代理。HTTP 工具和 MCP 独立配置。 |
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

现有 Python 和 HTTP 工具无需改写。Responses 适配器使用 `store=false`，由应用按原顺序回传工具调用及其关联的推理项，再按 `call_id` 追加工具结果。两种协议都支持 JSON 和 SSE，完整接收函数参数并确认上游结束后才执行。

```powershell
.\.venv\Scripts\python.exe -m uvicorn personal:create_app --factory --host 127.0.0.1 --port 8765
```

## 用户认证

完整 Agent 已包含认证和空间管理。只验证登录、企业成员和邀请时可在项目根目录运行下方命令，无需模型 API Key。这个入口不挂载模型、助手和会话接口。PyCharm 的模块名称填 `uvicorn`，参数填 `personal:create_auth_app --factory --host 127.0.0.1 --port 8765`。

```powershell
uv run uvicorn personal:create_auth_app --factory --host 127.0.0.1 --port 8765
```

打开 [Swagger](http://127.0.0.1:8765/docs)，按顺序展开接口，点击 **Try it out**，填写参数后执行。使用自己的邮箱和新密码。邮箱会去掉首尾空格并统一大小写。当前只校验邮箱格式，不发送验证邮件。

| 顺序 | 接口 | 输入与结果 |
| --- | --- | --- |
| 1 | `POST /auth/register` | JSON 包含 `email`、`password`、可选的 `display_name`。注册密码 12 至 128 个字符，不能全为空白。返回 201 和用户资料，仍需登录。 |
| 2 | `POST /auth/login` | JSON 只传 `email` 和 `password`。成功返回 200 和用户资料，浏览器自动保存 `ops_session`。 |
| 3 | `GET /auth/me` | 无需参数，返回当前用户的 `id`、`email`、`display_name`。 |
| 4 | `POST /auth/logout` | 无需参数，撤销本次登录并清除 Cookie。重复退出均返回 204。此时再次查询 `/auth/me` 返回 401。 |

浏览器中保持使用同一个主机名，避免在 `localhost` 与 `127.0.0.1` 之间切换。不需要手动复制令牌。使用 API 客户端时启用 Cookie 管理。完整服务可以在第 3 步后调用 [会话 API](#会话-api)。没有登录时会话接口返回 401，访问其他账号的会话返回 404。旧版匿名 Cookie 无法登录。

重复注册返回 409，登录密码错误、账号不存在或停用统一返回 401。校验失败返回 422，认证存储不可用返回 503。限流时返回 429，按 `Retry-After` 指定的秒数稍后重试。注册默认开放，可按部署要求关闭。

密码通过 Argon2id 加盐哈希。每次登录会替换当前浏览器原有的登录令牌，数据库只保存令牌摘要。退出不会影响其他设备。停用账号或替换密码哈希会撤销原有登录，恢复账号不会恢复旧登录。用户登录状态、对话和任务可以跨服务重启保留。

| 环境变量 | 默认值 | 作用 |
| --- | --- | --- |
| `AGENT_AUTH_ALLOW_REGISTRATION` | `true` | 控制是否开放注册，不影响已有账号登录。 |
| `AGENT_AUTH_SESSION_TTL_SECONDS` | `2592000` | 登录固定有效期为 30 天，访问不会自动续期。 |
| `AGENT_AUTH_COOKIE_SECURE` | `false` | HTTPS 总是设置 Secure。生产环境设为 `true`，拒绝明文 HTTP 的认证和会话请求。 |
| `AGENT_AUTH_WINDOW_SECONDS` | `60` | 多进程共享的注册、登录计数窗口。 |
| `AGENT_AUTH_REGISTRATION_LIMIT` | `10` | 每个来源地址在窗口内的注册请求上限。 |
| `AGENT_AUTH_LOGIN_LIMIT`、`AGENT_AUTH_IP_LOGIN_LIMIT` | `10`、`60` | 每个邮箱和每个来源地址在窗口内的登录请求上限，成功请求也计入。 |
| `AGENT_AUTH_HASH_CONCURRENCY` | `2` | 每个进程同时执行的密码哈希与校验任务上限。 |

登录 Cookie 使用 `HttpOnly` 和 `SameSite=Strict`。浏览器写入请求须同源。通过反向代理部署时保留原始 Host，只允许可信代理转发协议和客户端地址。生产环境需要 HTTPS、独立强密码和受控的注册策略。不要在日志里记录请求体、Cookie 或密码。

## 选择模型与开始对话

用完整服务 `personal:create_app` 登录后，可在 Swagger 中完成以下操作。

1. 调用 `GET /tenants`。选择一条空间记录，用它的 `id` 填写后续路径的 `tenant_id`。标有 `is_default: true` 的是个人空间。不同标签页可以同时打开不同空间。
2. 调用 `GET /tenants/{tenant_id}/models` 查看模型。每项只返回 `id`、`name`、`is_default`。调用 `GET /tenants/{tenant_id}/agents` 查看可用助手。
3. 调用 `POST /tenants/{tenant_id}/conversations`。可直接提交空对象，也可提交 `{"agent_code":"default","model_id":"default"}`。响应中的 `id` 是会话编号 `cid`。
4. 调用 `POST /tenants/{tenant_id}/conversations/{cid}/messages`。每条新消息生成一个新的 UUID。下面的示例假设第 2 步返回了 `fast`。

```json
{
  "message_id": "7e6e8670-9857-464f-98af-25fb69bcbc21",
  "text": "请接着解释刚才的结论",
  "model_id": "fast"
}
```

新会话省略模型时用 `default`。后续省略时沿用会话上次的选择。新任务使用同一会话最近 8 条消息的文字，切换模型后这部分内容也会发给新模型。回复和任务详情返回本次实际选用的 `model_id`。追问期间保留原模型、助手版本和任务编号，尝试换模型返回 409。相同 `message_id` 只用于重发原请求，修改正文或模型选择返回 409。未知或越权的模型编号返回 403。提交地址、密钥等额外字段返回 422。

### 平台登记模型

`default` 自动使用已有模型配置。[config/models.toml](config/models.toml) 默认只有空的附加清单。平台为每个附加模型准备一份与 `model.toml` 格式相同的配置，用 `api_key_env` 指定服务端环境变量名。模型可以分别使用 Chat Completions 和 Responses。下例将 `config/fast.local.toml` 登记为可供所有空间选择的模型。

```toml
[models.fast]
name = "快速模型"
path = "fast.local.toml"
roles = ["owner", "admin", "member"]
```

`fast` 是公开编号，`name` 是展示名称。省略 `roles` 允许全部角色。要限定空间，在同一段中增加 `tenant_ids` 字符串数组，填写允许的空间 UUID。两项同时配置时须同时满足。配置路径相对清单文件解析，可用 `AGENT_MODELS` 或 `create_app(models_path=...)` 替换清单。重复编号、空授权范围或缺少所需密钥会阻止启动。环境变量和本地配置由部署方维护。仓库内的默认模型地址和名称是示例值。

## 空间与成员

`POST /tenants` 提交 `{"name":"示例企业"}` 创建企业，当前账号成为所有者。一个账号可加入多家企业。下面的路径均以 `/tenants/{tenant_id}` 开头。个人空间仅本人使用，不开放企业邀请、成员管理、退出和转让。

| 接口 | 作用与权限 |
| --- | --- |
| `GET /members`、`GET /invitations` | 所有者与管理员查看成员和待接受邀请。 |
| `POST /invitations` | 提交 `email` 和可选的 `role`。管理员只能邀请普通成员，所有者还可邀请管理员。返回一次性 `token`，有效期 7 天。 |
| `POST /invitations/accept` | 用受邀邮箱登录后提交 `token`。邀请与企业、邮箱和邀请人当前权限绑定。 |
| `DELETE /invitations/{invitation_id}` | 撤销邀请，管理员只能撤销普通成员邀请。 |
| `POST /members/{member_id}/suspend`、`POST /members/{member_id}/restore` | 临时停用或恢复。管理员限操作普通成员，恢复后保留原成员编号。 |
| `DELETE /members/{member_id}`、`POST /leave` | 管理者移除成员或本人退出。重新加入时生成新成员编号，不能访问旧身份的私聊。 |
| `PATCH /members/{member_id}`、`POST /transfer` | 所有者可提交 `role` 在 admin 和 member 之间切换他人角色，或提交 `member_id` 转让所有权。转让后原所有者成为管理员。所有者退出前需先转让。 |
| `GET /audit-logs` | 所有者和管理员查看本空间的操作摘要。可用 `limit` 和 `offset` 翻页。 |

目前不发送邀请邮件，也未核验邮箱所有权。邀请人通过可信渠道把空间编号和邀请码交给受邀本人。管理员和所有者都不能读取其他成员的私聊。登录 Cookie 只确定用户，切换空间不会改变旧任务归属。

## 空间助手与扩展

个人空间和新企业都自带 `default` 助手，允许平台模型及内置追问和任务上下文。独立 Agent 工厂的全局工具、技能和 MCP 凭据不会自动共享给任何空间。每个空间可以发布自己的助手。

1. 平台在 `config/workspaces/<空间 UUID>/research/agent.toml` 放入可信配置。例如写入 `[agent]` 和下一行 `tools = []`。可用 `AGENT_WORKSPACES` 或 `create_app(workspace_root=...)` 指定根目录。该目录在本地维护，按版本使用独立的子目录名。
2. 所有者或管理员通过 `GET /tenants/{tenant_id}/profiles` 查看配置名。所有者向 `POST /tenants/{tenant_id}/agents/helper/versions` 提交 `{"name":"资料助手","profile":"research","allowed_roles":["owner","admin","member"]}`，即可发布 `helper`。省略 `profile` 时使用默认配置。
3. 创建会话时传 `"agent_code":"helper"`。新任务使用新发布的版本，追问保留原版本。保留旧版扩展文件直至任务结束，文件变更会使旧摘要失效。省略 `allowed_roles` 时保留已有授权，首次发布默认对该空间全部角色开放。
4. 所有者可用 `PATCH /tenants/{tenant_id}/agents/helper` 提交 `allowed_roles` 调整角色，必须保留 `owner`。所有者和管理员可通过 `GET /tenants/{tenant_id}/resources` 查看资源，再用 `PATCH /tenants/{tenant_id}/resources/{resource_id}` 提交 `{"enabled":false}` 停用资源。模型资源控制整个平台模型入口。

空间清单省略 `tools` 时按空列表处理，禁止指定 `model`。HTTP 工具须同时指定清单路径和服务地址。技能和工具文件放在该配置目录内，禁止外部链接。Python 工具与 MCP stdio 授权分别用 `workspace_tools` 和 `workspace_stdio` 传入，以空间 UUID 对象为键。模型、工具调用和追问恢复会重新检查授权，已经发出的外部操作无法撤回。

## 按业务选择插件

以下示例适用于独立 Agent 工厂 `app.state.agent_factory()`，项目默认配置使用工具循环、结构化任务上下文和[目录技能](#按需使用-skills)。使用 `create_app(profile_path=...)` 或环境变量 `AGENT_PROFILE` 切换全局配置，显式路径优先。相对路径按配置所在目录解析。空间会话按[空间助手与扩展](#空间助手与扩展)发布配置。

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
.\.venv\Scripts\python.exe -m uvicorn personal:create_app --factory --host 127.0.0.1 --port 8765
```

| 配置项 | 内置选项与行为 |
|---|---|
| `loop` | `react` 允许多轮工具调用。`single_turn` 只请求文本回答，意外的工具调用会被拒绝。 |
| `context` | `structured` 提供 `set_task_context`。`transcript` 仅提供消息记录，不开放该工具。受限参数始终由内核检查，后者需要宿主通过 `scope_resolver` 提供可信范围。 |
| `model` | `configured` 复用原有模型配置。通过 `[plugins."model.configured"]` 下的 `path` 可为当前助手指定单独的模型文件。 |
| `tools` | 默认 `["http", "python"]`。HTTP 工具使用原有环境变量或配置段中的 `path` 和 `base_url`。Python 工具由宿主通过 `local_tools` 传入。添加 `"mcp"` 后按[服务配置](#接入-mcp-工具)发现工具。空列表禁用业务工具，`react` 的内置控制工具仍可用。 |
| `skills` | `directory` 发现并按需加载技能。原有 `markdown` 仍支持通过 `[plugins."skills.markdown"]` 的 `path` 固定注入可信文本。两种方式可同时启用。 |
| `evidence` | 默认省略。选择 `memory` 后按调用顺序登记观测，也可以注册自定义插件。见 [证据管理](#证据管理)。 |
| `max_tool_calls` | 默认 `max_steps × 16`，包含内部控制调用、被拒绝和失败的调用。整批超限时不执行该批。 |

### 开发业务插件

用 [PluginRegistry](plugins/registry.py) 显式登记可信的同步工厂或类。配置只选择注册名，不能指定 Python 导入路径。以下示例放在项目根目录的 `my_agent.py`，自定义策略先生成一份中间计划，之后根据工具结果作答。

```python
from personal import create_app
from plugins import ModelRequest, PluginRegistry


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

| [插件接口](agent/contracts.py) | 实现约定 |
|---|---|
| `loop.*` | `next_step(turn)` 返回 `ModelRequest`、`Call`、`ToolCalls` 或 `Reply`。中间文字用 `intermediate=True` 保留在本任务消息中。 |
| `context.*` | 声明布尔属性 `structured`，通过 `prepare(turn)` 返回模型可见的消息列表，确保工具请求与结果配对。 |
| `skills.*` | `instructions(turn)` 返回本轮说明或空字符串。需要按需读取时，可额外实现 `ToolSkillPlugin` 的两个方法，见[按需使用 Skills](#按需使用-skills)。 |
| `evidence.*` | `process(call, result, task_context)` 接收已通过执行检查的结果副本。返回 `EvidenceBatch` 由内核登记，直接返回工具结果字典则原样处理。异常会返回 `evidence_error`。 |
| `model.*` | 实现 `decide(messages, tools, timeout)` 或 `adecide(...)`，使用与内置适配器相同的消息与决策格式。 |
| `tools.*` | 工厂返回一组 `AgentTool` 实例或实现 `SessionToolProvider` 的对象。后者的 `open_tools()` 返回异步上下文管理器，进入时提供本次执行的工具，退出时释放连接。 |

Loop、上下文、技能、证据插件按请求创建。`resume`、`steer` 和模型重试沿用当前实例，新的 `prompt` 和排队的 `follow_up` 重新创建。`turn` 包含任务编号、步数、消息、任务上下文和证据引用的副本。模型、静态工具和工具提供方在应用启动时创建并共享，请勿在其中保存某个用户的任务状态。动态工具与连接按执行隔离。

插件运行于同一 Python 进程，只加载可信实现。内核约束通过其接口发起的模型和工具调用，无法隔离插件自己发起的系统访问。取消和超时可结束等待，无法强制终止已经运行的同步线程。独立 Python 调用可使用 `Agent(**load_profile("config/agent.toml"))`，其中 `load_profile` 从 `plugins` 导入。

## 按需使用 Skills

默认扫描[技能目录](skills/)，初始不包含任何业务技能。没有可用技能时，不向模型发送技能清单或技能读取工具。Skill 提供做事方法，查询外部数据需要单独注册已审核的工具。

### 新增和选择技能

1. 在已配置的根目录下创建一个子目录，例如 `skills/my-skill/`。按下面的模板编写 UTF-8 编码的 `SKILL.md`，替换名称、简介和正文。

   ```markdown
   ---
   name: my-skill
   description: 写明适用的用户意图和触发条件。
   ---

   写明执行步骤、可用资料的相对路径、输出要求和信息不足时的处理方式。
   ```

2. 如需模板，在同一技能目录下创建 `assets/template.md`，并在正文中写明相对路径。参考资料可以放在 `references/`。注意不要把凭据、私人文档或不可信文件放入这些目录，技能内容会发送给配置的模型。
3. 新任务会重新扫描目录。若 TOML 指定了 `include`，请将新名称加入清单并重启应用。以下配置只启用 `my-skill`。

   ```toml
   [agent]
   skills = ["directory"]

   [plugins."skills.directory"]
   roots = ["../skills"]
   include = ["my-skill"]
   ```

`roots` 支持多个可信目录，只扫描每个目录下的 `<技能名>/SKILL.md`。省略 `include` 可发现全部技能，设置为 `[]` 则不公开任何技能。完全关闭时将 `[agent]` 下的 `skills` 改为 `[]`，同时移除该插件的配置段。

文件头中的 `name` 必须与目录名一致，长度为 1 至 64 个字符，只用小写英文字母、数字和分隔词语的单个短横线。`description` 必填，最多 1024 个字符，可使用 YAML 多行字符串。文件头最多 16 KiB。其他元数据不授予任何工具权限。格式错误的技能会被跳过并在本地记录警告。配置的目录不存在、指定技能缺失、重名或与已注册的工具冲突时，任务以 `plugin_init` 结束。

### 模型如何加载和使用

| 阶段 | 模型看到的内容 |
|---|---|
| 发现 | 初次推理只提供技能名称、简介和读取工具。没有可用技能或该轮禁止调用工具时，不展示目录。 |
| 加载 | `load_skill({"name":"my-skill"})` 返回 `data.instructions`。模型据此决定是否查资料、追问或调用业务工具。 |
| 读取资料 | 激活后可调用 `read_skill_resource({"name":"my-skill","path":"assets/template.md"})`，正文在 `data.content` 中。重复读取同一项只返回 `already_loaded` 标记，原文保留在当前请求的上下文中。 |
| 结束和恢复 | 追问与重试沿用已读取的内容。新问题和排队的追加请求重新选择技能。宿主的历史记录只保留加载回执，模型最终回答中主动引用的文字仍会进入会话。 |

技能正文和每份资料各限 64 KiB。路径使用 `/`，仅允许技能内 `references/` 和 `assets/` 下的 UTF-8 文本，扩展名为 `.md`、`.txt`、`.json`、`.csv`、`.yaml`、`.yml` 或 `.toml`。禁止路径穿越、链接跳转、隐藏文件和执行脚本。未知技能返回 `skill_not_found`，尚未激活时读取资料返回 `skill_not_loaded`。越界、缺失和超限分别返回 `skill_resource_denied`、`skill_resource_unavailable` 和 `skill_too_large`。

技能工具受调用预算、超时和工具回调约束，含技能读取的批次按调用顺序执行。技能内容不会进入证据库，也不会确认业务范围。仅需固定提示词时，原有 `skills.markdown` 仍可在 `single_turn` 等纯文本模式下使用。

自定义按需技能可实现 [ToolSkillPlugin](agent/contracts.py)。`skill_tools()` 返回本次请求专用的只读 `AgentTool`，`on_skill_result(call, data)` 在宿主后置回调接受结果后更新状态，可返回公开技能名写入轨迹。需要范围授权或生成证据的查询应通过 `tools.*` 注册。

## 接入 MCP 工具

[MCP 插件](plugins/mcp/) 使用官方 Python SDK，支持 Streamable HTTP 与 stdio。当前开放工具发现和调用。服务端提示词、资源和脚本不自动加载。业务 Skill 与 MCP 独立配置，可以单独启用，也可以组合使用。

### 通过 HTTP 接入

在 [config/agent.toml](config/agent.toml) 已有的 `[agent]` 中将 `"mcp"` 加入 `tools`，在文件末尾添加服务段。下面是一份可单独保存到 `config/agent.local.toml` 的模板。替换示例地址、工具名和环境变量名后，用 `AGENT_PROFILE` 选择该文件并重启服务。

```toml
[agent]
tools = ["http", "python", "mcp"]
skills = ["directory"]

[plugins."skills.directory"]
roots = ["../skills"]

[plugins."tools.mcp".servers.sample]
transport = "streamable_http"
url = "https://mcp.example.com/mcp"
read_only_tools = ["lookup"]
token_env = "AGENT_MCP_SAMPLE_TOKEN"
timeout_seconds = 10
execution_mode = "sequential"
# 若 lookup 接收字符串参数 project_id，可绑定到已确认的 project 范围
# scope_bindings = { lookup = { project = "project_id" } }
```

- 每个服务有独立名称。继续添加 `[plugins."tools.mcp".servers.another]` 等配置段即可接入多个服务。服务名使用 1 至 48 个英文字母、数字、短横线或下划线。
- `url` 填写完整 MCP 端点。远程服务使用 HTTPS，本机回环地址也支持 HTTP。不要把凭据、查询参数或片段放在 URL 中。无需 Bearer 鉴权时省略 `token_env`，否则从指定的进程环境变量读取令牌。
- `read_only_tools` 必填，填写经审核的远端工具原名。未列出的工具不对模型开放。服务端明确声明工具可写或有破坏性时拒绝接入。没有声明时依赖宿主审核。请使用只读服务账号，服务本身仍须独立校验权限。
- 模型看到的名称为 `mcp_<服务名>__<工具名>`，工具原名中的点替换为下划线。例如 `sample` 服务的 `lookup` 对应 `mcp_sample__lookup`。公开名称最多 64 个字符，重名会被拒绝。向 MCP 发请求时仍使用原名。证据配置和执行轨迹使用公开名。
- `execution_mode` 默认串行。服务支持并行时设为 `parallel`，并在模型配置中开启 `parallel_tool_calls`。同批有串行工具时仍按顺序执行。

### 通过 stdio 接入

在宿主代码中登记可信进程。下面示例假设宿主已准备可通过标准输入输出通信的 `server.py`，路径需要替换。配置和技能只能选择登记过的名称，不能自行设置命令、参数或工作目录。

```python
import sys
from mcp import StdioServerParameters
from personal import create_app

app = create_app(
    profile_path="config/stdio.local.toml",
    mcp_stdio={"local": StdioServerParameters(
        command=sys.executable, args=["C:/trusted/mcp/server.py"],
    )},
)
```

对应的 `config/stdio.local.toml` 如下。

```toml
[agent]
tools = ["mcp"]

[plugins."tools.mcp".servers.local]
transport = "stdio"
read_only_tools = ["lookup"]
```

直接使用 Python 时可以向 `load_profile(..., mcp_stdio=...)` 传入相同的登记表。stdio 进程拥有宿主赋予的系统权限，请使用受控的运行账号和可信可执行文件。

### 验证与错误处理

从完整服务的 [Swagger](http://127.0.0.1:8765/docs) 登录、新建会话并发送请求。查看回复的 `trace`。技能加载成功时包含 `tool="load_skill"`、`skill` 和 `status="ok"`。外部工具成功时包含对应的 `mcp_...` 工具名。模型可能直接回答，未出现对应轨迹表示本次没有执行该工具。

首次需要工具时才握手并分页发现，纯文本的 `single_turn` 不连接 MCP。服务通过 `/health` 检查只表明 Agent 进程可用。同次执行的多轮工具调用复用连接。暂停、失败、取消和执行结束时释放连接，恢复、模型重试、追加问题和其他会话会重新连接。连接和调用受任务剩余时间约束，单个服务的发现和单次调用各自还受 `timeout_seconds` 限制。

任务结果确定后，所有 MCP 服务同时清理连接。HTTP 关闭通知额外等待最多 0.5 秒，超时后取消等待。stdio 子进程由 SDK 回收。连接关闭无法撤销已发出的请求。

| 情况 | 处理方式 |
|---|---|
| 配置无效、没有明确授权、令牌缺失或 stdio 未登记 | 加载配置失败，不启动连接。 |
| 建连、初始化、分页发现失败，授权项缺失、重名或参数定义无效 | 本次执行返回 `tool_provider_error`，不使用残缺的工具集合。 |
| 工具调用出错 | 向模型返回 `mcp_tool_error`、`tool_service_error` 或 `tool_timeout`，不转发服务内部异常。 |
| 工具调用成功 | 优先取 `structuredContent`，否则合并纯文本块。模型接收的 `data` 序列化后最多 64 KiB。超限返回 `tool_result_too_large`，无法解析的内容返回 `tool_protocol`。 |

MCP 调用经过与 Python、HTTP 工具相同的预算、参数、范围、回调和证据处理。配置与技能均不能替模型确认任务范围。连接中断时不会自动重放已发送的工具调用。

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

策略通过 `turn.evidence` 查看当前请求的引用。会话回复和任务查询仅在有记录时返回 `evidence` 元数据，不额外返回工具原文。范围、来源和限制说明会显示给调用方，避免映射敏感字段。任务完成后，会话中只保留引用快照。独立运行时证据在内存中。空间会话将观测写入 `evidence_records`，通过调用主键关联原始工具，追问和恢复时保留编号和采集时间。新的 `prompt` 重新编号。排队的 `follow_up` 清空前一问题的记录并继续编号，避免与同一任务历史中的编号混淆。

### 接入业务校验

通用接口见 [EvidenceAdapter 和 EvidenceValidator](evidence/types.py)。未提供校验器时，全部记录标为 `unverified`。宿主可用以下工厂注册自己的实现，配置中选择 `evidence = "business"` 并将参数段改为 `[plugins."evidence.business"]`。

```python
from evidence import EvidenceManager, EvidenceValidator
from plugins import PluginRegistry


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

from tools import ToolRegistry, tool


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
from personal import create_app

app = create_app(local_tools=[convert_temperature])
```

工具函数需要给每个输入参数标明类型。函数名和文档字符串默认用作名称和描述，也能用 `@tool(name="...", description="...")` 指定。参数支持整数、浮点数、布尔值、列表、Literal 枚举、嵌套 Pydantic 模型和默认值。工具返回可转换为 JSON 的业务数据，注册表统一包装成 `status` 和 `data`。

需要手写参数结构或报告进度时，继承 [AgentTool](tools/base.py)，声明 `name`、`description`、`parameters`，再实现 `execute(self, arguments)`。异步工具也可以实现 `async def execute(self, arguments, *, context)`，通过 `context.call_id`、`context.timeout` 获取调用信息，通过 `await context.update({"progress": 50})` 报告进度。注册时传入工具实例。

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

`prompt()` 用本次用户原文初始化 [TaskContext](agent/context.py) 的 `original_request` 和 `goal`。简单问题可以直接回答。复杂任务中，同一个模型可以单独调用内置工具 `set_task_context`，每次调用占用一轮模型决策。例如模型可提交以下参数。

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
| `personal.py` | FastAPI 应用入口，加载配置并组装各模块。 |
| `agent/` | 原生 Python 运行内核、内置循环策略、任务状态、消息队列和事件。 |
| `plugins/` | 注册插件、加载 TOML 配置并装配内置插件和业务扩展。 |
| `plugins/skills/`、`skills/` | 前者发现、加载可信技能，后者为默认的技能接入目录。 |
| `plugins/mcp/` | 校验服务配置、隔离连接、发现经授权的只读工具并适配调用结果。 |
| `evidence/` | 工具观测映射、校验接口、任务内证据登记和查询。 |
| `auth/` | 全局账号、密码哈希、登录撤销、身份校验和频率限制。 |
| `tenants/` | 成员与审计、平台模型清单、助手发布、资源装配和运行授权。 |
| `conversations/` | 会话、投递、执行记录、检查点、取消和流式接口。 |
| `database/` | PostgreSQL 配置、异步连接池、事务、租户身份检查、ORM 映射和 Alembic 迁移。 |
| `sql/` | 每个模块的建表或增量脚本、授权策略及回退脚本。 |
| `models/` | 模型配置、Chat Completions 和 Responses 协议适配。 |
| `tools/` | Python 函数与类工具、HTTP 工具、统一注册和 JSON Schema 校验。 |
| `transport/` | 模型和工具共用的 HTTP 请求与超时处理。 |

## Agent Core

可从 [Agent](agent/agent.py) 进入 [AgentRuntime](agent/runtime.py)。内核在每轮调用 [Loop 策略](agent/loop.py)，处理工具调用、追问和中途消息，在回答完成后取出排队的请求。每轮决策消耗一步，策略直接调用工具也计步。一个任务默认最多 8 步，追问和排队的请求共享剩余预算。每次启动、恢复或重试有 20 秒处理时间，用户等待时间不计入。

下例直接使用 Python 接口。调用方提供模型和工具注册表实例，FastAPI 应用在 [personal.py](personal.py) 中装配相同依赖。

```python
from agent import Agent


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
| [消息与决策](agent/types.py) | 模型返回 `Reply`、`Call` 或 `ToolCalls`。两种协议单轮最多接受 16 个调用，调用编号必须唯一。工具结果按请求顺序回填。`ask_user` 必须单独调用。 |
| `Hooks` | `authorize()` 在启动、推理、发现动态工具和调用工具前检查权限，配置后只有返回 `True` 才继续。`transform_context(messages)` 返回模型所需的消息副本。`before_tool_call(call)` 返回拒绝代码或 `None`。`after_tool_call(call, result)` 返回处理后的结果。 |
| [事件订阅](agent/events.py) | 可订阅运行、轮次、消息和工具执行的开始与结束事件，以及 `waiting_input`。监听器可同步或异步，须及时返回。 |
| 增量更新 | 自定义模型异步生成器可先产生文本增量，最后产生完整决策。工具异步生成器可先产生进度字典，最后产生带 `status` 的结果。只有最终消息写入上下文。 |

独立 Python 调用默认返回完整结果。空间会话的 `/messages` 使用普通请求，`/messages/stream` 使用 SSE。实时显示与最终提交分离，完整服务只把当前运行协程和临时增量留在进程内。

## 会话 API

下表的 `/conversations` 路径固定使用个人空间。企业和显式个人空间在路径前添加 `/tenants/{tenant_id}`。个人空间还支持简写 `GET /models` 和 `GET /agents`。完整请求示例见[选择模型与开始对话](#选择模型与开始对话)。

| 接口 | 用途 |
|---|---|
| GET `/health` | 仅探测服务进程。 |
| GET `/ready` | 验证业务与认证连接、角色、租户表的强制行级安全和迁移版本。成功返回 200，否则返回 503。 |
| POST `/conversations` | 为当前成员创建私聊，可传 `agent_code`、`model_id` 和 `title`。 |
| GET `/conversations` | 列出会话。支持 `status=active/archived/all`、`offset` 和 `limit`，默认最近 50 条活动会话。 |
| PATCH `/conversations/{cid}` | 传 `{"title":"资料整理"}` 改名，或传 `{"status":"archived"}` 归档，传 `{"status":"active"}` 恢复。归档前需完成或取消活动任务。 |
| POST `/conversations/{cid}/messages` | 用 `message_id` 和 `text` 发消息，可传 `model_id`。同编号同内容重发时复用已记录的回复。 |
| POST `/conversations/{cid}/messages/stream` | 请求体与普通发消息一致，按 SSE 格式返回进度和终态。 |
| GET `/conversations/{cid}` | 返回历史、模型和 `active_task`。可传 `limit` 取最近消息，下一页用 `before=上次的next_before`。 |
| GET `/conversations/{cid}/tasks/{task}/events` | 用 `after` 和 `limit` 增量读取执行轨迹、工具状态和已报告的 Token 数。 |
| POST `/conversations/{cid}/tasks/{task}/resume` | 重新认领中断的任务，返回完整结果，原进程仍在执行时复用原任务。 |
| POST `/conversations/{cid}/tasks/{task}/cancel` | 停止执行或取消追问，重复取消返回同一结果。已完成的外部操作无法撤回。 |
| GET `/conversations/{cid}/tasks/{task}` | 查看任务最近的回复和执行轨迹。 |

Agent 追问时返回 `waiting_input`。用新消息编号在原会话中补充信息，Agent 沿用原任务编号。

### 断线、重启与流式回复

- 断线后使用相同的 `message_id`、正文和模型参数重发。已完成的请求读取首次回复，运行中的请求加入同一任务。相同编号换正文或更改模型参数会返回 409。其他消息需等待当前执行结束。
- 进程退出后，读取会话的 `active_task`。处于 `waiting_input` 时用新编号补充回答。运行中断且 `recoverable=true` 时调用 `resume`，也可以原样重发消息。正常退出主动释放租约，进程意外停止后最长约 12 秒可接管。每条投递含首次执行最多认领 5 次。恢复由请求触发。
- 内核在模型请求前、工具批次前和追问时保存 JSON 检查点。恢复会重建已授权的插件、任务范围、证据和工具上下文，重用剩余步数。恢复时可能重新请求尚未完成的模型推理，可能产生额外用量。业务工具已完成则复用原结果，开始后未留下结果则标记 `outcome_unknown`，不自动重发这次调用。自定义有状态插件应实现 `checkpoint()` 和 `restore(data)` 并只保存必要的 JSON 状态。
- 流式请求返回 `text/event-stream`。用支持 POST 的流式 HTTP 客户端读取。每帧由 `event` 和一行 JSON `data` 组成，空行结束。首帧 `start` 提供 `task_id` 和 `model_id`，`turn_start` 表示新一轮，`delta.text` 是本轮文字。工具事件为 `tool_start`、`tool_update`、`tool_end`，按 `step` 和 `call_id` 区分并发调用。
- `final` 返回与普通接口一致的完整回复，结合 `phase` 判断结果。供应商实际报告的用量在 `usage` 中，缺失时不估算。连接已经建立后出错会收到 `error`。心跳注释可以忽略。增量不入库，重新连接可获取最终结果，先前文字片段不逐条重放。
- 反向代理需关闭 SSE 响应缓冲。工具主动上报的进度只应包含可公开的信息，密钥通过宿主注入。任务记录和检查点包含业务数据，应按空间设置数据访问和备份策略。

## 本地回归

在包含本地 `tests/` 目录的工作副本中执行以下命令。

```powershell
uv sync --frozen
.\.venv\Scripts\python.exe -m pytest -q
```
