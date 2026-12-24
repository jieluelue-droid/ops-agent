"""在有并发上限的后台线程中处理 Argon2id，避免阻塞异步请求。"""

import secrets
from functools import cache

from anyio import CapacityLimiter, to_thread
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError
from pydantic import SecretStr

_HASHER = PasswordHasher(type=Type.ID)


@cache
def _dummy_hash() -> str:
    """准备独立随机值，让不存在的用户也经过一次相同成本的密码验证。"""
    return _HASHER.hash(secrets.token_bytes(32))


class Passwords:
    """单个应用的密码运算并发上限，用于约束 Argon2 的内存使用量。"""

    def __init__(self, concurrency: int):
        """为同一服务实例的注册与登录共享线程容量。"""
        self._limiter = CapacityLimiter(concurrency)

    async def hash(self, password: SecretStr) -> str:
        """使用 Argon2id 和独立随机盐生成可存储的密码哈希。"""
        return await to_thread.run_sync(_HASHER.hash, password.get_secret_value(), limiter=self._limiter)

    async def verify(self, password: SecretStr, stored: str | None) -> bool:
        """对缺少账号、无效哈希和错误密码统一返回失败。"""
        return await to_thread.run_sync(self._verify, password, stored, limiter=self._limiter)

    @staticmethod
    def _verify(password: SecretStr, stored: str | None) -> bool:
        """在工作线程中核对输入，不把密码或内部异常传给调用者。"""
        try:
            _HASHER.verify(stored or _dummy_hash(), password.get_secret_value())
        except (VerificationError, InvalidHashError):
            return False
        return bool(stored)

    @staticmethod
    def needs_rehash(stored: str) -> bool:
        """登录成功后检查是否需要把旧的哈希参数更新到当前标准。"""
        return _HASHER.check_needs_rehash(stored)
