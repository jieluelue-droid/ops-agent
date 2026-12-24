"""分开记录会话偏好的模型与本次任务实际使用的模型。"""

from database.migrations.sql import execute_file

revision = "0004_conversations"
down_revision = "0003_workspaces"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """补齐历史会话与任务的默认模型编号。"""
    execute_file("012_conversation_models.sql")


def downgrade() -> None:
    """保留消息，撤销模型选择字段和消息定位索引。"""
    execute_file("rollback/0004_conversations.sql")
