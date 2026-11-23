"""Excel staff import endpoints (S03 AC-21 .. AC-24)."""

from __future__ import annotations

import hashlib
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, Response

from nsched_api import audit
from nsched_api.auth import CurrentPrincipal, ManagerReadScope, WriteScope, database
from nsched_api.db import Conn, Database, trusted
from nsched_api.domain.config import load_staff
from nsched_api.domain.rules import ensure_rules_still_valid
from nsched_api.domain.staff_import import MAX_FILE_BYTES, plan_import, template_workbook
from nsched_api.domain.wards import bump_config_version, check_config_version
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.routes.staff import insert_staff, next_code

router = APIRouter(tags=["staff-import"])

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def site_lookup(conn: Conn, ward_id) -> dict[str, str]:
    rows = conn.execute(
        "SELECT s.code, s.name FROM ward_site ws JOIN site s ON s.id = ws.site_id "
        "WHERE ws.ward_id = %s",
        (ward_id,),
    ).fetchall()
    lookup = {r["code"]: r["code"] for r in rows}
    lookup |= {r["name"]: r["code"] for r in rows}
    return lookup


def _read(upload: UploadFile) -> bytes:
    content = upload.file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise ApiError(422, "IMPORT_FILE_TOO_LARGE", "文件太大", "请控制在 2 MB 以内")
    return content


@router.get("/staff-import-template")
def download_template(principal: CurrentPrincipal) -> Response:
    filename = quote("人员导入模板.xlsx")
    return Response(
        template_workbook(),
        media_type=XLSX,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@router.post("/wards/{ward_id}/staff-import/preview")
def preview(
    scope: ManagerReadScope,
    db: Annotated[Database, Depends(database)],
    file: Annotated[UploadFile, File()],
) -> dict[str, Any]:
    """Row-level errors and what would change; writes nothing (AC-22)."""
    content = _read(file)
    with db.tx_for_scope(scope) as conn:
        plan = plan_import(
            content, load_staff(conn, scope.ward_id, True), site_lookup(conn, scope.ward_id)
        )
        version = conn.execute(
            "SELECT config_version FROM ward WHERE id = %s", (scope.ward_id,)
        ).fetchone()
    return plan.summary() | {"config_version": version["config_version"] if version else None}


@router.post("/wards/{ward_id}/staff-import/commit")
def commit(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    file: Annotated[UploadFile, File()],
    expected_version: Annotated[int, Form()],
) -> JSONResponse:
    content = _read(file)

    def operation(conn: Conn) -> tuple[int, Any]:
        check_config_version(conn, scope.ward_id, expected_version)
        plan = plan_import(
            content, load_staff(conn, scope.ward_id, True), site_lookup(conn, scope.ward_id)
        )
        if plan.errors:
            raise ApiError(
                422,
                "IMPORT_HAS_ERRORS",
                "文件中有错误，没有导入任何数据",
                "请按行号修改后重新上传",
                plan.errors,
            )
        # explicit codes first, so automatically assigned codes cannot collide with them
        for parsed in sorted(plan.creates, key=lambda p: p.code is None):
            values = dict(parsed.values)
            values["code"] = parsed.code or next_code(conn, scope.ward_id)
            insert_staff(conn, scope.tenant_id, scope.ward_id, values)
        for parsed, existing, fields in plan.updates:
            assignments = ", ".join(f"{f} = %s" for f in fields)
            conn.execute(
                trusted(
                    f"UPDATE staff SET {assignments}, version = version + 1, "
                    "updated_at = now() WHERE id = %s"
                ),
                [*(parsed.values[f] for f in fields), existing["id"]],
            )
        ensure_rules_still_valid(conn, scope.ward_id)
        version = (
            bump_config_version(conn, scope.ward_id)
            if plan.creates or plan.updates
            else expected_version
        )
        result = {
            "created": len(plan.creates),
            "updated": len(plan.updates),
            "unchanged": plan.unchanged,
            "config_version": version,
        }
        audit.record(
            conn,
            request,
            scope,
            "staff.import",
            "ward",
            str(scope.ward_id),
            result | {"file_sha256": hashlib.sha256(content).hexdigest()},
        )
        return 200, result

    payload = {
        "file_sha256": hashlib.sha256(content).hexdigest(),
        "expected_version": expected_version,
    }
    return run_write(request, scope, key, payload, operation)
