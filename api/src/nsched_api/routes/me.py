"""Current user."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.admin import hash_token
from nsched_api.auth import CurrentPrincipal, WardScope, database
from nsched_api.db import Database
from nsched_api.domain.pregnancy import load_self_restrictions
from nsched_api.domain.wards import ward_summaries
from nsched_api.errors import ApiError

router = APIRouter(tags=["me"])


class BindStaffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ward_id: uuid.UUID
    employee_no: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=64)
    binding_code: str | None = Field(default=None, min_length=4, max_length=128)


@router.get("/me")
def me(principal: CurrentPrincipal, db: Annotated[Database, Depends(database)]) -> dict[str, Any]:
    with db.tx_for_principal(principal) as conn:
        wards = ward_summaries(conn, sorted(principal.read_ward_ids))
        u_row = conn.execute(
            "SELECT username FROM app_user WHERE id = %s AND tenant_id = %s",
            (principal.user_id, principal.tenant_id),
        ).fetchone()
    username = u_row["username"] if u_row is not None else None
    return {
        "user": {
            "id": str(principal.user_id),
            "display_name": principal.display_name,
            "username": username,
        },
        "role": principal.role,
        "staff_id": str(principal.staff_id) if principal.staff_id else None,
        "wards": wards,
        "scopes": {
            "read_ward_ids": sorted(str(x) for x in principal.read_ward_ids),
            "write_ward_ids": sorted(str(x) for x in principal.write_ward_ids),
            "read_department_ids": sorted(str(x) for x in principal.read_department_ids),
            "write_department_ids": sorted(str(x) for x in principal.write_department_ids),
            "read_campus_ids": sorted(str(x) for x in principal.read_campus_ids),
            "write_campus_ids": sorted(str(x) for x in principal.write_campus_ids),
            "cross_ward_copy_ward_ids": sorted(str(x) for x in principal.cross_ward_copy_ward_ids),
        },
    }


@router.get("/me/restrictions")
def my_restrictions(
    principal: CurrentPrincipal, db: Annotated[Database, Depends(database)]
) -> dict[str, Any]:
    """Self-service pregnancy/lactation restrictions bound to principal.staff_id (S27 AC-08)."""
    if principal.staff_id is None:
        return {"bound": False, "pregnancy_lactation": []}
    with db.tx_for_principal(principal) as conn:
        items = load_self_restrictions(conn, principal.staff_id)
    return {
        "bound": True,
        "staff_id": str(principal.staff_id),
        "pregnancy_lactation": items,
    }


@router.post("/me/bind-staff")
def bind_staff(
    request: Request,
    principal: CurrentPrincipal,
    db: Annotated[Database, Depends(database)],
    body: BindStaffRequest,
) -> dict[str, Any]:
    """Self-service nurse real-name staff binding (S35 AC-01)."""
    if body.ward_id not in principal.read_ward_ids:
        raise ApiError(403, "WARD_FORBIDDEN", "没有这个科室的访问权限")
    if not principal.is_nurse or principal.staff_id is not None:
        raise ApiError(409, "STAFF_ALREADY_BOUND", "当前账号已绑定人员或不支持自助绑定")
    code_hash = hash_token(body.binding_code.strip()) if body.binding_code else None
    with db.tx_for_principal(principal) as conn:
        try:
            row = conn.execute(
                "SELECT bind_self_staff(%s, %s, %s, %s) AS staff_id",
                (body.ward_id, body.employee_no.strip(), body.name.strip(), code_hash),
            ).fetchone()
        except psycopg.Error as exc:
            if exc.sqlstate == "P0002":
                raise ApiError(409, "STAFF_ALREADY_BOUND", "该账号或该工号已绑定人员") from exc
            if exc.sqlstate == "P0003":
                raise ApiError(
                    422,
                    "STAFF_IDENTITY_MISMATCH",
                    "工号与姓名未匹配到本科室在册人员",
                    "请核对工号与姓名后重试",
                ) from exc
            if exc.sqlstate == "42501":
                if "STAFF_BINDING_UNVERIFIED" in str(exc):
                    raise ApiError(
                        403,
                        "STAFF_BINDING_UNVERIFIED",
                        "账号缺少院方预置工号或有效一次性绑定码，无法完成实名绑定",
                    ) from exc
                raise ApiError(403, "WARD_FORBIDDEN", "没有该科室的绑定权限") from exc
            raise
        assert row is not None and row["staff_id"] is not None
        staff_id = row["staff_id"]
        audit.record(
            conn,
            request,
            WardScope(principal, body.ward_id),
            "user.bind_staff",
            "app_user",
            str(principal.user_id),
            {"staff_id": str(staff_id)},
        )
    return {"bound": True, "staff_id": str(staff_id), "ward_id": str(body.ward_id)}
