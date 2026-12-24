"""FastAPI 与 Alembic 共用数据库地址，分别解析自己的登录凭据。"""

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict, TomlConfigSettingsSource
from sqlalchemy import URL

ROOT = Path(__file__).resolve().parents[1]


class _ConnectionSettings(BaseSettings):
    """读取非敏感的连接配置，允许部署环境按字段覆盖。"""

    model_config = SettingsConfigDict(
        env_prefix="AGENT_DB_",
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        toml_file=ROOT / "config" / "database.toml",
        extra="ignore",
        allow_inf_nan=False,
        hide_input_in_errors=True,
        frozen=True,
    )

    host: str = Field(min_length=1)
    port: int = Field(ge=1, le=65535)
    name: str = Field(min_length=1)
    user: str = Field(min_length=1)
    auth_user: str = Field(min_length=1)
    migration_user: str = Field(min_length=1)
    ssl: Literal["disable", "prefer", "require", "verify-ca", "verify-full"]
    connect_timeout: float = Field(gt=0)

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ):
        """显式参数优先于环境变量和本地 .env，项目 TOML 提供默认值。"""
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            file_secret_settings,
            TomlConfigSettingsSource(settings_cls),
        )

    @model_validator(mode="after")
    def separate_logins(self):
        """阻止误用管理员，保证认证、业务和迁移账号分离。"""
        logins = {self.user, self.auth_user, self.migration_user}
        if len(logins) != 3 or "postgres" in logins:
            raise ValueError("应用、认证和迁移应使用不同的专用账号")
        return self

    def _url(self, login: str, password: SecretStr | None) -> URL:
        """分字段构造连接地址，让密码中的特殊字符保持原义。"""
        return URL.create(
            "postgresql+asyncpg",
            username=login,
            password=password.get_secret_value() if password else None,
            host=self.host,
            port=self.port,
            database=self.name,
        )


class DatabaseSettings(_ConnectionSettings):
    """业务连接池配置，不加载迁移密码。"""

    password: SecretStr | None = Field(default=None, repr=False)
    auth_password: SecretStr | None = Field(default=None, repr=False)
    auth_pool_size: int = Field(gt=0)
    pool_size: int = Field(gt=0)
    max_overflow: int = Field(ge=0)
    pool_timeout: float = Field(gt=0)
    pool_recycle: int = Field(gt=0)
    command_timeout: float = Field(gt=0)

    def url(self) -> URL:
        """返回应用账号的连接地址。"""
        return self._url(self.user, self.password)

    def auth_url(self) -> URL:
        """认证连接单独解析自身凭据，不能回退到业务或管理员密码。"""
        return self._url(self.auth_user, self.auth_password)


class MigrationSettings(_ConnectionSettings):
    """只有运行 Alembic 时才需要的迁移凭据。"""

    migration_password: SecretStr | None = Field(default=None, repr=False)

    def url(self) -> URL:
        """返回迁移账号的连接地址。"""
        return self._url(self.migration_user, self.migration_password)
