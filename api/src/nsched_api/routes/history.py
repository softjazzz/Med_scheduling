"""History import and pattern hypotheses (S04)."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, Path, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from nsched_api import audit
from nsched_api.auth import ManagerReadScope, WriteScope, database
from nsched_api.db import Conn, Database
from nsched_api.domain.config import engine_shift, engine_staff, load_shift_types, load_staff
from nsched_api.domain.history_import import MAX_FILE_BYTES, plan_history, read_grid
from nsched_api.domain.patterns import detect
from nsched_api.domain.rosters import cells_to_roster, insert_version
from nsched_api.domain.rules import head_entries
from nsched_api.domain.snapshot import Snapshot
from nsched_api.domain.wards import check_config_version
from nsched_api.errors import ApiError
from nsched_api.idempotency import IdempotencyKey, run_write
from nsched_api.ids import uuid7
from nsched_api.jobs import store_input

router = APIRouter(tags=["history"])


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["accepted", "rejected"]
    kind: str = "unknown"


def _read(upload: UploadFile) -> bytes:
    content = upload.file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise ApiError(422, "IMPORT_FILE_TOO_LARGE", "文件太大", "请控制在 5 MB 以内")
    return content


def _mapping(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ApiError(422, "VALIDATION_FAILED", "写法对照格式不正确") from exc
    if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
        raise ApiError(422, "VALIDATION_FAILED", "写法对照格式不正确")
    return {str(k): v for k, v in value.items()}


def _plan(conn: Conn, ward_id, content: bytes, mapping: dict[str, str], blank_as: str | None):
    grid = read_grid(content)
    return plan_history(
        grid,
        load_staff(conn, ward_id, include_archived=True),
        load_shift_types(conn, ward_id, include_archived=True),
        mapping,
        blank_as,
    )


def _overlaps(conn: Conn, ward_id, start: date, end: date) -> list[dict[str, str]]:
    rows = conn.execute(
        "SELECT start_date, end_date FROM schedule_period "
        "WHERE ward_id = %s AND start_date <= %s AND end_date >= %s ORDER BY start_date",
        (ward_id, end, start),
    ).fetchall()
    return [{"start": r["start_date"].isoformat(), "end": r["end_date"].isoformat()} for r in rows]


def _require_past(end: date, timezone: str) -> None:
    """Only completed local calendar days may bypass current scheduling rules."""
    today = datetime.now(ZoneInfo(timezone)).date()
    if end >= today:
        raise ApiError(
            422,
            "IMPORT_NOT_HISTORY",
            "文件含今日或未来日期，不能作为历史班表导入",
            f"按科室时区 {timezone}，历史日期必须早于 {today.isoformat()}；"
            "待执行班表请在工作台保存草案并通过发布校验",
            [{"path": "file", "message": f"文件末日 {end.isoformat()} 尚不是历史日期"}],
        )


@router.post("/wards/{ward_id}/history-import/preview")
def preview(
    scope: ManagerReadScope,
    db: Annotated[Database, Depends(database)],
    file: Annotated[UploadFile, File()],
    mapping: Annotated[str | None, Form()] = None,
    blank_as: Annotated[str | None, Form()] = None,
) -> dict[str, Any]:
    """What an import would do; writes nothing (S04 AC-01)."""
    content = _read(file)
    with db.tx_for_scope(scope) as conn:
        plan = _plan(conn, scope.ward_id, content, _mapping(mapping), blank_as)
        version = conn.execute(
            "SELECT config_version, timezone FROM ward WHERE id = %s", (scope.ward_id,)
        ).fetchone()
        assert version is not None
        _require_past(plan.end, version["timezone"])
        overlaps = _overlaps(conn, scope.ward_id, plan.start, plan.end)
    return plan.summary() | {"overlaps": overlaps, "config_version": version["config_version"]}


def _history_snapshot(conn: Conn, ward_id, start: date, end: date, cells, timezone: str):
    """Dates, shift types and people only: imported history is not checked against rules."""
    shifts: dict[str, dict] = {}
    for s in sorted(
        load_shift_types(conn, ward_id, True), key=lambda s: s["archived_at"] is not None
    ):
        shifts.setdefault(s["code"], s)
    staff = [s for s in load_staff(conn, ward_id, True) if s["code"] in cells]
    ward = conn.execute(
        "SELECT config_version, rule_set_version FROM ward WHERE id = %s", (ward_id,)
    ).fetchone()
    assert ward is not None
    problem = {
        "schema_version": "nsched-problem/v1",
        "horizon": {"start": start.isoformat(), "end": end.isoformat(), "timezone": timezone},
        "shift_types": [engine_shift(s) for s in shifts.values()],
        "staff": [engine_staff(s) for s in staff],
        "rules": [],
    }
    return Snapshot(problem, ward["rule_set_version"], ward["config_version"], 0)


@router.post("/wards/{ward_id}/history-import/commit", status_code=201)
def commit(
    request: Request,
    scope: WriteScope,
    key: IdempotencyKey,
    file: Annotated[UploadFile, File()],
    expected_version: Annotated[int, Form()],
    mapping: Annotated[str | None, Form()] = None,
    blank_as: Annotated[str | None, Form()] = None,
) -> JSONResponse:
    """Store the history as imported, published monthly periods (S04 AC-02)."""
    content = _read(file)
    spellings = _mapping(mapping)

    def operation(conn: Conn) -> tuple[int, Any]:
        check_config_version(conn, scope.ward_id, expected_version)
        plan = _plan(conn, scope.ward_id, content, spellings, blank_as)
        ward = conn.execute("SELECT timezone FROM ward WHERE id = %s", (scope.ward_id,)).fetchone()
        assert ward is not None
        _require_past(plan.end, ward["timezone"])
        if plan.unknown:
            raise ApiError(
                422,
                "IMPORT_UNKNOWN_VALUES",
                "有不认识的班次写法，请指定对应的班种",
                "在预览中为每种写法选择班种后再提交",
                [{"path": "mapping", "message": f"{v}（{n} 处）"} for v, n in plan.unknown.items()],
            )
        if not plan.cells:
            raise ApiError(422, "IMPORT_EMPTY", "文件中没有能匹配到的人员")
        if overlaps := _overlaps(conn, scope.ward_id, plan.start, plan.end):
            raise ApiError(
                409,
                "PERIOD_OVERLAP",
                "与已有周期重叠",
                "、".join(f"{o['start']} 至 {o['end']}" for o in overlaps),
            )
        index = {d: i for i, d in enumerate(plan.days)}
        created = []
        for start, end in plan.months():
            month_cells = {
                code: row[index[start] : index[end] + 1] for code, row in plan.cells.items()
            }
            period_id = uuid7()
            conn.execute(
                "INSERT INTO schedule_period "
                "(id, tenant_id, ward_id, start_date, end_date, origin) "
                "VALUES (%s, %s, %s, %s, %s, 'imported')",
                (period_id, scope.tenant_id, scope.ward_id, start, end),
            )
            snap = _history_snapshot(conn, scope.ward_id, start, end, month_cells, ward["timezone"])
            input_row = store_input(
                conn,
                tenant_id=scope.tenant_id,
                ward_id=scope.ward_id,
                period_id=period_id,
                snap=snap,
                detail="历史数据中的人员或班种无法识别",
            )
            insert_version(
                conn,
                tenant_id=scope.tenant_id,
                ward_id=scope.ward_id,
                period_id=period_id,
                source="import",
                cells=month_cells,
                input_row=input_row,
                hard_violations=0,
                created_by=scope.principal.user_id,
                note="历史导入（未按规则校验）",
            )
            conn.execute(
                "UPDATE schedule_period SET roster_version = 1, published_version = 1 "
                "WHERE id = %s",
                (period_id,),
            )
            conn.execute(
                """
                INSERT INTO roster_publication (id, tenant_id, ward_id, period_id, version, kind,
                    notify, note, published_by)
                VALUES (%s, %s, %s, %s, 1, 'import', '{}', %s, %s)
                """,
                (
                    uuid7(),
                    scope.tenant_id,
                    scope.ward_id,
                    period_id,
                    "历史导入",
                    scope.principal.user_id,
                ),
            )
            created.append(
                {"id": str(period_id), "start": start.isoformat(), "end": end.isoformat()}
            )
        audit.record(
            conn,
            request,
            scope,
            "history.import",
            "ward",
            str(scope.ward_id),
            {
                "start": plan.start.isoformat(),
                "end": plan.end.isoformat(),
                "people": len(plan.cells),
                "skipped": len(plan.skipped),
                "file_sha256": hashlib.sha256(content).hexdigest(),
            },
        )
        return 201, {"periods": created, "people": len(plan.cells), "skipped": plan.skipped}

    payload = {
        "file_sha256": hashlib.sha256(content).hexdigest(),
        "expected_version": expected_version,
        "mapping": spellings,
        "blank_as": blank_as,
    }
    return run_write(request, scope, key, payload, operation)


# -- patterns ---------------------------------------------------------------------------


@router.get("/wards/{ward_id}/patterns")
def patterns(
    scope: ManagerReadScope,
    db: Annotated[Database, Depends(database)],
    first: Annotated[date | None, Query(alias="from")] = None,
    last: Annotated[date | None, Query(alias="to")] = None,
) -> dict[str, Any]:
    """Rule hypotheses with evidence from the imported history (S04 AC-05, AC-07, S04-Q9).

    Rosters the system generated reflect the current rules; using them as evidence for
    new rules would be circular, so only imported history counts."""
    with db.tx_for_scope(scope) as conn:
        rows = conn.execute(
            """
            SELECT p.start_date, v.cells FROM schedule_period p
            JOIN roster_version v ON v.period_id = p.id
                 AND v.version = coalesce(p.published_version, p.roster_version)
            WHERE p.ward_id = %s AND p.origin = 'imported' ORDER BY p.start_date
            """,
            (scope.ward_id,),
        ).fetchall()
        shift_rows = load_shift_types(conn, scope.ward_id, True)
        active_shifts = {s["code"] for s in shift_rows if s["archived_at"] is None}
        active_staff = {s["code"] for s in load_staff(conn, scope.ward_id)}
        _version, entries = head_entries(conn, scope.ward_id)
        decided = {
            r["hypothesis_key"]
            for r in conn.execute(
                "SELECT hypothesis_key FROM pattern_decision WHERE ward_id = %s", (scope.ward_id,)
            ).fetchall()
        }
    cells: dict = {}
    for row in rows:
        for (staff, day), code in cells_to_roster(row["cells"], row["start_date"]).items():
            if (first is None or day >= first) and (last is None or day <= last):
                cells[(staff, day)] = code
    shifts: dict[str, dict] = {}
    for s in sorted(shift_rows, key=lambda s: s["archived_at"] is not None):
        shifts.setdefault(s["code"], s)
    found = detect(cells, list(shifts.values()), [e.rule for e in entries])

    def usable(h) -> bool:
        people = {h.evidence.get("staff"), h.evidence.get("other")} - {None}
        codes = {h.evidence.get("shift"), h.evidence.get("next")} - {None}
        return people <= active_staff and codes <= active_shifts

    shown = [h.as_json() for h in found if h.key not in decided and usable(h)]
    days = sorted({d for _s, d in cells})
    return {
        "start": days[0].isoformat() if days else None,
        "end": days[-1].isoformat() if days else None,
        "hypotheses": shown,
        "decided": len(decided),
    }


@router.post("/wards/{ward_id}/patterns/{key}/decision")
def decide(
    request: Request,
    scope: WriteScope,
    idem: IdempotencyKey,
    key: Annotated[str, Path(pattern=r"^[0-9a-f]{16}$")],
    body: Decision,
) -> JSONResponse:
    """Remember an accepted or rejected hypothesis so it is not raised again (AC-07)."""

    def operation(conn: Conn) -> tuple[int, Any]:
        conn.execute(
            """
            INSERT INTO pattern_decision (tenant_id, ward_id, hypothesis_key, kind, decision,
                                          decided_by)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (ward_id, hypothesis_key) DO UPDATE
                SET decision = EXCLUDED.decision, decided_by = EXCLUDED.decided_by,
                    decided_at = now()
            """,
            (
                scope.tenant_id,
                scope.ward_id,
                key,
                body.kind,
                body.decision,
                scope.principal.user_id,
            ),
        )
        audit.record(
            conn, request, scope, f"pattern.{body.decision}", "pattern", key, {"kind": body.kind}
        )
        return 200, {"key": key, "decision": body.decision}

    return run_write(request, scope, idem, body.model_dump(mode="json"), operation)
