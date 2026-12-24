# 通用 Agent

项目面向企业生产环境开发。原生 Python 异步 [Agent Core](agent/agent.py) 支持多轮会话、外部模型、[Skills](BACKEND.md#按需使用-skills) 以及统一注册的 [Python、HTTP](BACKEND.md#自定义工具) 和 [MCP 工具](BACKEND.md#接入-mcp-工具)。默认不附带业务技能，不连接 MCP 服务。

注册后自动获得个人空间和默认助手，也可以创建企业或接受邀请加入多家企业。各空间独立管理成员、助手版本与扩展权限。账号、登录状态、空间和管理记录保存在 [PostgreSQL](sql/README.md)。私聊按空间和成员隔离，会话、消息、任务检查点、工具调用、已采集的证据和用量都写入 PostgreSQL。重启后可继续追问和恢复中断的运行。

**用户可以选择平台提供的模型。** [登录](BACKEND.md#用户认证) 后通过 `GET /tenants` 选择空间，`GET /tenants/{tenant_id}/models` 查看可用模型。创建会话或开始新任务时可传 `model_id`。省略时沿用当前选择，新会话默认使用 `default`。平台维护[模型清单](config/models.toml)和凭据。详见[选择模型与开始对话](BACKEND.md#选择模型与开始对话)。

执行 `uv run alembic upgrade head` 将数据库升级到 `0004_conversations` 后，可单独运行认证和成员管理服务，无需模型密钥。

```powershell
uv run uvicorn personal:create_auth_app --factory --host 127.0.0.1 --port 8765
```

打开 [Swagger](http://127.0.0.1:8765/docs) 即可测试。平台配置好[默认模型](config/model.toml)后，把上面的入口换成 `personal:create_app` 即可使用模型选择、助手管理和会话接口。

## Streamlit 交互界面

完成[数据库初始化](sql/README.md)并按[后端说明](BACKEND.md)设置模型密钥后，在项目根目录分别打开两个终端。已有后端时只需执行第二条命令。

```powershell
uv run uvicorn personal:create_app --factory --host 127.0.0.1 --port 8765
uv run --group ui streamlit run streamlit_app.py
```

打开 [http://127.0.0.1:8501](http://127.0.0.1:8501)，注册并登录。左侧切换空间，右侧选择助手和模型，输入消息即可开始。每条回复下方可展开任务详情。管理入口随角色变化。使用 `personal:create_auth_app` 时只能操作账号、空间和成员，聊天和助手管理需要完整后端。

侧栏按当前空间列出最近对话，支持翻页和查看归档。在“管理对话”中可重命名、归档或恢复。回复会逐段显示，可以查看工具进度、停止生成或取消追问。断线后点“重试原消息”，进程中断后可在原会话点“从断点继续”。详见[会话接口](BACKEND.md#会话-api)。后端地址默认是 `http://127.0.0.1:8765`，可在启动前端前设置 `$env:OPS_AGENT_API_URL` 指向可信服务。

[运行说明](BACKEND.md) · [插件配置](config/agent.toml) · [开发业务插件](BACKEND.md#开发业务插件) · [MVP 与迭代路线](docs/个人Agent-MVP与迭代路线.md)
