"""增加账号认证权限、登录撤销及共享频率限制。"""

from database.migrations.sql import execute_file

revision = "0002_auth"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """保留已有账号和会话，启用受限的全局认证入口。"""
    execute_file("008_auth.sql")


def downgrade() -> None:
    """关闭认证入口并撤销登录，账号信息保持不变。"""
    execute_file("rollback/0002_auth.sql")
