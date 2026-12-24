"""服务端已确认的租户身份，与模型可修改的任务范围独立。"""

from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class TenantContext(BaseModel):
    """身份来自认证服务。每次切换租户都要重新取得对应的成员身份。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: UUID
    member_id: UUID
    user_id: UUID


class TenantAccessDenied(PermissionError):
    """账号、租户和成员身份不匹配，或其中一项已停用。"""


async def bind_tenant(session: AsyncSession, identity: TenantContext) -> None:
    """只对当前事务设置身份，再借助行级安全核实账号和成员仍然有效。"""
    if not isinstance(identity, TenantContext):
        raise TenantAccessDenied("缺少已认证的租户身份")
    values = identity.model_dump(mode="json")
    await session.execute(
        text("""
        SELECT set_config('app.tenant_id', :tenant_id, true),
               set_config('app.member_id', :member_id, true),
               set_config('app.user_id', :user_id, true)
    """),
        values,
    )
    member = await session.scalar(
        text("""
        SELECT m.id FROM tenant_members AS m JOIN tenants AS t ON t.id = m.tenant_id
        WHERE m.tenant_id = CAST(:tenant_id AS uuid) AND m.id = CAST(:member_id AS uuid)
          AND m.user_id = CAST(:user_id AS uuid) AND m.status = 'active' AND t.status = 'active'
    """),
        values,
    )
    if member != identity.member_id:
        raise TenantAccessDenied("租户身份无效或已停用")
