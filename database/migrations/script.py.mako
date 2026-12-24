"""${message}"""

from alembic import op
import sqlalchemy as sa
${imports if imports else ""}

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}


def upgrade() -> None:
    """按 sql/ 中对应的增量脚本升级数据库。"""
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    """回退本次变更，保留已存在的业务数据。"""
    ${downgrades if downgrades else "pass"}
