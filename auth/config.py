"""本机与生产环境的登录策略。"""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AuthSettings(BaseSettings):
    """每个应用启动时加载一次，可通过 AGENT_AUTH_ 开头的环境变量覆盖。"""

    model_config = SettingsConfigDict(
        env_prefix="AGENT_AUTH_",
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    allow_registration: bool = True
    cookie_secure: bool = False
    session_ttl_seconds: int = Field(default=30 * 24 * 3600, ge=1, le=365 * 24 * 3600)
    hash_concurrency: int = Field(default=2, ge=1, le=16)
    window_seconds: int = Field(default=60, ge=1, le=3600)
    login_limit: int = Field(default=10, ge=1, le=10000)
    registration_limit: int = Field(default=10, ge=1, le=10000)
    ip_login_limit: int = Field(default=60, ge=1, le=10000)
