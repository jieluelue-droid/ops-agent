"""认证请求和可公开的用户资料。"""

from typing import Annotated
from uuid import UUID

from email_validator import validate_email
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
)


class AuthError(BaseModel):
    """对外只返回一条文本说明，隐藏认证请求原文。"""

    detail: str


class Login(BaseModel):
    """邮箱按大小写不敏感处理。密码保留用户输入的空格和原始大小写。"""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    email: str = Field(min_length=3, max_length=320, json_schema_extra={"format": "email"})
    password: SecretStr = Field(min_length=1, max_length=128, repr=False)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        """只校验邮箱格式，不在登录请求中发起 DNS 或邮件查询。"""
        address = validate_email(value.strip(), check_deliverability=False)
        return address.normalized.casefold()


class Registration(Login):
    """新账号只接受邮箱、密码和可选的显示名称。"""

    password: SecretStr = Field(min_length=12, max_length=128, repr=False)
    display_name: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] | None
    ) = None

    @field_validator("password")
    @classmethod
    def reject_blank_password(cls, value: SecretStr) -> SecretStr:
        """拒绝只包含空白字符的密码。"""
        if not value.get_secret_value().strip():
            raise ValueError("密码不能只包含空白字符")
        return value

    @field_validator("display_name")
    @classmethod
    def check_display_name(cls, value: str | None) -> str | None:
        """显示名称只能包含可打印的文字。"""
        if value is not None and not value.isprintable():
            raise ValueError("名称中包含控制字符")
        return value


class UserProfile(BaseModel):
    """仅向当前用户返回这些字段，不暴露密码、令牌和内部权限。"""

    model_config = ConfigDict(frozen=True)

    id: UUID
    email: str
    display_name: str
