"""个人空间、企业成员、邀请与版本授权。"""

from database.migrations.sql import execute_file

revision = "0003_workspaces"
down_revision = "0002_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """完成表结构、可信管理入口和旧账号补齐，所有操作共用同一迁移事务。"""
    execute_file("009_workspaces.sql")
    execute_file("010_membership.sql")
    execute_file("011_workspace_agents.sql")


def downgrade() -> None:
    """仅在能完整恢复旧约束且不会丢失业务数据时回退。"""
    execute_file("rollback/0003_workspaces.sql")
