"""空间管理的请求和公开响应。身份、令牌摘要及内部配置不接受外部赋值。"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
)

from auth.schemas import AuthError, Login
from database import TenantContext

Role = Literal["owner", "admin", "member"]
AssignableRole = Literal["admin", "member"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]

SPACE_RESPONSES = {
    401: {"model": AuthError, "description": "未登录或登录已失效"},
    403: {"model": AuthError, "description": "请求来源或当前授权不允许此操作"},
    404: {"model": AuthError, "description": "目标不存在或当前成员不可见"},
    409: {"model": AuthError, "description": "请求与已有记录或当前状态冲突"},
    422: {"model": AuthError, "description": "请求字段或格式不正确"},
    503: {"model": AuthError, "description": "服务或所需配置暂不可用"},
}


class Input(BaseModel):
    """拒绝未声明的字段，防止客户端覆盖宿主身份。"""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class NewCompany(Input):
    """企业名称，所有者由后端取当前用户。"""

    name: Name

    @field_validator("name")
    @classmethod
    def printable(cls, value: str) -> str:
        """排除换行等控制字符。"""
        if not value.isprintable():
            raise ValueError("企业名称不能包含控制字符")
        return value


class Workspace(BaseModel):
    """只返回本人在当前空间中的成员编号与当前角色。"""

    model_config = ConfigDict(frozen=True)
    id: UUID
    name: str
    tenant_type: Literal["enterprise", "personal"]
    role: Role
    member_id: UUID
    is_default: bool

    def identity(self, user_id: UUID) -> TenantContext:
        """将本人查询结果和已验证的用户组成不可变的业务身份。"""
        return TenantContext(tenant_id=self.id, user_id=user_id, member_id=self.member_id)


class Member(BaseModel):
    """企业管理员可见的成员信息。"""

    member_id: UUID
    display_name: str
    email: str
    role: Role
    status: Literal["active", "suspended"]
    joined_at: datetime


class Invite(Input):
    """仅邀请目标邮箱，所有权只能单独转移。"""

    email: str = Field(min_length=3, max_length=320)
    role: AssignableRole = "member"

    @field_validator("email")
    @classmethod
    def normalize(cls, value: str) -> str:
        """与注册使用同一种邮箱规范化规则。"""
        return Login.normalize_email(value)


class Invitation(BaseModel):
    """邀请列表不返回令牌和摘要。"""

    id: UUID
    email: str
    role: AssignableRole
    expires_at: datetime


class NewInvitation(Invitation):
    """仅创建成功时返回一次邀请码，不能通过列表重新取得。"""

    token: str = Field(repr=False)


class Confirmation(Input):
    """接收一次性邀请码。"""

    token: SecretStr = Field(min_length=43, max_length=43, repr=False)


class ChangeRole(Input):
    """普通成员和管理员之间的角色调整。"""

    role: AssignableRole


class Transfer(Input):
    """企业内即将接任所有者的成员。"""

    member_id: UUID


class AuditEntry(BaseModel):
    """仅展示管理审计摘要，隐藏口令、对话和内部配置信息。"""

    id: UUID
    actor_member_id: UUID | None
    action: str
    target_id: UUID | None
    target_type: str
    created_at: datetime
    outcome: str
    changes: dict
