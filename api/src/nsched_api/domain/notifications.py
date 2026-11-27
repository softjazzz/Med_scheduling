"""BCC per-recipient private in-app notifications (S35 AC-05).

Every notification row is constructed strictly for a single recipient and never
contains third-party staff names, codes, shifts, or sensitive pregnancy/medical reasons.
Because ``app_user`` has no RLS, recipient user resolution MUST explicitly filter by ``tenant_id``.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from psycopg.types.json import Jsonb

from nsched_api.db import Conn
from nsched_api.ids import uuid7

NOTIFICATION_COLUMNS = (
    "id, ward_id, recipient_user_id, recipient_staff_id, event_type, "
    "ref_type, ref_id, title, body, payload, read_at, created_at"
)


def notification_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "ward_id": str(row["ward_id"]),
        "recipient_staff_id": (
            str(row["recipient_staff_id"]) if row.get("recipient_staff_id") else None
        ),
        "event_type": row["event_type"],
        "ref_type": row["ref_type"],
        "ref_id": row["ref_id"],
        "title": row["title"],
        "body": row["body"],
        "payload": dict(row["payload"] or {}),
        "read_at": row["read_at"].isoformat() if row.get("read_at") else None,
        "created_at": row["created_at"].isoformat(),
    }


def dispatch_bcc_notifications(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    recipients: Sequence[Mapping[str, Any]],
    event_type: str,
    ref_type: str,
    ref_id: str,
    created_by: uuid.UUID,
) -> dict[str, int]:
    """Insert one independent BCC row per bound recipient staff member."""
    if not recipients:
        return {"sent_count": 0, "skipped_unbound_count": 0}

    staff_ids = sorted({r["recipient_staff_id"] for r in recipients})
    # app_user has no RLS: explicitly filter by tenant_id = %s
    user_rows = conn.execute(
        "SELECT id, staff_id FROM app_user WHERE tenant_id = %s AND active AND staff_id = ANY(%s)",
        (tenant_id, staff_ids),
    ).fetchall()
    user_by_staff: dict[uuid.UUID, uuid.UUID] = {
        row["staff_id"]: row["id"] for row in user_rows if row["staff_id"] is not None
    }

    sent_count = 0
    skipped_unbound_count = 0
    for item in recipients:
        sid: uuid.UUID = item["recipient_staff_id"]
        uid = user_by_staff.get(sid)
        if uid is None:
            skipped_unbound_count += 1
            continue
        conn.execute(
            """
            INSERT INTO bcc_notification
                (id, tenant_id, ward_id, recipient_user_id, recipient_staff_id,
                 event_type, ref_type, ref_id, title, body, payload, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                uuid7(),
                tenant_id,
                ward_id,
                uid,
                sid,
                event_type,
                ref_type,
                ref_id,
                str(item["title"]),
                str(item["body"]),
                Jsonb(dict(item.get("payload") or {})),
                created_by,
            ),
        )
        sent_count += 1

    return {"sent_count": sent_count, "skipped_unbound_count": skipped_unbound_count}


def dispatch_roster_published_bcc(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    period: Mapping[str, Any],
    version: int,
    notify_codes: Sequence[str],
    changes: Sequence[Mapping[str, Any]],
    created_by: uuid.UUID,
) -> dict[str, int]:
    """Generate per-recipient masked publication notifications (only own shifts/dates)."""
    if not notify_codes:
        return {"sent_count": 0, "skipped_unbound_count": 0}

    staff_rows = conn.execute(
        "SELECT id, code FROM staff WHERE ward_id = %s AND archived_at IS NULL AND code = ANY(%s)",
        (ward_id, list(notify_codes)),
    ).fetchall()
    changes_by_code: dict[str, list[dict[str, str]]] = {}
    for ch in changes:
        code = str(ch["staff"])
        changes_by_code.setdefault(code, []).append(
            {
                "date": str(ch["date"]),
                "shift_code": str(ch.get("after") or ""),
                "slot": str(ch.get("slot") or "primary"),
            }
        )

    p_label = f"{period['start_date'].isoformat()} 至 {period['end_date'].isoformat()}"
    recipients: list[dict[str, Any]] = []
    for st in staff_rows:
        own_changes = changes_by_code.get(st["code"], [])
        if own_changes:
            summary = "、".join(f"{c['date']}({c['shift_code'] or '空'})" for c in own_changes[:5])
            body = f"您 {p_label} 周期的班表已更新生效（v{version}）：{summary}"
        else:
            body = f"您 {p_label} 周期的排班已发布（v{version}），请前往班表查看本人班次。"
        recipients.append(
            {
                "recipient_staff_id": st["id"],
                "title": f"排班发布通知（{p_label}）",
                "body": body,
                "payload": {
                    "period_id": str(period["id"]),
                    "version": version,
                    "own_changes": own_changes[:20],
                },
            }
        )

    return dispatch_bcc_notifications(
        conn,
        tenant_id=tenant_id,
        ward_id=ward_id,
        recipients=recipients,
        event_type="roster_published",
        ref_type="period",
        ref_id=f"{period['id']}:{version}",
        created_by=created_by,
    )


def dispatch_change_request_bcc(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    req_row: Mapping[str, Any],
    decision: Literal["approved", "rejected"],
    created_by: uuid.UUID,
) -> dict[str, int]:
    """Send per-recipient BCC for change request approval or rejection."""
    event_type = "change_request_approved" if decision == "approved" else "change_request_rejected"
    status_zh = "已通过" if decision == "approved" else "已驳回"
    day_str = (
        req_row["target_date"].isoformat()
        if hasattr(req_row["target_date"], "isoformat")
        else str(req_row["target_date"])
    )
    req_id = str(req_row["id"])
    note_part = f"（备注：{req_row['decision_note']}）" if req_row.get("decision_note") else ""

    recipients: list[dict[str, Any]] = [
        {
            "recipient_staff_id": req_row["requester_staff_id"],
            "title": f"班表变更申请{status_zh}",
            "body": f"您提交的 {day_str} 班表变更申请{status_zh}{note_part}。",
            "payload": {
                "request_id": req_id,
                "request_type": req_row["request_type"],
                "target_date": day_str,
                "decision": decision,
                "applied_roster_version": req_row.get("applied_roster_version"),
            },
        }
    ]
    if decision == "approved" and req_row.get("target_staff_id") is not None:
        recipients.append(
            {
                "recipient_staff_id": req_row["target_staff_id"],
                "title": "换班/调班生效通知",
                "body": f"涉及您 {day_str} 的调班申请已审批生效，请查看本人最新班表。",
                "payload": {
                    "request_id": req_id,
                    "request_type": req_row["request_type"],
                    "target_date": day_str,
                    "decision": decision,
                    "applied_roster_version": req_row.get("applied_roster_version"),
                },
            }
        )

    return dispatch_bcc_notifications(
        conn,
        tenant_id=tenant_id,
        ward_id=ward_id,
        recipients=recipients,
        event_type=event_type,
        ref_type="schedule_change_request",
        ref_id=req_id,
        created_by=created_by,
    )


def dispatch_open_shift_bcc(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    ward_id: uuid.UUID,
    os_row: Mapping[str, Any],
    event_type: Literal["open_shift_approved", "open_shift_closed"],
    created_by: uuid.UUID,
) -> dict[str, int]:
    """Send personal BCC to the claiming nurse when an open shift is approved or closed."""
    claimant_id = os_row.get("claimed_by_staff_id")
    if claimant_id is None:
        return {"sent_count": 0, "skipped_unbound_count": 0}
    day_str = (
        os_row["work_date"].isoformat()
        if hasattr(os_row["work_date"], "isoformat")
        else str(os_row["work_date"])
    )
    os_id = str(os_row["id"])
    title = "开放班认领已生效" if event_type == "open_shift_approved" else "开放班已关闭"
    body = (
        f"您认领的 {day_str} {os_row['shift_code']} 开放班已审批通过并写入班表。"
        if event_type == "open_shift_approved"
        else f"您关注的 {day_str} {os_row['shift_code']} 开放班已关闭。"
    )
    return dispatch_bcc_notifications(
        conn,
        tenant_id=tenant_id,
        ward_id=ward_id,
        recipients=[
            {
                "recipient_staff_id": claimant_id,
                "title": title,
                "body": body,
                "payload": {
                    "open_shift_id": os_id,
                    "work_date": day_str,
                    "shift_code": os_row["shift_code"],
                    "slot": os_row["slot"],
                    "applied_roster_version": os_row.get("applied_roster_version"),
                },
            }
        ],
        event_type=event_type,
        ref_type="open_shift",
        ref_id=os_id,
        created_by=created_by,
    )


def dispatch_oncall_bcc(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    recipients: Sequence[Mapping[str, Any]],
    event_type: Literal[
        "oncall_published", "oncall_called", "oncall_arrived", "oncall_handed_over"
    ],
    ref_type: str,
    ref_id: str,
    created_by: uuid.UUID,
) -> dict[str, int]:
    """Send per-recipient BCC for tiered on-call publish / call / arrive / handover.

    Each recipient item carries ``recipient_staff_id``, ``staff_ward_id``, ``title``,
    ``body``, and optional ``payload``. Using each nurse's own ``staff_ward_id``
    satisfies both the composite staff FK and downward-expanded RLS write policies.
    """
    if not recipients:
        return {"sent_count": 0, "skipped_unbound_count": 0}

    staff_ids = sorted({r["recipient_staff_id"] for r in recipients})
    user_rows = conn.execute(
        "SELECT id, staff_id FROM app_user WHERE tenant_id = %s AND active AND staff_id = ANY(%s)",
        (tenant_id, staff_ids),
    ).fetchall()
    user_by_staff: dict[uuid.UUID, uuid.UUID] = {
        row["staff_id"]: row["id"] for row in user_rows if row["staff_id"] is not None
    }

    sent_count = 0
    skipped_unbound_count = 0
    for item in recipients:
        sid: uuid.UUID = item["recipient_staff_id"]
        uid = user_by_staff.get(sid)
        if uid is None:
            skipped_unbound_count += 1
            continue
        conn.execute(
            """
            INSERT INTO bcc_notification
                (id, tenant_id, ward_id, recipient_user_id, recipient_staff_id,
                 event_type, ref_type, ref_id, title, body, payload, created_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                uuid7(),
                tenant_id,
                item["staff_ward_id"],
                uid,
                sid,
                event_type,
                ref_type,
                ref_id,
                str(item["title"]),
                str(item["body"]),
                Jsonb(dict(item.get("payload") or {})),
                created_by,
            ),
        )
        sent_count += 1

    return {"sent_count": sent_count, "skipped_unbound_count": skipped_unbound_count}
