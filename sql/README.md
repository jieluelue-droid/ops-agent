# PostgreSQL 建库与迁移

项目使用 PostgreSQL 18。默认连接本机 `127.0.0.1:5432` 的 `ops_agent` 库，业务表位于 `agent` 模式。FastAPI 按需打开连接，启动时不执行 DDL。账号、登录、个人及企业空间、成员、邀请、助手版本、资源绑定和管理审计已入库。对话、模型选择、消息、任务状态、检查点、运行事件、工具回执和证据由完整服务按成员隔离保存。

## 已初始化的开发机

在已创建三个专用角色的环境中，进入项目根目录执行以下命令。重复运行 `upgrade head` 只会应用尚未执行的版本。只有首版两个角色的旧环境，先按下一节说明单独执行 `bootstrap_auth.psql`。

```powershell
uv sync --locked
uv run alembic current
uv run alembic upgrade head
uv run alembic check
```

启动方式和模型配置见 [后端说明](../BACKEND.md#启动与配置)。服务启动后，`GET /health` 检查进程，`GET /ready` 检查业务和认证账号能否使用数据库及迁移版本是否匹配。就绪时返回 HTTP 200，数据库不可用或版本不符时返回 503。

## 首次部署与旧库升级

只在没有同名项目库和角色的新实例执行 [bootstrap.psql](bootstrap.psql)。已有 `ops_agent` 库的环境跳过第一次建库。管理员在项目数据库中另行执行 [bootstrap_auth.psql](bootstrap_auth.psql) 一次，创建认证账号。脚本遇到同名对象即停止，通过 psql 的 `\password` 提示输入各自的密码。生产部署为三个角色使用不同的强凭据。

```powershell
$psql = "$env:LOCALAPPDATA\Programs\PostgreSQL\18\bin\psql.exe"
$env:PGCLIENTENCODING = "UTF8"
# 只在新实例建库
& $psql -X -h 127.0.0.1 -p 5432 -U postgres -d postgres -f sql/bootstrap.psql
# 只在尚未创建认证角色时执行，新实例和首版旧库均适用
& $psql -X -h 127.0.0.1 -p 5432 -U postgres -d ops_agent -f sql/bootstrap_auth.psql
```

- `ops_agent_migrator` 拥有 `agent` 模式和其中的表，负责 Alembic 迁移。它没有创建数据库、管理角色或绕过行级安全的权限。
- `ops_agent_app` 供 FastAPI 使用。它没有建表权限，不能直接读取用户密码或登录会话。成员与资源通过受限函数管理，运行数据按需读写，审计仅追加，管理员和所有者可以查询本空间的审计记录。
- `ops_agent_auth` 供 [认证模块](../auth/service.py) 使用，按列访问账号和登录会话，独立维护短期计数。没有对话访问和成员管理权限。
- 默认角色名与授权脚本配套。使用自定义登录名时，同步分配对应的权限。生产环境为应用和迁移分别提供凭据，应用进程无需持有迁移密码。

连接选项见 [config/database.toml](../config/database.toml)。构造参数优先于 `AGENT_DB_*` 环境变量，环境变量优先于项目根目录的本地 `.env` 和 TOML。建议只在环境变量或 PostgreSQL 密码文件中提供凭据。Windows 默认密码文件是当前用户的 `%APPDATA%\postgresql\pgpass.conf`，条目按主机、端口、数据库和账号匹配。凭据文件要限制为当前用户可读。

| 配置项 | 说明 |
| --- | --- |
| `AGENT_DB_HOST`、`AGENT_DB_PORT`、`AGENT_DB_NAME` | PostgreSQL 主机、端口、数据库名 |
| `AGENT_DB_USER`、`AGENT_DB_PASSWORD` | 应用账号和密码 |
| `AGENT_DB_AUTH_USER`、`AGENT_DB_AUTH_PASSWORD` | 独立认证账号和密码 |
| `AGENT_DB_AUTH_POOL_SIZE` | 每个工作进程的认证连接数上限，默认 3，不额外溢出 |
| `AGENT_DB_MIGRATION_USER`、`AGENT_DB_MIGRATION_PASSWORD` | 迁移账号和密码 |
| `AGENT_DB_SSL` | 本机默认 prefer。远程生产环境建议配置信任证书并使用 verify-full |
| `AGENT_DB_POOL_SIZE`、`AGENT_DB_MAX_OVERFLOW` | 每个工作进程的常驻连接上限和额外连接上限。默认分别为 5 和 5 |
| `AGENT_DB_POOL_TIMEOUT`、`AGENT_DB_POOL_RECYCLE` | 等待连接和连接回收时间，单位为秒 |
| `AGENT_DB_CONNECT_TIMEOUT`、`AGENT_DB_COMMAND_TIMEOUT` | 建立连接和执行业务 SQL 的超时秒数 |

配置好凭据后执行上方的 `uv run alembic upgrade head` 和 `uv run alembic check`。当前共 19 张业务表，其中 16 张强制启用行级安全。另有一个校验账号状态的视图和 Alembic 管理的版本表。连接数预算按每进程的业务常驻、溢出和认证池相加计算，默认上限共 13 个。

## 表结构与版本记录

| 脚本 | 负责的表或策略 |
| --- | --- |
| [001_identity.sql](001_identity.sql) | tenants、users、tenant_members、login_sessions |
| [002_agents.sql](002_agents.sql) | agents、agent_versions、tenant_resources、agent_version_resources |
| [003_conversations.sql](003_conversations.sql) | conversations、tasks、messages、message_requests |
| [004_execution.sql](004_execution.sql) | task_checkpoints、tool_calls、task_events、evidence_records |
| [005_audit.sql](005_audit.sql) | audit_logs |
| [006_tenant_isolation.sql](006_tenant_isolation.sql) | 租户、会话和审计的行级安全策略 |
| [007_runtime_access.sql](007_runtime_access.sql) | active_user 视图、有效账号检查和运行权限 |
| [008_auth.sql](008_auth.sql) | auth_rate_limits、身份列级授权、停用账号或修改密码哈希时撤销登录 |
| [009_workspaces.sql](009_workspaces.sql) | tenants 增加 tenant_type、personal_user_id，调整成员唯一索引，新建 tenant_invitations，初始化个人与企业空间 |
| [010_membership.sql](010_membership.sql) | 邀请、加入、退出、角色调整、所有权转移与审计函数 |
| [011_workspace_agents.sql](011_workspace_agents.sql) | 默认助手和模型入口、旧账号个人空间补齐、助手发布、授权与资源状态 |
| [012_conversation_models.sql](012_conversation_models.sql) | conversations 和 tasks 增加 model_id，message_requests 增加输入消息定位索引 |

[会话迁移 0004_conversations](../database/migrations/versions/0004_conversations.py) 复用 003 和 004 的表，旧数据使用 `default`。会话保存最近选择，任务固定实际选择，两个字段只记录公开编号。已有内存会话无法随数据库迁移补录。[回退脚本](rollback/0004_conversations.sql) 在存在非默认选择或活动任务时拒绝回退。

[空间迁移 0003_workspaces](../database/migrations/versions/0003_workspaces.py) 在一个事务内执行 009 至 011。旧租户按企业保留，旧账号补齐独立个人空间。迁移前检查同一个企业是否存在多个未撤销的 owner，遇到冲突需要先明确所有权。此版本使用固定搜索路径和仅授予业务角色的管理函数，授权策略与默认角色名配套。

注册事务通过触发器一并创建用户、个人空间、成员、默认助手和平台模型入口。企业创建由登录账号发起。应用业务角色只能通过受限入口查询本人的空间并取得成员编号。退出和移除后旧编号封存，再加入生成新编号。平台模型配置保存在服务器，数据库的模型资源只控制本空间能否使用平台模型。

[空间回退](rollback/0003_workspaces.sql) 仅用于空库或可安全撤销的初始化数据。存在邀请、成员历史冲突、个人空间业务数据或管理历史时会拒绝回退。生产变更前应先备份。

[首版迁移](../database/migrations/versions/0001_initial.py) 执行 001 到 007，[认证迁移](../database/migrations/versions/0002_auth.py) 执行 008。由 Alembic 维护版本，避免逐个运行这些脚本。迁移失败后先排查原因，修复后重试。[回退认证](rollback/0002_auth.sql) 会撤销全部登录并丢弃限流计数，保留用户和登录历史。首版的[回退脚本](rollback/0001_initial.sql)只允许回退空库，不能替代备份与数据恢复。

**每次新增表或字段必须同步更新本目录。**

1. 保留已发布脚本，新增按编号排列的模块增量文件，例如 `012_conversations_add_summary.sql`，同步更新 [ORM 模型](../database/models/)。
2. 用 `uv run alembic revision -m "add conversation summary"` 创建版本。在 `upgrade()` 中调用 `database.migrations.sql.execute_file` 执行这个文件，明确回退方案。不要在脚本中手写 `BEGIN` 或 `COMMIT`。
3. 新业务表需要租户复合外键、索引、行级安全策略和最小授权。先在独立测试库验证升级、回滚和权限，再执行正式迁移。使用 `uv run alembic upgrade head --sql` 可离线审阅完整 SQL。用 `uv run alembic check` 比较 ORM 与表结构，单独测试策略和授权。

## 业务事务

由服务端根据已验证的登录身份和成员关系创建 `TenantContext`。不要信任客户端或模型传入的成员 ID。一次事务只使用一个身份。以下示例供接入认证后的路由调用。

```python
from sqlalchemy import select

from database import Database, TenantContext
from database.models import Conversation


async def my_conversations(db: Database, identity: TenantContext):
    """列出当前成员可见的最近 20 个会话。"""
    async with db.transaction(identity) as session:
        rows = await session.scalars(
            select(Conversation)
            .where(Conversation.status == "active")
            .order_by(Conversation.last_message_at.desc().nulls_last(), Conversation.id)
            .limit(20)
        )
        return list(rows)
```

FastAPI 路由通过 `request.state.database` 取得该应用的连接池。事务开始时绑定 `app.user_id`、`app.tenant_id` 和 `app.member_id`，核对账号、企业及成员状态。正常结束自动提交，抛出异常或取消时回滚。事务结束自动释放身份和会话。需要提前获得新行 ID 时使用 `await session.flush()`。不要在事务中等待模型、外部工具或用户输入。

行级安全保护数据库内的访问，需要配合可信认证入口。业务服务不能给客户端开放任意 SQL，也不能直接把模型生成的值作为租户身份。

## 本地验证

在保留本地 `tests/` 的工作副本中，执行 `uv run pytest -q tests/test_database.py` 可检查配置、映射、离线迁移和数据库不可用时的就绪响应。

真实 PostgreSQL 联调使用单独的临时库。仅在专用的本地测试终端提供 `OPS_AGENT_TEST_ADMIN_PASSWORD`、`AGENT_DB_MIGRATION_PASSWORD`、`AGENT_DB_AUTH_PASSWORD` 和 `AGENT_DB_PASSWORD`，或配置能够匹配临时库的 PostgreSQL 密码文件。管理员凭据只供测试进程建立和清理临时库使用。不要在应用中设置测试开关或管理员凭据。

```powershell
$env:OPS_AGENT_TEST_PG = "1"
try {
    uv run pytest -q tests/test_postgres.py tests/test_auth_postgres.py tests/test_tenants_postgres.py
} finally {
    Remove-Item -LiteralPath Env:OPS_AGENT_TEST_PG
}
```

上述测试在本机 5432 端口创建随机命名的 `ops_agent_check_*` 临时库，使用实际的迁移、业务和认证角色，验证迁移回滚、租户隔离、登录与撤销、认证权限、审计和连接复用。结束后只清理本次创建的测试库。
