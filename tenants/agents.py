"""助手发布与资源管理。需要管理员身份，发布者不能指定模型凭据或插件路径。"""

import asyncio
import json
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool, field_validator
from sqlalchemy import select, text

from auth.routes import AuthRoute
from database.models import TenantResource

from .access import Access, CurrentSpace
from .models import Code
from .profiles import PROFILE_PATTERN
from .schemas import SPACE_RESPONSES, Input, Name, Role

router = APIRouter(
    prefix="/tenants/{tenant_id}", tags=["助手与资源"], route_class=AuthRoute, responses=SPACE_RESPONSES
)


class AgentRoles(Input):
    """保留所有者权限，其他角色由所有者授权。"""

    allowed_roles: list[Role] = Field(min_length=1, max_length=3)

    @field_validator("allowed_roles")
    @classmethod
    def valid_roles(cls, value):
        """避免重复授权和把所有者锁在外面。"""
        if "owner" not in value or len(value) != len(set(value)):
            raise ValueError("请保留所有者并移除重复角色")
        return value


class Publish(AgentRoles):
    """指定宿主已登记的配置名，省略时使用纯平台模型。"""

    name: Name
    profile: str = Field(default="default", pattern=PROFILE_PATTERN)
    instructions: str = Field(default="", max_length=8000)
    allowed_roles: list[Role] = Field(
        default_factory=lambda: ["owner", "admin", "member"],
        min_length=1,
        max_length=3,
        description="省略时保留已有角色。首次发布默认对本空间全部角色开放。",
    )


class ResourceState(Input):
    """启用或禁用空间内的一个资源修订。"""

    enabled: StrictBool


class ResourceInfo(BaseModel):
    """管理员可见资源编号与开关，不返回路径、凭据或插件参数。"""

    id: UUID
    kind: str
    code: str
    revision: int
    status: str


def require_admin(access: Access, *, owner=False):
    """成员无权管理，发布和修改助手授权仅由空间所有者负责。"""
    if access.space.role == "member" or (owner and access.space.role != "owner"):
        raise HTTPException(403, "没有管理权限")


@router.get("/profiles")
async def profiles(access: CurrentSpace, request: Request) -> list[str]:
    """查看平台已为当前空间提供的扩展清单。"""
    require_admin(access)
    return await asyncio.to_thread(request.app.state.profiles.names, access.space.id)


@router.post("/agents/{agent_code}/versions", status_code=201)
async def publish(agent_code: Code, data: Publish, access: CurrentSpace, request: Request):
    """创建助手或发布其下一版本。运行中的任务保留原版本。"""
    require_admin(access, owner=True)
    catalog = request.app.state.profiles
    bundle = await asyncio.to_thread(catalog.read, access.space.id, data.profile)
    await asyncio.to_thread(
        catalog.assemble, access.space.id, bundle, request.app.state.model_menu.items["default"].client
    )
    spec = data.model_dump() | bundle.settings()
    if "allowed_roles" not in data.model_fields_set:
        # 由数据库在锁定空间后读取当前授权，避免覆盖并发的角色调整。
        spec.pop("allowed_roles")
    async with access.transaction() as session:
        number = await session.scalar(
            text("SELECT agent.publish_assistant(:space,:code,CAST(:spec AS jsonb))"),
            {"space": access.space.id, "code": agent_code, "spec": json.dumps(spec, ensure_ascii=False)},
        )
    return {"code": agent_code, "version_no": number}


@router.patch("/agents/{agent_code}", status_code=204)
async def set_roles(agent_code: Code, data: AgentRoles, access: CurrentSpace):
    """调整助手可用角色，已发布任务也会核对最新权限。"""
    require_admin(access, owner=True)
    async with access.transaction() as session:
        await session.execute(
            text("SELECT agent.set_assistant_roles(:space,:code,:roles)"),
            {"space": access.space.id, "code": agent_code, "roles": data.allowed_roles},
        )


@router.get("/resources")
async def resources(access: CurrentSpace) -> list[ResourceInfo]:
    """列出本空间的资源修订及当前状态。"""
    require_admin(access)
    async with access.transaction() as session:
        rows = await session.scalars(
            select(TenantResource)
            .where(TenantResource.tenant_id == access.space.id)
            .order_by(TenantResource.kind, TenantResource.code, TenantResource.revision)
        )
        return [ResourceInfo.model_validate(item, from_attributes=True) for item in rows]


@router.patch("/resources/{resource_id}", status_code=204)
async def update_resource(resource_id: UUID, data: ResourceState, access: CurrentSpace):
    """调整当前空间内的资源开关，影响引用它的所有助手版本。"""
    require_admin(access)
    async with access.transaction() as session:
        await session.execute(
            text("SELECT agent.set_resource_status(:space,:resource,:enabled)"),
            {"space": access.space.id, "resource": resource_id, "enabled": data.enabled},
        )
