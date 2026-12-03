"""Administrative operations run with the owner role (CLI, tests, dev seeding).

These bypass row-level security on purpose: they set up tenants, sites, wards,
users and tokens, which the head nurse cannot do through the API (S03 scope).
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import tuple_row

from nsched_api.ids import uuid7
from nsched_api.passwords import hash_password


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_tenant(conn: psycopg.Connection[Any], name: str) -> uuid.UUID:
    tenant_id = uuid7()
    conn.execute("INSERT INTO tenant (id, name) VALUES (%s, %s)", (tenant_id, name))
    return tenant_id


def create_site(
    conn: psycopg.Connection[Any], tenant_id: uuid.UUID, code: str, name: str
) -> uuid.UUID:
    site_id = uuid7()
    conn.execute(
        "INSERT INTO site (id, tenant_id, code, name) VALUES (%s, %s, %s, %s)",
        (site_id, tenant_id, code, name),
    )
    return site_id


def create_department(
    conn: psycopg.Connection[Any],
    tenant_id: uuid.UUID,
    code: str,
    name: str,
    campus_id: uuid.UUID | None = None,
) -> uuid.UUID:
    department_id = uuid7()
    conn.execute(
        "INSERT INTO department (id, tenant_id, campus_id, code, name) VALUES (%s, %s, %s, %s, %s)",
        (department_id, tenant_id, campus_id, code, name),
    )
    return department_id


def create_ward(
    conn: psycopg.Connection[Any],
    tenant_id: uuid.UUID,
    code: str,
    name: str,
    site_ids: Iterable[uuid.UUID] = (),
    *,
    department_id: uuid.UUID | None = None,
) -> uuid.UUID:
    ward_id = uuid7()
    if department_id is None:
        conn.execute(
            "INSERT INTO ward (id, tenant_id, code, name) VALUES (%s, %s, %s, %s)",
            (ward_id, tenant_id, code, name),
        )
    else:
        conn.execute(
            "INSERT INTO ward (id, tenant_id, department_id, code, name) "
            "VALUES (%s, %s, %s, %s, %s)",
            (ward_id, tenant_id, department_id, code, name),
        )
    for site_id in site_ids:
        conn.execute(
            "INSERT INTO ward_site (tenant_id, ward_id, site_id) VALUES (%s, %s, %s)",
            (tenant_id, ward_id, site_id),
        )
    return ward_id


def create_user(
    conn: psycopg.Connection[Any],
    tenant_id: uuid.UUID,
    display_name: str,
    role: str,
    ward_ids: Iterable[uuid.UUID] = (),
    *,
    staff_id: uuid.UUID | None = None,
    employee_no: str | None = None,
    job_title: str | None = None,
    trusted_employee_no: str | None = None,
    binding_code: str | None = None,
    binding_code_staff_id: uuid.UUID | None = None,
    binding_code_expires_at: datetime | None = None,
    username: str | None = None,
    password: str | None = None,
) -> uuid.UUID:
    user_id = uuid7()
    code_hash = hash_token(binding_code.strip()) if binding_code and binding_code.strip() else None
    if (
        staff_id is None
        and employee_no is None
        and job_title is None
        and trusted_employee_no is None
        and code_hash is None
        and binding_code_staff_id is None
    ):
        conn.execute(
            "INSERT INTO app_user (id, tenant_id, display_name, role) VALUES (%s, %s, %s, %s)",
            (user_id, tenant_id, display_name, role),
        )
    elif trusted_employee_no is None and code_hash is None and binding_code_staff_id is None:
        conn.execute(
            "INSERT INTO app_user "
            "(id, tenant_id, display_name, role, staff_id, employee_no, job_title) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (user_id, tenant_id, display_name, role, staff_id, employee_no, job_title),
        )
    else:
        conn.execute(
            "INSERT INTO app_user "
            "(id, tenant_id, display_name, role, staff_id, employee_no, job_title, "
            "trusted_employee_no, binding_code_hash, binding_code_staff_id, "
            "binding_code_expires_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                user_id,
                tenant_id,
                display_name,
                role,
                staff_id,
                employee_no,
                job_title,
                trusted_employee_no.strip() if trusted_employee_no else None,
                code_hash,
                binding_code_staff_id,
                binding_code_expires_at,
            ),
        )
    if username is not None or password is not None:
        set_user_credentials(conn, user_id, username=username, password=password)
    for ward_id in ward_ids:
        conn.execute(
            "INSERT INTO user_ward (tenant_id, user_id, ward_id) VALUES (%s, %s, %s)",
            (tenant_id, user_id, ward_id),
        )
    return user_id


def set_user_credentials(
    conn: psycopg.Connection[Any],
    user_id: uuid.UUID,
    *,
    username: str | None = None,
    password: str | None = None,
) -> None:
    """Owner-role helper for setting username and scrypt password hash in seeds/tests."""
    clean_username = username.strip() if username is not None else None
    pw_hash = hash_password(password) if password is not None else None
    conn.execute(
        """
        UPDATE app_user
           SET username = coalesce(%s::text, username),
               password_hash = coalesce(%s::text, password_hash),
               password_updated_at = CASE
                   WHEN %s::text IS NOT NULL THEN now()
                   ELSE password_updated_at
               END,
               failed_login_count = 0,
               locked_until = NULL
         WHERE id = %s
        """,
        (clean_username, pw_hash, pw_hash, user_id),
    )


def issue_binding_code(
    conn: psycopg.Connection[Any],
    user_id: uuid.UUID,
    binding_code: str,
    *,
    staff_id: uuid.UUID,
    expires_at: datetime | None = None,
) -> None:
    """Provision or rotate a single-use binding code bound to a specific target staff_id."""
    conn.execute(
        "UPDATE app_user "
        "SET binding_code_hash = %s, binding_code_staff_id = %s, "
        "binding_code_expires_at = %s, binding_code_used_at = NULL "
        "WHERE id = %s",
        (hash_token(binding_code.strip()), staff_id, expires_at, user_id),
    )


def grant_org_scope(
    conn: psycopg.Connection[Any],
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    scope_level: str,
    scope_id: uuid.UUID,
    access_mode: str = "read",
    *,
    allow_cross_ward_copy: bool = False,
    granted_by: uuid.UUID | None = None,
    grant_kind: str | None = None,
) -> uuid.UUID:
    grant_id = uuid7()
    cur = conn.cursor(row_factory=tuple_row)  # works whatever the connection's row factory
    has_grant_kind = (
        cur.execute(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'user_org_scope' "
            "AND column_name = 'grant_kind'"
        ).fetchone()
        is not None
    )
    if has_grant_kind:
        effective_kind = grant_kind
        if effective_kind is None:
            role_row = cur.execute(
                "SELECT role FROM app_user WHERE id = %s AND tenant_id = %s",
                (user_id, tenant_id),
            ).fetchone()
            user_role = role_row[0] if role_row is not None else None
            effective_kind = (
                "specialist_delegation" if user_role == "scheduler_specialist" else "org_assignment"
            )
        conn.execute(
            "INSERT INTO user_org_scope "
            "(id, tenant_id, user_id, scope_level, scope_id, access_mode, "
            "allow_cross_ward_copy, grant_kind, granted_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                grant_id,
                tenant_id,
                user_id,
                scope_level,
                scope_id,
                access_mode,
                allow_cross_ward_copy,
                effective_kind,
                granted_by,
            ),
        )
    else:
        conn.execute(
            "INSERT INTO user_org_scope "
            "(id, tenant_id, user_id, scope_level, scope_id, access_mode, "
            "allow_cross_ward_copy, granted_by) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                grant_id,
                tenant_id,
                user_id,
                scope_level,
                scope_id,
                access_mode,
                allow_cross_ward_copy,
                granted_by,
            ),
        )
    return grant_id


def revoke_org_scope(conn: psycopg.Connection[Any], grant_id: uuid.UUID) -> None:
    conn.execute(
        "UPDATE user_org_scope SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL",
        (grant_id,),
    )


def issue_token(
    conn: psycopg.Connection[Any], user_id: uuid.UUID, expires_at: datetime | None = None
) -> str:
    """Create a token and return it; only its hash is stored."""
    token = "nst_" + secrets.token_urlsafe(32)
    cur = conn.cursor(row_factory=tuple_row)  # works whatever the connection's row factory
    row = cur.execute("SELECT tenant_id FROM app_user WHERE id = %s", (user_id,)).fetchone()
    assert row is not None, "unknown user"
    conn.execute(
        "INSERT INTO api_token (token_hash, tenant_id, user_id, expires_at) "
        "VALUES (%s, %s, %s, %s)",
        (hash_token(token), row[0], user_id, expires_at),
    )
    return token


def revoke_token(conn: psycopg.Connection[Any], token: str) -> None:
    conn.execute(
        "UPDATE api_token SET revoked_at = now() WHERE token_hash = %s", (hash_token(token),)
    )
