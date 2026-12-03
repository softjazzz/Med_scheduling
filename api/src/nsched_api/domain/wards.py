"""Ward reads and version bumps."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from nsched_api.db import Conn, trusted
from nsched_api.errors import ApiError


def _has_swap_auto_approve_column(conn: Conn) -> bool:
    row = conn.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'ward' "
        "AND column_name = 'swap_auto_approve_enabled'"
    ).fetchone()
    return row is not None


def ward_summaries(conn: Conn, ward_ids: Sequence[uuid.UUID]) -> list[dict[str, Any]]:
    if not ward_ids:
        return []
    swap_col = (
        "w.swap_auto_approve_enabled,"
        if _has_swap_auto_approve_column(conn)
        else "false AS swap_auto_approve_enabled,"
    )
    rows = conn.execute(
        trusted(
            f"""
        SELECT w.id, w.code, w.name, w.timezone, w.config_version, w.rule_set_version,
               {swap_col}
               w.department_id,
               d.code AS department_code,
               d.name AS department_name,
               d.campus_id,
               coalesce(
                   jsonb_agg(jsonb_build_object('code', s.code, 'name', s.name) ORDER BY s.code)
                   FILTER (WHERE s.id IS NOT NULL), '[]') AS sites
        FROM ward w
        LEFT JOIN department d ON d.id = w.department_id
        LEFT JOIN ward_site ws ON ws.ward_id = w.id
        LEFT JOIN site s ON s.id = ws.site_id
        WHERE w.id = ANY(%s)
        GROUP BY w.id, d.code, d.name, d.campus_id ORDER BY w.code
        """
        ),
        (list(ward_ids),),
    ).fetchall()
    return [
        {
            "id": str(r["id"]),
            "code": r["code"],
            "name": r["name"],
            "timezone": r["timezone"],
            "config_version": r["config_version"],
            "rule_set_version": r["rule_set_version"],
            "swap_auto_approve_enabled": bool(r["swap_auto_approve_enabled"]),
            "department_id": str(r["department_id"]) if r["department_id"] else None,
            "department_code": r["department_code"],
            "department_name": r["department_name"],
            "campus_id": str(r["campus_id"]) if r["campus_id"] else None,
            "sites": r["sites"],
        }
        for r in rows
    ]


def ward_summary(conn: Conn, ward_id: uuid.UUID) -> dict[str, Any]:
    found = ward_summaries(conn, [ward_id])
    if not found:  # authorized but invisible under RLS: treat as forbidden
        raise ApiError(403, "WARD_FORBIDDEN", "没有这个科室的访问权限")
    return found[0]


def site_codes(conn: Conn, ward_id: uuid.UUID) -> set[str]:
    rows = conn.execute(
        "SELECT s.code FROM ward_site ws JOIN site s ON s.id = ws.site_id WHERE ws.ward_id = %s",
        (ward_id,),
    ).fetchall()
    return {r["code"] for r in rows}


def bump_config_version(conn: Conn, ward_id: uuid.UUID) -> int:
    row = conn.execute(
        "UPDATE ward SET config_version = config_version + 1 WHERE id = %s "
        "RETURNING config_version",
        (ward_id,),
    ).fetchone()
    assert row is not None
    return row["config_version"]


def lock_config(conn: Conn, ward_id: uuid.UUID) -> dict[str, Any]:
    """Serialize configuration-dependent writes before reading their inputs.

    The transaction already owns its idempotency record. Always acquire this
    ward lock before a period or a staff/shift row, and retain it through the
    final validation and commit, so rules and their referenced configuration
    cannot each validate against the other's old version.

    The ward key never changes. NO KEY UPDATE still excludes other configuration
    writers but allows foreign-key checks from independent result writes.
    """
    row = conn.execute(
        "SELECT config_version, rule_set_version FROM ward WHERE id = %s FOR NO KEY UPDATE",
        (ward_id,),
    ).fetchone()
    if row is None:
        raise ApiError(403, "WARD_FORBIDDEN", "没有这个科室的访问权限")
    return row


def check_config_version(conn: Conn, ward_id: uuid.UUID, expected: int) -> None:
    """Lock the ward row and compare its configuration version."""
    row = lock_config(conn, ward_id)
    if row["config_version"] != expected:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "科室配置已被修改，请刷新后重试",
            current_version=row["config_version"],
        )
