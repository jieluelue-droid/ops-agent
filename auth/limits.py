"""用数据库原子更新短期请求计数，保证多个工作进程看到相同的限制。"""

import hashlib
from math import ceil

from sqlalchemy import text

from database import Database

from .config import AuthSettings


class RateLimited(Exception):
    """请求过于频繁，参数为需要等待的秒数。"""


# 先锁定同一个键再递增；过期时原子开启新窗口，不延长未到期的窗口。
_COUNT = text("""
    INSERT INTO auth_rate_limits AS bucket (bucket_hash, attempts, expires_at)
    VALUES (:key, 1, now() + make_interval(secs => :seconds))
    ON CONFLICT (bucket_hash) DO UPDATE SET
        attempts = CASE WHEN bucket.expires_at <= now() THEN 1 ELSE bucket.attempts + 1 END,
        expires_at = CASE WHEN bucket.expires_at <= now() THEN excluded.expires_at ELSE bucket.expires_at END,
        updated_at = now()
    RETURNING attempts, extract(epoch FROM expires_at - now()) AS retry_after
""")

_CLEANUP = text("""
    DELETE FROM auth_rate_limits WHERE id IN (
        SELECT id FROM auth_rate_limits WHERE expires_at <= now()
        ORDER BY expires_at LIMIT 32 FOR UPDATE SKIP LOCKED
    )
""")


async def check_rate(db: Database, settings: AuthSettings, source: str, email: str | None = None) -> None:
    """注册按来源限制，登录同时限制来源和账号；数据库只保存带用途的摘要。"""
    if email is None:
        limits = [(f"register:{source}", settings.registration_limit)]
    else:
        limits = [(f"login:{source}", settings.ip_login_limit), (f"email:{email}", settings.login_limit)]
    retry_after = 0
    async with db.authentication() as conn:
        await conn.execute(_CLEANUP)
        for name, maximum in limits:
            result = await conn.execute(
                _COUNT,
                {"key": hashlib.sha256(name.encode()).hexdigest(), "seconds": settings.window_seconds},
            )
            row = result.one()
            if row.attempts > maximum:
                retry_after = max(1, ceil(row.retry_after))
                break
    # 先提交计数，再拒绝本次请求；密码校验失败也不能回滚限流窗口。
    if retry_after:
        raise RateLimited(retry_after)
