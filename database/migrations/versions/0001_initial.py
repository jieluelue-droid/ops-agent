"""创建多租户业务表、行级安全策略和运行账号权限。"""

from database.migrations.sql import execute_file

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """固定首版脚本清单，后续文件必须通过新的迁移版本执行。"""
    for name in (
        "001_identity.sql",
        "002_agents.sql",
        "003_conversations.sql",
        "004_execution.sql",
        "005_audit.sql",
        "006_tenant_isolation.sql",
        "007_runtime_access.sql",
    ):
        execute_file(name)


def downgrade() -> None:
    """首版只允许在空库中整体回退。"""
    execute_file("rollback/0001_initial.sql")
