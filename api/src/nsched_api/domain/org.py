"""Organization hierarchy queries, topology helpers, and specialist administration (S27)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from nsched_api.auth import Principal
from nsched_api.db import Conn
from nsched_api.errors import ApiError


@dataclass(frozen=True)
class WardTopology:
    """Trusted server-side organization ancestry for a ward."""

    ward_id: uuid.UUID
    department_id: uuid.UUID | None
    campus_ids: frozenset[uuid.UUID]


def ward_topology(conn: Conn, ward_id: uuid.UUID) -> WardTopology:
    """Resolve a ward's department and campus set (department.campus_id union ward_site)."""
    row = conn.execute(
        """
        SELECT w.id, w.department_id, d.campus_id
        FROM ward w
        LEFT JOIN department d ON d.id = w.department_id
        WHERE w.id = %s
        """,
        (ward_id,),
    ).fetchone()
    if row is None:
        raise ApiError(403, "WARD_FORBIDDEN", "没有这个科室的访问权限")
    campuses: set[uuid.UUID] = set()
    if row["campus_id"] is not None:
        campuses.add(row["campus_id"])
    for site_row in conn.execute(
        "SELECT site_id FROM ward_site WHERE ward_id = %s", (ward_id,)
    ).fetchall():
        campuses.add(site_row["site_id"])
    return WardTopology(
        ward_id=ward_id,
        department_id=row["department_id"],
        campus_ids=frozenset(campuses),
    )


def writable_ward_departments(
    conn: Conn, principal: Principal
) -> dict[uuid.UUID, uuid.UUID | None]:
    """Map each ward writable by ``principal`` to its nullable ``department_id``."""
    if not principal.write_ward_ids:
        return {}
    rows = conn.execute(
        "SELECT id, department_id FROM ward WHERE id = ANY(%s)",
        (list(principal.write_ward_ids),),
    ).fetchall()
    return {r["id"]: r["department_id"] for r in rows}


def verify_scope_in_tenant(
    conn: Conn, tenant_id: uuid.UUID, scope_level: str, scope_id: uuid.UUID
) -> bool:
    """Check whether ``(scope_level, scope_id)`` exists inside ``tenant_id``."""
    if scope_level == "tenant":
        return scope_id == tenant_id
    if scope_level == "campus":
        row = conn.execute(
            "SELECT 1 FROM site WHERE id = %s AND tenant_id = %s",
            (scope_id, tenant_id),
        ).fetchone()
        return row is not None
    if scope_level == "department":
        row = conn.execute(
            "SELECT 1 FROM department WHERE id = %s AND tenant_id = %s",
            (scope_id, tenant_id),
        ).fetchone()
        return row is not None
    if scope_level == "ward":
        row = conn.execute(
            "SELECT 1 FROM ward WHERE id = %s AND tenant_id = %s",
            (scope_id, tenant_id),
        ).fetchone()
        return row is not None
    return False


def org_tree(conn: Conn, principal: Principal) -> dict[str, Any]:
    """Return the caller's readable subtree (campuses -> departments -> wards)."""
    campuses_rows = conn.execute("SELECT id, code, name FROM site ORDER BY code").fetchall()
    dept_rows = conn.execute(
        "SELECT id, campus_id, code, name FROM department ORDER BY code"
    ).fetchall()
    ward_rows = conn.execute(
        "SELECT id, department_id, code, name FROM ward ORDER BY code"
    ).fetchall()
    ward_site_rows = conn.execute("SELECT ward_id, site_id FROM ward_site").fetchall()

    sites_by_ward: dict[uuid.UUID, list[uuid.UUID]] = {}
    for ws in ward_site_rows:
        sites_by_ward.setdefault(ws["ward_id"], []).append(ws["site_id"])

    wards_by_dept: dict[uuid.UUID, list[dict[str, Any]]] = {}
    wards_by_campus: dict[uuid.UUID, list[dict[str, Any]]] = {}
    unassigned_wards: list[dict[str, Any]] = []

    for w in ward_rows:
        ward_id: uuid.UUID = w["id"]
        dept_id: uuid.UUID | None = w["department_id"]
        ward_node = {
            "id": str(ward_id),
            "code": w["code"],
            "name": w["name"],
            "department_id": str(dept_id) if dept_id else None,
            "can_write": principal.can_write_ward(ward_id),
        }
        if dept_id is not None:
            wards_by_dept.setdefault(dept_id, []).append(ward_node)
        else:
            attached = sites_by_ward.get(ward_id, [])
            if attached:
                for site_id in attached:
                    wards_by_campus.setdefault(site_id, []).append(ward_node)
            else:
                unassigned_wards.append(ward_node)

    depts_by_campus: dict[uuid.UUID, list[dict[str, Any]]] = {}
    unassigned_depts: list[dict[str, Any]] = []
    for d in dept_rows:
        d_id: uuid.UUID = d["id"]
        campus_id: uuid.UUID | None = d["campus_id"]
        dept_node = {
            "id": str(d_id),
            "code": d["code"],
            "name": d["name"],
            "campus_id": str(campus_id) if campus_id else None,
            "wards": wards_by_dept.get(d_id, []),
        }
        if campus_id is not None:
            depts_by_campus.setdefault(campus_id, []).append(dept_node)
        else:
            unassigned_depts.append(dept_node)

    campuses = [
        {
            "id": str(c["id"]),
            "code": c["code"],
            "name": c["name"],
            "departments": depts_by_campus.get(c["id"], []),
            "wards": wards_by_campus.get(c["id"], []),
        }
        for c in campuses_rows
    ]
    return {
        "campuses": campuses,
        "unassigned_departments": unassigned_depts,
        "unassigned_wards": unassigned_wards,
    }


def grant_out(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(row["id"]),
        "user_id": str(row["user_id"]),
        "scope_level": row["scope_level"],
        "scope_id": str(row["scope_id"]),
        "access_mode": row["access_mode"],
        "allow_cross_ward_copy": bool(row["allow_cross_ward_copy"]),
        "granted_by": str(row["granted_by"]) if row.get("granted_by") else None,
        "granted_at": row["granted_at"].isoformat(),
        "revoked_at": row["revoked_at"].isoformat() if row.get("revoked_at") else None,
    }
    if "user_display_name" in row:
        out["user_display_name"] = row["user_display_name"]
    if "user_role" in row:
        out["user_role"] = row["user_role"]
    if "employee_no" in row:
        out["employee_no"] = row["employee_no"]
    if "job_title" in row:
        out["job_title"] = row["job_title"]
    return out


def list_specialist_candidates(
    conn: Conn,
    tenant_id: uuid.UUID,
    *,
    job_title: str | None = None,
    employee_no: str | None = None,
    campus_id: uuid.UUID | None = None,
    department_id: uuid.UUID | None = None,
    ward_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    """Query active same-tenant non-nursing_dept candidates; never returns phone or pregnancy."""
    rows = conn.execute(
        """
        SELECT
            u.id AS user_id,
            u.role,
            u.display_name,
            u.staff_id,
            u.employee_no AS user_employee_no,
            u.job_title AS user_job_title,
            s.employee_no AS staff_employee_no,
            s.name AS staff_name,
            s.job_title AS staff_job_title,
            coalesce(
                s.ward_id,
                (SELECT uw.ward_id FROM user_ward uw
                  WHERE uw.user_id = u.id AND uw.tenant_id = u.tenant_id
                  ORDER BY uw.ward_id LIMIT 1)
            ) AS effective_ward_id
        FROM app_user u
        LEFT JOIN staff s ON s.id = u.staff_id AND s.tenant_id = u.tenant_id
        WHERE u.tenant_id = %s
          AND u.active
          AND u.role <> 'nursing_dept'
        ORDER BY coalesce(u.employee_no, s.employee_no, ''), u.display_name, u.id
        """,
        (tenant_id,),
    ).fetchall()

    ward_info: dict[uuid.UUID, dict[str, Any]] = {}
    for wr in conn.execute(
        """
        SELECT w.id, w.department_id, d.campus_id
        FROM ward w
        LEFT JOIN department d ON d.id = w.department_id
        WHERE w.tenant_id = %s
        """,
        (tenant_id,),
    ).fetchall():
        ward_info[wr["id"]] = wr

    ward_sites: dict[uuid.UUID, set[uuid.UUID]] = {}
    for ws in conn.execute(
        "SELECT ward_id, site_id FROM ward_site WHERE tenant_id = %s",
        (tenant_id,),
    ).fetchall():
        ward_sites.setdefault(ws["ward_id"], set()).add(ws["site_id"])

    user_wards: dict[uuid.UUID, set[uuid.UUID]] = {}
    for uw in conn.execute(
        "SELECT user_id, ward_id FROM user_ward WHERE tenant_id = %s",
        (tenant_id,),
    ).fetchall():
        user_wards.setdefault(uw["user_id"], set()).add(uw["ward_id"])

    scopes_by_user: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for sr in conn.execute(
        """
        SELECT id, user_id, scope_level, scope_id, access_mode,
               allow_cross_ward_copy, granted_by, granted_at, revoked_at
        FROM user_org_scope
        WHERE tenant_id = %s AND revoked_at IS NULL
        ORDER BY granted_at, id
        """,
        (tenant_id,),
    ).fetchall():
        scopes_by_user.setdefault(sr["user_id"], []).append(grant_out(sr))

    jt_needle = (job_title or "").strip().lower()
    emp_needle = (employee_no or "").strip()

    result: list[dict[str, Any]] = []
    for r in rows:
        eff_emp = r["user_employee_no"] or r["staff_employee_no"]
        eff_title = r["user_job_title"] or r["staff_job_title"]
        eff_name = r["staff_name"] or r["display_name"]
        eff_ward: uuid.UUID | None = r["effective_ward_id"]
        wi = ward_info.get(eff_ward) if eff_ward is not None else None
        eff_dept: uuid.UUID | None = wi["department_id"] if wi is not None else None

        if jt_needle:
            titles = [t.lower() for t in (r["user_job_title"], r["staff_job_title"]) if t]
            if not any(jt_needle in t for t in titles):
                continue
        if emp_needle:
            emps = [e for e in (r["user_employee_no"], r["staff_employee_no"]) if e]
            if emp_needle not in emps:
                continue
        if ward_id is not None:
            candidate_wards = set(user_wards.get(r["user_id"], ()))
            if eff_ward is not None:
                candidate_wards.add(eff_ward)
            if ward_id not in candidate_wards:
                continue
        if department_id is not None and eff_dept != department_id:
            continue
        if campus_id is not None:
            campuses: set[uuid.UUID] = set()
            if wi is not None and wi["campus_id"] is not None:
                campuses.add(wi["campus_id"])
            if eff_ward is not None:
                campuses |= ward_sites.get(eff_ward, set())
            if campus_id not in campuses:
                continue

        result.append(
            {
                "user_id": str(r["user_id"]),
                "staff_id": str(r["staff_id"]) if r["staff_id"] else None,
                "role": r["role"],
                "employee_no": eff_emp,
                "name": eff_name,
                "job_title": eff_title,
                "ward_id": str(eff_ward) if eff_ward else None,
                "department_id": str(eff_dept) if eff_dept else None,
                "current_scopes": scopes_by_user.get(r["user_id"], []),
            }
        )
    return result
