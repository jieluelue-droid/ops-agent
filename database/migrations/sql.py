"""以项目 sql/ 中的 PostgreSQL 脚本作为实际执行的迁移内容。"""

from alembic import op

from database.config import ROOT


def execute_file(name: str) -> None:
    """整份脚本交给 PostgreSQL 解析，保留 DO 块内的分号和原有事务。"""
    sql = (ROOT / "sql" / name).read_text(encoding="utf-8")
    if op.get_context().as_sql:
        op.get_context().impl.static_output(sql)
        return
    connection = op.get_bind().connection.dbapi_connection
    connection.run_async(lambda driver: driver.execute(sql))
