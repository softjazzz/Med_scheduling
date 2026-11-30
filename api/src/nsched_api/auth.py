"""Authentication and multi-level org authorization (S03 AC-04..07; S27 AC-03..05, AC-09).

Identity comes only from the bearer token (or DSH session lookup via ``load_principal``):
tenant, user, role, linked staff_id, and accessible org scopes are resolved server side
through ``resolve_user_org_scopes``. Request bodies never carry identity.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, Path, Request

from nsched_api.admin import hash_token
from nsched_api.db import Conn, Database
from nsched_api.errors import ApiError

ALL_ROLES = frozenset(
    {"nursing_dept", "dept_head_nurse", "head_nurse", "scheduler_specialist", "nurse"}
)
MANAGER_ROLES = frozenset({"nursing_dept", "dept_head_nurse", "head_nurse"})
APPROVAL_SUBMIT_ROLES = frozenset(
    {"head_nurse", "scheduler_specialist", "dept_head_nurse", "nursing_dept"}
)
APPROVAL_DECIDE_ROLES = frozenset({"dept_head_nurse", "nursing_dept"})
JOINT_SOLVE_ROLES = frozenset({"dept_head_nurse", "nursing_dept"})
PUBLISH_ROLES = frozenset({"head_nurse", "dept_head_nurse", "nursing_dept"})
NON_PC_CHANNELS = frozenset({"mobile", "miniprogram", "h5", "wechat_miniprogram"})


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: str
    display_name: str
    staff_id: uuid.UUID | None = None
    read_ward_ids: frozenset[uuid.UUID] = frozenset()
    write_ward_ids: frozenset[uuid.UUID] = frozenset()
    read_department_ids: frozenset[uuid.UUID] = frozenset()
    write_department_ids: frozenset[uuid.UUID] = frozenset()
    read_campus_ids: frozenset[uuid.UUID] = frozenset()
    write_campus_ids: frozenset[uuid.UUID] = frozenset()
    cross_ward_copy_ward_ids: frozenset[uuid.UUID] = frozenset()
    pregnancy_read_ward_ids: frozenset[uuid.UUID] = frozenset()
    pregnancy_write_ward_ids: frozenset[uuid.UUID] = frozenset()
    has_tenant_read_scope: bool = False
    has_tenant_write_scope: bool = False
    campus_data_read_ids: frozenset[uuid.UUID] = frozenset()
    campus_data_write_ids: frozenset[uuid.UUID] = frozenset()
    department_data_read_ids: frozenset[uuid.UUID] = frozenset()
    department_data_write_ids: frozenset[uuid.UUID] = frozenset()

    @property
    def ward_ids(self) -> frozenset[uuid.UUID]:
        return self.read_ward_ids

    @property
    def is_nurse(self) -> bool:
        return self.role == "nurse"

    @property
    def is_manager(self) -> bool:
        return self.role in MANAGER_ROLES

    @property
    def can_manage_specialists(self) -> bool:
        return self.role == "nursing_dept"

    @property
    def can_write(self) -> bool:
        """Transitional compatibility: true when principal holds any ward write grant."""
        return bool(self.write_ward_ids)

    def can_write_ward(self, ward_id: uuid.UUID) -> bool:
        return ward_id in self.write_ward_ids

    def can_submit_approval(self, ward_id: uuid.UUID) -> bool:
        return self.role in APPROVAL_SUBMIT_ROLES and ward_id in self.write_ward_ids

    def can_decide_approval(self, ward_id: uuid.UUID) -> bool:
        return self.role in APPROVAL_DECIDE_ROLES and ward_id in self.write_ward_ids

    def can_joint_solve_department(self, department_id: uuid.UUID) -> bool:
        return self.role in JOINT_SOLVE_ROLES and department_id in self.write_department_ids

    def can_publish_ward(self, ward_id: uuid.UUID) -> bool:
        return self.role in PUBLISH_ROLES and ward_id in self.write_ward_ids

    def can_view_private_rules(self, ward_id: uuid.UUID) -> bool:
        return self.role in MANAGER_ROLES and ward_id in self.read_ward_ids

    def can_view_pregnancy(self, ward_id: uuid.UUID, target_staff_id: uuid.UUID) -> bool:
        if self.staff_id is not None and self.staff_id == target_staff_id:
            return True
        return self.role in MANAGER_ROLES and ward_id in self.pregnancy_read_ward_ids

    def can_manage_pregnancy(self, ward_id: uuid.UUID) -> bool:
        return self.role == "head_nurse" and ward_id in self.pregnancy_write_ward_ids

    def can_use_service_scope(
        self,
        ward_id: uuid.UUID,
        level: str,
        scope_id: uuid.UUID,
        *,
        ward_department_id: uuid.UUID | None,
        ward_campus_ids: Collection[uuid.UUID],
        scope_ward_department_id: uuid.UUID | None = None,
    ) -> bool:
        if level == "ward":
            if scope_id not in self.write_ward_ids:
                return False
            if scope_id == ward_id:
                return True
            return (
                ward_department_id is not None
                and scope_ward_department_id is not None
                and scope_ward_department_id == ward_department_id
            )
        if level == "department":
            return (
                ward_department_id is not None
                and scope_id == ward_department_id
                and scope_id in self.write_department_ids
            )
        if level == "campus":
            return scope_id in ward_campus_ids and scope_id in self.write_campus_ids
        return False

    def can_read_oncall_scope(self, scope_level: str, scope_id: uuid.UUID) -> bool:
        if scope_level == "ward":
            return scope_id in self.read_ward_ids
        if scope_level == "department":
            return (
                self.role in ("dept_head_nurse", "nursing_dept")
                and scope_id in self.read_department_ids
            )
        if scope_level == "campus":
            return self.role == "nursing_dept" and scope_id in self.read_campus_ids
        return False

    def can_manage_oncall_scope(self, scope_level: str, scope_id: uuid.UUID) -> bool:
        if scope_level == "ward":
            return (
                self.role
                in ("head_nurse", "scheduler_specialist", "dept_head_nurse", "nursing_dept")
                and scope_id in self.write_ward_ids
            )
        if scope_level == "department":
            return (
                self.role in ("dept_head_nurse", "nursing_dept")
                and scope_id in self.write_department_ids
            )
        if scope_level == "campus":
            return self.role == "nursing_dept" and scope_id in self.write_campus_ids
        return False


@dataclass(frozen=True)
class WardScope:
    """A ward the principal may access; carries the tenant for the transaction."""

    principal: Principal
    ward_id: uuid.UUID

    @property
    def tenant_id(self) -> uuid.UUID:
        return self.principal.tenant_id


@dataclass(frozen=True)
class TenantScope:
    """Tenant-level scope for org tree, self-restrictions, and specialist administration."""

    principal: Principal

    @property
    def tenant_id(self) -> uuid.UUID:
        return self.principal.tenant_id

    @property
    def ward_id(self) -> uuid.UUID | None:
        return None


@dataclass(frozen=True)
class DepartmentScope:
    """Department-level scope for joint solving and cross-ward support authorization."""

    principal: Principal
    department_id: uuid.UUID

    @property
    def tenant_id(self) -> uuid.UUID:
        return self.principal.tenant_id

    @property
    def ward_id(self) -> uuid.UUID | None:
        return None


def database(request: Request) -> Database:
    return request.app.state.db


_UNAUTHENTICATED = ApiError(401, "UNAUTHENTICATED", "请先登录", "登录信息缺失、无效或已过期")


def load_principal(conn: Conn, user_id: uuid.UUID) -> Principal | None:
    """Single source of truth for resolving an active user and all multi-level org scopes."""
    row = conn.execute(
        "SELECT id, tenant_id, role, display_name, staff_id FROM app_user WHERE id = %s AND active",
        (user_id,),
    ).fetchone()
    if row is None:
        return None
    scopes = conn.execute(
        "SELECT read_ward_ids, write_ward_ids, read_department_ids, write_department_ids, "
        "read_campus_ids, write_campus_ids, cross_ward_copy_ward_ids, "
        "pregnancy_read_ward_ids, pregnancy_write_ward_ids, "
        "has_tenant_read_scope, has_tenant_write_scope, "
        "campus_data_read_ids, campus_data_write_ids, "
        "department_data_read_ids, department_data_write_ids "
        "FROM resolve_user_org_scopes(%s)",
        (user_id,),
    ).fetchone()
    if scopes is None:
        return None
    return Principal(
        user_id=row["id"],
        tenant_id=row["tenant_id"],
        role=row["role"],
        display_name=row["display_name"],
        staff_id=row["staff_id"],
        read_ward_ids=frozenset(scopes["read_ward_ids"] or ()),
        write_ward_ids=frozenset(scopes["write_ward_ids"] or ()),
        read_department_ids=frozenset(scopes["read_department_ids"] or ()),
        write_department_ids=frozenset(scopes["write_department_ids"] or ()),
        read_campus_ids=frozenset(scopes["read_campus_ids"] or ()),
        write_campus_ids=frozenset(scopes["write_campus_ids"] or ()),
        cross_ward_copy_ward_ids=frozenset(scopes["cross_ward_copy_ward_ids"] or ()),
        pregnancy_read_ward_ids=frozenset(scopes["pregnancy_read_ward_ids"] or ()),
        pregnancy_write_ward_ids=frozenset(scopes["pregnancy_write_ward_ids"] or ()),
        has_tenant_read_scope=bool(scopes["has_tenant_read_scope"]),
        has_tenant_write_scope=bool(scopes["has_tenant_write_scope"]),
        campus_data_read_ids=frozenset(scopes["campus_data_read_ids"] or ()),
        campus_data_write_ids=frozenset(scopes["campus_data_write_ids"] or ()),
        department_data_read_ids=frozenset(scopes["department_data_read_ids"] or ()),
        department_data_write_ids=frozenset(scopes["department_data_write_ids"] or ()),
    )


def authenticate(
    db: Annotated[Database, Depends(database)],
    authorization: Annotated[str | None, Header()] = None,
) -> Principal:
    if not authorization or not authorization.startswith("Bearer "):
        raise _UNAUTHENTICATED
    token = authorization.removeprefix("Bearer ").strip()
    with db.tx() as conn:
        row = conn.execute(
            """
            SELECT t.user_id
            FROM api_token t
            WHERE t.token_hash = %s AND t.revoked_at IS NULL
              AND (t.expires_at IS NULL OR t.expires_at > now())
            """,
            (hash_token(token),),
        ).fetchone()
        if row is None:
            raise _UNAUTHENTICATED
        principal = load_principal(conn, row["user_id"])
    if principal is None:
        raise _UNAUTHENTICATED
    return principal


CurrentPrincipal = Annotated[Principal, Depends(authenticate)]


def ward_reader(principal: CurrentPrincipal, ward_id: Annotated[uuid.UUID, Path()]) -> WardScope:
    if ward_id not in principal.read_ward_ids:
        raise ApiError(403, "WARD_FORBIDDEN", "没有这个科室的访问权限")
    return WardScope(principal, ward_id)


def ward_writer(scope: Annotated[WardScope, Depends(ward_reader)]) -> WardScope:
    if not scope.principal.can_write_ward(scope.ward_id):
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色只能查看，不能修改")
    return scope


def manager_reader(scope: Annotated[WardScope, Depends(ward_reader)]) -> WardScope:
    if scope.principal.is_nurse:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色没有管理视图访问权限")
    return scope


def tenant_scope(principal: CurrentPrincipal) -> TenantScope:
    return TenantScope(principal)


def nursing_dept_principal(principal: CurrentPrincipal) -> Principal:
    if not principal.can_manage_specialists:
        raise ApiError(403, "ROLE_FORBIDDEN", "仅护理部可执行该操作")
    return principal


def nursing_dept_scope(
    principal: Annotated[Principal, Depends(nursing_dept_principal)],
) -> TenantScope:
    return TenantScope(principal)


def department_joint_reader(
    principal: CurrentPrincipal, department_id: Annotated[uuid.UUID, Path()]
) -> DepartmentScope:
    if principal.role not in JOINT_SOLVE_ROLES:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色没有大科联合排班权限")
    if department_id not in principal.read_department_ids:
        raise ApiError(403, "WARD_FORBIDDEN", "没有这个大科的访问权限")
    return DepartmentScope(principal, department_id)


def department_joint_writer(
    scope: Annotated[DepartmentScope, Depends(department_joint_reader)],
) -> DepartmentScope:
    if not scope.principal.can_joint_solve_department(scope.department_id):
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色仅可查看该大科，不能发起联合排班或修改配置")
    return scope


def require_pc_channel(request: Request) -> None:
    channel = (request.headers.get("X-Client-Channel") or "").strip().lower()
    if channel in NON_PC_CHANNELS:
        raise ApiError(403, "PUBLISH_PC_ONLY", "排班发布仅支持 PC 端操作")


ReadScope = Annotated[WardScope, Depends(ward_reader)]
WriteScope = Annotated[WardScope, Depends(ward_writer)]
ManagerReadScope = Annotated[WardScope, Depends(manager_reader)]
CurrentTenantScope = Annotated[TenantScope, Depends(tenant_scope)]
NursingDeptPrincipal = Annotated[Principal, Depends(nursing_dept_principal)]
NursingDeptScope = Annotated[TenantScope, Depends(nursing_dept_scope)]
DepartmentJointReadScope = Annotated[DepartmentScope, Depends(department_joint_reader)]
DepartmentJointWriteScope = Annotated[DepartmentScope, Depends(department_joint_writer)]
