"""Authentication and ward authorization (S03 AC-04 .. AC-07).

Identity comes only from the bearer token: tenant, user, role and accessible
wards are looked up server side. Request bodies never carry identity.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, Path, Request

from nsched_api.admin import hash_token
from nsched_api.db import Database
from nsched_api.errors import ApiError


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: str
    display_name: str
    ward_ids: frozenset[uuid.UUID]

    @property
    def can_write(self) -> bool:
        return self.role == "head_nurse"


@dataclass(frozen=True)
class WardScope:
    """A ward the principal may access; carries the tenant for the transaction."""

    principal: Principal
    ward_id: uuid.UUID

    @property
    def tenant_id(self) -> uuid.UUID:
        return self.principal.tenant_id


def database(request: Request) -> Database:
    return request.app.state.db


_UNAUTHENTICATED = ApiError(401, "UNAUTHENTICATED", "请先登录", "登录信息缺失、无效或已过期")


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
            SELECT u.id, u.tenant_id, u.role, u.display_name
            FROM api_token t JOIN app_user u ON u.id = t.user_id
            WHERE t.token_hash = %s AND t.revoked_at IS NULL
              AND (t.expires_at IS NULL OR t.expires_at > now()) AND u.active
            """,
            (hash_token(token),),
        ).fetchone()
        if row is None:
            raise _UNAUTHENTICATED
        wards = conn.execute(
            "SELECT ward_id FROM user_ward WHERE user_id = %s", (row["id"],)
        ).fetchall()
    return Principal(
        user_id=row["id"],
        tenant_id=row["tenant_id"],
        role=row["role"],
        display_name=row["display_name"],
        ward_ids=frozenset(w["ward_id"] for w in wards),
    )


CurrentPrincipal = Annotated[Principal, Depends(authenticate)]


def ward_reader(principal: CurrentPrincipal, ward_id: Annotated[uuid.UUID, Path()]) -> WardScope:
    if ward_id not in principal.ward_ids:
        raise ApiError(403, "WARD_FORBIDDEN", "没有这个科室的访问权限")
    return WardScope(principal, ward_id)


def ward_writer(scope: Annotated[WardScope, Depends(ward_reader)]) -> WardScope:
    if not scope.principal.can_write:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色只能查看，不能修改")
    return scope


ReadScope = Annotated[WardScope, Depends(ward_reader)]
WriteScope = Annotated[WardScope, Depends(ward_writer)]
