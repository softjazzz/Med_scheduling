"""Formal username/password authentication and role-scoped credential management (S43 AC-06).

All writes to pre-auth identity tables (``app_user``, ``api_token``) go strictly through
controlled ``SECURITY DEFINER`` functions so ``nsched_app`` retains 0 table-level write privileges.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.admin import hash_token
from nsched_api.auth import CurrentPrincipal, Principal, TenantScope, database
from nsched_api.db import Conn, Database
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.passwords import (
    dummy_verify,
    hash_password,
    validate_password_strength,
    validate_username,
    verify_password,
)

router = APIRouter(tags=["auth"])

MAX_FAILED_LOGIN_ATTEMPTS = 5
LOGIN_LOCK_MINUTES = 15
LOGIN_TOKEN_TTL_DAYS = 7

_INVALID_CREDENTIALS = ApiError(401, "INVALID_CREDENTIALS", "账号或密码错误")


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class AdminCredentialsSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str | None = Field(default=None, max_length=64)
    password: str | None = Field(default=None, max_length=128)


def _target_user_ward_ids(conn: Conn, tenant_id: uuid.UUID, user_id: uuid.UUID) -> set[uuid.UUID]:
    wards: set[uuid.UUID] = set()
    for row in conn.execute(
        "SELECT ward_id FROM user_ward WHERE tenant_id = %s AND user_id = %s",
        (tenant_id, user_id),
    ).fetchall():
        wards.add(row["ward_id"])
    st_row = conn.execute(
        "SELECT st.ward_id FROM app_user u "
        "JOIN staff st ON st.id = u.staff_id AND st.tenant_id = u.tenant_id "
        "WHERE u.id = %s AND u.tenant_id = %s",
        (user_id, tenant_id),
    ).fetchone()
    if st_row is not None and st_row["ward_id"] is not None:
        wards.add(st_row["ward_id"])
    return wards


def _target_user_scopes(
    conn: Conn, tenant_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[set[uuid.UUID], set[uuid.UUID], set[uuid.UUID]]:
    wards = _target_user_ward_ids(conn, tenant_id, user_id)
    depts: set[uuid.UUID] = set()
    campuses: set[uuid.UUID] = set()
    for row in conn.execute(
        "SELECT scope_level, scope_id FROM user_org_scope "
        "WHERE tenant_id = %s AND user_id = %s AND revoked_at IS NULL",
        (tenant_id, user_id),
    ).fetchall():
        if row["scope_level"] == "ward":
            wards.add(row["scope_id"])
        elif row["scope_level"] == "department":
            depts.add(row["scope_id"])
        elif row["scope_level"] == "campus":
            campuses.add(row["scope_id"])
    return wards, depts, campuses


def _assert_can_manage_user(
    conn: Conn,
    principal: Principal,
    target: dict[str, Any],
) -> None:
    if not principal.is_manager:
        raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权管理账号凭据")

    target_id: uuid.UUID = target["id"]
    target_role: str = target["role"]

    if principal.role == "head_nurse":
        if target_role != "nurse":
            raise ApiError(403, "ROLE_FORBIDDEN", "护士长仅可为本病区护士设置登录账号与密码")
        target_wards = _target_user_ward_ids(conn, principal.tenant_id, target_id)
        if not (target_wards & principal.write_ward_ids):
            raise ApiError(403, "WARD_FORBIDDEN", "只能管理所属可写病区的护士账号")
        return

    if principal.role == "dept_head_nurse":
        if target_role not in ("head_nurse", "scheduler_specialist", "nurse"):
            raise ApiError(
                403, "ROLE_FORBIDDEN", "科护士长仅可为管辖病区护士长、排班专员与护士设置凭据"
            )
        target_wards, _, _ = _target_user_scopes(conn, principal.tenant_id, target_id)
        if not (target_wards & principal.write_ward_ids):
            raise ApiError(403, "WARD_FORBIDDEN", "只能管理管辖可写病区内的用户账号")
        return

    # nursing_dept
    if principal.has_tenant_write_scope:
        return
    if target_role == "nursing_dept" and target_id != principal.user_id:
        raise ApiError(403, "ROLE_FORBIDDEN", "局部护理部账号无权修改其他护理部账号凭据")
    if target_id == principal.user_id:
        return
    target_wards, target_depts, target_campuses = _target_user_scopes(
        conn, principal.tenant_id, target_id
    )
    if not (
        (target_wards & principal.write_ward_ids)
        or (target_depts & principal.write_department_ids)
        or (target_campuses & principal.write_campus_ids)
    ):
        raise ApiError(403, "WARD_FORBIDDEN", "目标用户不在当前账号的可写组织范围内")


def _admin_user_out(row: dict[str, Any], ward_ids: list[str]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "staff_id": str(row["staff_id"]) if row["staff_id"] else None,
        "employee_no": row.get("employee_no"),
        "ward_ids": ward_ids,
        "has_password": bool(row["has_password"]),
        "locked_until": row["locked_until"].isoformat() if row["locked_until"] else None,
        "active": bool(row["active"]),
    }


@router.post("/auth/login")
def login_with_password(
    body: LoginRequest,
    db: Annotated[Database, Depends(database)],
) -> dict[str, Any]:
    """Authenticate using username + password (scrypt), issuing a 7-day Bearer token."""
    username = body.username.strip()
    if not username or not body.password:
        dummy_verify(body.password or "")
        raise _INVALID_CREDENTIALS

    pending_error: ApiError | None = None
    token = ""
    expires_at = datetime.now(UTC)
    user_payload: dict[str, Any] = {}
    user_role = ""
    user_staff_id: str | None = None

    with db.tx() as conn:
        row = conn.execute(
            """
            SELECT id, tenant_id, role, display_name, staff_id, username,
                   password_hash, active, failed_login_count, locked_until
              FROM app_user
             WHERE lower(username) = lower(%s)
            """,
            (username,),
        ).fetchone()

        if row is None or not row["active"] or not row["password_hash"]:
            dummy_verify(body.password)
            raise _INVALID_CREDENTIALS

        now_utc = datetime.now(UTC)
        locked_until: datetime | None = row["locked_until"]
        if locked_until is not None and locked_until > now_utc:
            raise ApiError(
                429,
                "ACCOUNT_LOCKED",
                "密码连续错误次数过多，账号已暂时锁定",
                f"请于 {locked_until.isoformat()} 后重试，或联系管理员重置密码",
                locked_until=locked_until.isoformat(),
            )

        if not verify_password(body.password, row["password_hash"]):
            fail_row = conn.execute(
                "SELECT failed_login_count, locked_until "
                "FROM auth_record_login_failure(%s, %s, %s)",
                (row["id"], MAX_FAILED_LOGIN_ATTEMPTS, LOGIN_LOCK_MINUTES),
            ).fetchone()
            if fail_row is not None and fail_row["locked_until"] is not None:
                locked_str = fail_row["locked_until"].isoformat()
                pending_error = ApiError(
                    429,
                    "ACCOUNT_LOCKED",
                    "密码连续错误次数过多，账号已暂时锁定 15 分钟",
                    f"请于 {locked_str} 后重试，或联系管理员重置密码",
                    locked_until=locked_str,
                )
            else:
                pending_error = _INVALID_CREDENTIALS
        else:
            token = "nst_" + secrets.token_urlsafe(32)
            expires_at = now_utc + timedelta(days=LOGIN_TOKEN_TTL_DAYS)
            conn.execute(
                "SELECT auth_complete_login(%s, %s, %s)",
                (row["id"], hash_token(token), expires_at),
            )
            user_payload = {
                "id": str(row["id"]),
                "username": row["username"],
                "display_name": row["display_name"],
            }
            user_role = row["role"]
            user_staff_id = str(row["staff_id"]) if row["staff_id"] else None

    if pending_error is not None:
        raise pending_error

    return {
        "token": token,
        "expires_at": expires_at.isoformat(),
        "user": user_payload,
        "role": user_role,
        "staff_id": user_staff_id,
    }


@router.post("/auth/logout")
def logout_current_token(
    principal: CurrentPrincipal,
    db: Annotated[Database, Depends(database)],
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """Revoke the caller's active Bearer token."""
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not token:
        raise ApiError(401, "UNAUTHENTICATED", "请先登录")
    with db.tx_for_principal(principal) as conn:
        row = conn.execute(
            "SELECT auth_revoke_token(%s) AS revoked",
            (hash_token(token),),
        ).fetchone()
    return {"revoked": bool(row and row["revoked"])}


@router.post("/auth/change-password")
def change_own_password(
    request: Request,
    principal: CurrentPrincipal,
    key: IdempotencyKey,
    body: ChangePasswordRequest,
) -> JSONResponse:
    """Allow any authenticated user to update their own password after verifying the old one."""
    validate_password_strength(body.new_password, field_path="new_password")
    scope = TenantScope(principal)

    def operation(conn: Conn) -> tuple[int, Any]:
        row = conn.execute(
            "SELECT password_hash FROM app_user WHERE id = %s AND tenant_id = %s AND active",
            (principal.user_id, principal.tenant_id),
        ).fetchone()
        if row is None or not verify_password(body.current_password, row["password_hash"]):
            raise ApiError(401, "INVALID_CREDENTIALS", "当前密码不正确")

        new_hash = hash_password(body.new_password)
        conn.execute("SELECT auth_set_own_password(%s)", (new_hash,))
        audit.record(
            conn,
            request,
            scope,
            "auth.change_password",
            "app_user",
            str(principal.user_id),
            {},
        )
        return 200, {"changed": True}

    # Never pass plaintext passwords into idempotency hash payload directly.
    redacted_payload = {
        "op": "change_password",
        "cur_sha": hashlib.sha256(body.current_password.encode("utf-8")).hexdigest(),
        "new_sha": hashlib.sha256(body.new_password.encode("utf-8")).hexdigest(),
    }
    return run_write(request, scope, key, redacted_payload, operation)


@router.get("/admin/users")
def list_admin_users(
    principal: CurrentPrincipal,
    db: Annotated[Database, Depends(database)],
    role: Annotated[str | None, Query(max_length=32)] = None,
    ward_id: uuid.UUID | None = None,
    q: Annotated[str | None, Query(max_length=64)] = None,
) -> list[dict[str, Any]]:
    """List same-tenant users within the manager's writable organization scope."""
    if not principal.is_manager:
        raise ApiError(403, "ROLE_FORBIDDEN", "仅管理者可查看账号列表")
    if ward_id is not None and ward_id not in principal.read_ward_ids:
        raise ApiError(403, "WARD_FORBIDDEN", "没有这个科室的访问权限")

    with db.tx_for_principal(principal) as conn:
        rows = conn.execute(
            """
            SELECT u.id, u.username, u.display_name, u.role, u.staff_id,
                   coalesce(u.employee_no, st.employee_no) AS employee_no,
                   (u.password_hash IS NOT NULL) AS has_password,
                   u.locked_until, u.active
              FROM app_user u
              LEFT JOIN staff st ON st.id = u.staff_id AND st.tenant_id = u.tenant_id
             WHERE u.tenant_id = %s
             ORDER BY u.role, u.display_name, u.id
            """,
            (principal.tenant_id,),
        ).fetchall()

        uw_rows = conn.execute(
            "SELECT user_id, ward_id FROM user_ward WHERE tenant_id = %s",
            (principal.tenant_id,),
        ).fetchall()
        wards_by_user: dict[uuid.UUID, set[uuid.UUID]] = {}
        for uw in uw_rows:
            wards_by_user.setdefault(uw["user_id"], set()).add(uw["ward_id"])

        staff_ward_rows = conn.execute(
            "SELECT u.id AS user_id, st.ward_id FROM app_user u "
            "JOIN staff st ON st.id = u.staff_id AND st.tenant_id = u.tenant_id "
            "WHERE u.tenant_id = %s",
            (principal.tenant_id,),
        ).fetchall()
        for sw in staff_ward_rows:
            wards_by_user.setdefault(sw["user_id"], set()).add(sw["ward_id"])

        scope_rows = conn.execute(
            "SELECT user_id, scope_level, scope_id FROM user_org_scope "
            "WHERE tenant_id = %s AND revoked_at IS NULL",
            (principal.tenant_id,),
        ).fetchall()
        depts_by_user: dict[uuid.UUID, set[uuid.UUID]] = {}
        campuses_by_user: dict[uuid.UUID, set[uuid.UUID]] = {}
        for sc in scope_rows:
            if sc["scope_level"] == "ward":
                wards_by_user.setdefault(sc["user_id"], set()).add(sc["scope_id"])
            elif sc["scope_level"] == "department":
                depts_by_user.setdefault(sc["user_id"], set()).add(sc["scope_id"])
            elif sc["scope_level"] == "campus":
                campuses_by_user.setdefault(sc["user_id"], set()).add(sc["scope_id"])

    keyword = (q or "").strip().lower()
    result: list[dict[str, Any]] = []
    for row in rows:
        uid: uuid.UUID = row["id"]
        urole: str = row["role"]
        uwards = wards_by_user.get(uid, set())
        udepts = depts_by_user.get(uid, set())
        ucampuses = campuses_by_user.get(uid, set())

        if principal.role == "head_nurse":
            if urole != "nurse" or not (uwards & principal.write_ward_ids):
                continue
        elif principal.role == "dept_head_nurse":
            if urole not in ("head_nurse", "scheduler_specialist", "nurse") or not (
                uwards & principal.write_ward_ids
            ):
                continue
        elif not principal.has_tenant_write_scope:
            if urole == "nursing_dept" and uid != principal.user_id:
                continue
            if uid != principal.user_id and not (
                (uwards & principal.write_ward_ids)
                or (udepts & principal.write_department_ids)
                or (ucampuses & principal.write_campus_ids)
            ):
                continue

        if role and urole != role:
            continue
        if ward_id is not None and ward_id not in uwards:
            continue
        if keyword:
            hay = " ".join(
                str(x or "").lower()
                for x in (row["username"], row["display_name"], row["employee_no"])
            )
            if keyword not in hay:
                continue

        result.append(_admin_user_out(row, sorted(str(w) for w in uwards)))

    return result


@router.post("/admin/users/{user_id}/credentials")
def admin_set_user_credentials(
    request: Request,
    user_id: uuid.UUID,
    principal: CurrentPrincipal,
    key: IdempotencyKey,
    body: AdminCredentialsSet,
) -> JSONResponse:
    """Set or reset username and/or password for a subordinate user within writable org scope."""
    if not principal.is_manager:
        raise ApiError(403, "ROLE_FORBIDDEN", "仅管理者可设置用户登录账号与密码")
    if body.username is None and body.password is None:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            "请至少提供账号名或新密码",
            errors=[{"path": "password", "message": "username 与 password 不能同时为空"}],
        )
    clean_username = (
        validate_username(body.username, field_path="username")
        if body.username is not None
        else None
    )
    if body.password is not None:
        validate_password_strength(body.password, field_path="password")

    scope = TenantScope(principal)

    def _authorize(conn: Conn) -> None:
        target = conn.execute(
            "SELECT id, role FROM app_user WHERE id = %s AND tenant_id = %s",
            (user_id, principal.tenant_id),
        ).fetchone()
        if target is None:
            raise ApiError(404, "USER_NOT_FOUND", "没有找到该同院用户")
        _assert_can_manage_user(conn, principal, target)

    def operation(conn: Conn) -> tuple[int, Any]:
        pw_hash = hash_password(body.password) if body.password is not None else None
        try:
            conn.execute(
                "SELECT auth_admin_set_credentials(%s, %s, %s)",
                (user_id, clean_username, pw_hash),
            )
        except psycopg.Error as exc:
            if exc.sqlstate == "23505":
                raise ApiError(
                    409, "USERNAME_TAKEN", "该登录账号已被使用，请更换其他账号名"
                ) from exc
            if exc.sqlstate == "P0002":
                raise ApiError(404, "USER_NOT_FOUND", "没有找到该同院用户") from exc
            if exc.sqlstate == "42501":
                if "WARD_FORBIDDEN" in str(exc):
                    raise ApiError(
                        403, "WARD_FORBIDDEN", "目标用户不在当前账号的可写范围内"
                    ) from exc
                raise ApiError(403, "ROLE_FORBIDDEN", "当前角色无权管理目标用户凭据") from exc
            raise

        updated = conn.execute(
            """
            SELECT u.id, u.username, u.display_name, u.role, u.staff_id,
                   coalesce(u.employee_no, st.employee_no) AS employee_no,
                   (u.password_hash IS NOT NULL) AS has_password,
                   u.locked_until, u.active
              FROM app_user u
              LEFT JOIN staff st ON st.id = u.staff_id AND st.tenant_id = u.tenant_id
             WHERE u.id = %s AND u.tenant_id = %s
            """,
            (user_id, principal.tenant_id),
        ).fetchone()
        assert updated is not None
        uwards, _, _ = _target_user_scopes(conn, principal.tenant_id, user_id)
        audit.record(
            conn,
            request,
            scope,
            "auth.admin_set_credentials",
            "app_user",
            str(user_id),
            {
                "username_updated": clean_username is not None,
                "password_updated": body.password is not None,
            },
        )
        return 200, _admin_user_out(updated, sorted(str(w) for w in uwards))

    redacted_payload = {
        "user_id": str(user_id),
        "username": clean_username,
        "pw_sha": (
            hashlib.sha256(body.password.encode("utf-8")).hexdigest()
            if body.password is not None
            else None
        ),
    }
    return run_write(request, scope, key, redacted_payload, operation, authorize=_authorize)
