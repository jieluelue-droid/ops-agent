"""全局用户选择空间、邀请加入企业、管理成员与审计。"""

import secrets
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import select, text

from auth import CurrentUser
from auth.routes import AuthRoute
from auth.service import token_digest
from database.models import AuditLog

from .access import Access, CurrentSpace, directory, lookup
from .schemas import (
    SPACE_RESPONSES,
    AuditEntry,
    ChangeRole,
    Confirmation,
    Invitation,
    Invite,
    Member,
    NewCompany,
    NewInvitation,
    Transfer,
    Workspace,
)

router = APIRouter(prefix="/tenants", tags=["空间与成员"], route_class=AuthRoute, responses=SPACE_RESPONSES)


@router.get("")
async def spaces(request: Request, user: CurrentUser) -> list[Workspace]:
    """按个人优先列出本人仍可使用的空间，每个标签页可独立选择。"""
    async with directory(request.state.database, user.id) as conn:
        rows = await conn.execute(text("SELECT * FROM agent.my_workspaces()"))
        return [Workspace.model_validate(row) for row in rows.mappings()]


@router.post("", status_code=201)
async def create_company(data: NewCompany, request: Request, user: CurrentUser) -> Workspace:
    """当前账号主动创建企业并成为该企业的所有者。"""
    async with directory(request.state.database, user.id) as conn:
        key = await conn.scalar(text("SELECT agent.create_enterprise(:title)"), {"title": data.name})
        return await lookup(conn, key)


@router.get("/{tenant_id}")
async def detail(access: CurrentSpace) -> Workspace:
    """返回当前空间和本人的成员身份。"""
    return access.space


@router.get("/{tenant_id}/members")
async def members(access: CurrentSpace) -> list[Member]:
    """企业所有者和管理员查看在职与临时停用成员。"""
    async with access.transaction() as session:
        rows = await session.execute(
            text("SELECT * FROM agent.workspace_members(:space)"), {"space": access.space.id}
        )
        return [Member.model_validate(row) for row in rows.mappings()]


@router.get("/{tenant_id}/invitations")
async def invitations(access: CurrentSpace) -> list[Invitation]:
    """列出企业内有效的待接受邀请，不可重新查看明文邀请码。"""
    async with access.transaction() as session:
        rows = await session.execute(
            text("SELECT * FROM agent.workspace_invitations(:space)"), {"space": access.space.id}
        )
        return [Invitation.model_validate(row) for row in rows.mappings()]


@router.post("/{tenant_id}/invitations", status_code=201)
async def invite(data: Invite, access: CurrentSpace) -> NewInvitation:
    """创建七天有效的一次性邀请。请通过可信渠道将空间编号和邀请码交给本人。"""
    token = secrets.token_urlsafe(32)
    async with access.transaction() as session:
        rows = await session.execute(
            text("SELECT * FROM agent.invite_member(:space,:email,:role,:digest)"),
            {
                "space": access.space.id,
                "email": data.email,
                "role": data.role,
                "digest": token_digest(token),
            },
        )
        return NewInvitation(**rows.mappings().one(), token=token)


@router.post("/{tenant_id}/invitations/accept")
async def accept(tenant_id: UUID, data: Confirmation, request: Request, user: CurrentUser) -> Workspace:
    """校验当前账号、目标企业、邀请码和邀请人权限后生成新成员身份。"""
    digest = token_digest(data.token.get_secret_value())
    if digest is None:
        raise HTTPException(404, "邀请不存在或已失效")
    async with directory(request.state.database, user.id) as conn:
        await conn.execute(
            text("SELECT agent.accept_invitation(:space,:digest)"), {"space": tenant_id, "digest": digest}
        )
        return await lookup(conn, tenant_id)


@router.delete("/{tenant_id}/invitations/{invitation_id}", status_code=204)
async def revoke_invite(invitation_id: UUID, access: CurrentSpace):
    """撤销未使用的邀请，之后需要重新发放。"""
    async with access.transaction() as session:
        await session.execute(
            text("SELECT agent.cancel_invitation(:space,:invite)"),
            {"space": access.space.id, "invite": invitation_id},
        )


async def _change(access: Access, operation: str, target: UUID | None = None, role: str | None = None):
    """固定操作名，数据库在锁定企业后再次检查操作者、目标和状态并写审计。"""
    async with access.transaction() as session:
        await session.execute(
            text("SELECT agent.change_membership(:space,:operation,:target,:role)"),
            {"space": access.space.id, "operation": operation, "target": target, "role": role},
        )


@router.patch("/{tenant_id}/members/{member_id}", status_code=204)
async def change_role(member_id: UUID, data: ChangeRole, access: CurrentSpace):
    """所有者授予或收回管理员权限。"""
    await _change(access, "member.role", member_id, data.role)


@router.post("/{tenant_id}/members/{member_id}/suspend", status_code=204)
async def suspend(member_id: UUID, access: CurrentSpace):
    """临时停用指定成员，保留成员身份和原有私聊归属。"""
    await _change(access, "member.suspend", member_id)


@router.post("/{tenant_id}/members/{member_id}/restore", status_code=204)
async def restore(member_id: UUID, access: CurrentSpace):
    """只允许恢复临时停用的身份。"""
    await _change(access, "member.restore", member_id)


@router.delete("/{tenant_id}/members/{member_id}", status_code=204)
async def remove(member_id: UUID, access: CurrentSpace):
    """永久移除该成员身份，重新加入需由管理员再次邀请。"""
    await _change(access, "member.remove", member_id)


@router.post("/{tenant_id}/leave", status_code=204)
async def leave(access: CurrentSpace):
    """主动退出当前企业，所有者须先转让。"""
    await _change(access, "member.leave")


@router.post("/{tenant_id}/transfer", status_code=204)
async def transfer(data: Transfer, access: CurrentSpace):
    """企业所有者转让给另一有效成员，原所有者成为管理员。"""
    await _change(access, "tenant.transfer", data.member_id)


@router.get("/{tenant_id}/audit-logs")
async def audit(
    access: CurrentSpace,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AuditEntry]:
    """按时间倒序查询管理操作摘要，RLS 另行核对当前角色。"""
    if access.space.role == "member":
        raise HTTPException(403, "没有审计权限")
    async with access.transaction() as session:
        rows = await session.scalars(
            select(AuditLog)
            .where(AuditLog.tenant_id == access.space.id)
            .order_by(AuditLog.created_at.desc(), AuditLog.id)
            .offset(offset)
            .limit(limit)
        )
        return [AuditEntry.model_validate(row, from_attributes=True) for row in rows]
