"""Ledgers, ward settings and multi-period statistics (S14 AC-07 .. AC-10)."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from nsched_api import audit
from nsched_api.auth import ReadScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.config import load_staff
from nsched_api.domain.ledgers import definitions
from nsched_api.domain.rules import head_entries
from nsched_api.domain.statistics import export_statistics, statistics
from nsched_api.domain.wards import bump_config_version, check_config_version
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write

router = APIRouter(tags=["ledgers"])

Key = Annotated[str, Path(min_length=1, max_length=64)]


class Opening(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int  # ward configuration version (S14-Q5)
    as_of: date
    counts: dict[str, int] = Field(max_length=1000)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int
    ledger_window: Literal["year", "rolling_12m"]


@router.get("/wards/{ward_id}/ledgers")
def get_ledgers(scope: ReadScope, db: Annotated[Database, Depends(database)]) -> dict[str, Any]:
    with db.tx_for_scope(scope) as conn:
        ward = conn.execute(
            "SELECT ledger_window FROM ward WHERE id = %s", (scope.ward_id,)
        ).fetchone()
        _version, entries = head_entries(conn, scope.ward_id)
        defs, _conflicts = definitions(e.rule for e in entries)
        rows = conn.execute(
            "SELECT ledger_key, staff_code, count, as_of FROM ledger_opening WHERE ward_id = %s "
            "ORDER BY ledger_key, staff_code",
            (scope.ward_id,),
        ).fetchall()
    assert ward is not None
    openings: dict[str, dict[str, Any]] = {}
    for r in rows:
        o = openings.setdefault(r["ledger_key"], {"as_of": r["as_of"].isoformat(), "counts": {}})
        o["counts"][r["staff_code"]] = r["count"]
    keys = sorted(set(defs) | set(openings))
    return {
        "window": ward["ledger_window"],
        "keys": [
            {
                "key": k,
                "rules": list(defs[k].labels) if k in defs else [],
                "in_rules": k in defs,
                "opening": openings.get(k),
            }
            for k in keys
        ],
    }


@router.put("/wards/{ward_id}/ledgers/{key}/opening")
def put_opening(
    request: Request, scope: WriteScope, key_header: IdempotencyKey, key: Key, body: Opening
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        check_config_version(conn, scope.ward_id, body.expected_version)
        known = {s["code"] for s in load_staff(conn, scope.ward_id, include_archived=True)}
        errors = [
            {"path": f"counts.{code}", "message": "科室没有这名人员"}
            for code in sorted(set(body.counts) - known)
        ] + [
            {"path": f"counts.{code}", "message": "次数不能为负"}
            for code, n in sorted(body.counts.items())
            if n < 0
        ]
        if errors:
            raise ApiError(422, "VALIDATION_FAILED", "期初值不符合要求", "请检查标出的人员", errors)
        conn.execute(
            "DELETE FROM ledger_opening WHERE ward_id = %s AND ledger_key = %s",
            (scope.ward_id, key),
        )
        for code, n in sorted(body.counts.items()):
            conn.execute(
                "INSERT INTO ledger_opening "
                "(tenant_id, ward_id, ledger_key, staff_code, count, as_of) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (scope.tenant_id, scope.ward_id, key, code, n, body.as_of),
            )
        version = bump_config_version(conn, scope.ward_id)
        audit.record(
            conn,
            request,
            scope,
            "ledger.opening",
            "ledger",
            key,
            {"as_of": body.as_of.isoformat(), "people": len(body.counts)},
        )
        return 200, {"key": key, "config_version": version}

    return run_write(request, scope, key_header, body.model_dump(mode="json"), operation)


@router.patch("/wards/{ward_id}/settings")
def patch_settings(
    request: Request, scope: WriteScope, key: IdempotencyKey, body: Settings
) -> JSONResponse:
    def operation(conn: Conn) -> tuple[int, Any]:
        check_config_version(conn, scope.ward_id, body.expected_version)
        conn.execute(
            "UPDATE ward SET ledger_window = %s WHERE id = %s",
            (body.ledger_window, scope.ward_id),
        )
        version = bump_config_version(conn, scope.ward_id)
        audit.record(
            conn,
            request,
            scope,
            "ward.settings",
            "ward",
            str(scope.ward_id),
            {"ledger_window": body.ledger_window},
        )
        return 200, {"ledger_window": body.ledger_window, "config_version": version}

    return run_write(request, scope, key, body.model_dump(mode="json"), operation)


def _range(first: date, last: date) -> None:
    if last < first or (last - first).days > 366 * 2:
        raise ApiError(
            422, "RANGE_INVALID", "日期范围不正确", "结束日期不能早于开始日期，范围不超过两年"
        )


@router.get("/wards/{ward_id}/statistics")
def get_statistics(
    scope: ReadScope,
    db: Annotated[Database, Depends(database)],
    first: Annotated[date, Query(alias="from")],
    last: Annotated[date, Query(alias="to")],
) -> dict[str, Any]:
    _range(first, last)
    with db.tx_for_scope(scope) as conn:
        return statistics(conn, scope.ward_id, first, last, nurse_view=scope.principal.is_nurse)


@router.get("/wards/{ward_id}/statistics.xlsx")
def export(
    request: Request,
    scope: ReadScope,
    db: Annotated[Database, Depends(database)],
    first: Annotated[date, Query(alias="from")],
    last: Annotated[date, Query(alias="to")],
) -> Response:
    _range(first, last)
    nurse_view = scope.principal.is_nurse
    with db.tx_for_scope(scope) as conn:
        stats = statistics(conn, scope.ward_id, first, last, nurse_view=nurse_view)
        names = {s["code"]: s["name"] for s in load_staff(conn, scope.ward_id, True)}
        ward = conn.execute("SELECT name FROM ward WHERE id = %s", (scope.ward_id,)).fetchone()
        assert ward is not None
        content = export_statistics(stats, names, ward["name"], nurse_view=nurse_view)
        # S21G: audited in the same transaction, only once the workbook is built.
        audit.record(
            conn,
            request,
            scope,
            "statistics.export",
            "ward",
            str(scope.ward_id),
            {"from": first.isoformat(), "to": last.isoformat()},
        )
    filename = quote(f"{ward['name']}-统计-{first}-{last}.xlsx")
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + filename},
    )
