"""What the assistant is told at the start of each turn (S05-Q2, AC-16).

The bridge injects this text before every model turn; the business service
sends a fresh copy with every prompt and wake-up, so it is never stale when a
turn starts. Codes only (AC-13).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from nsched_api.db import Conn
from nsched_api.domain.config import load_shift_types, load_staff
from nsched_api.domain.proposals import STATUS_TEXT, model_view
from nsched_api.domain.pseudonym import ENVELOPE, Pseudonymizer
from nsched_api.domain.rules import head_entries

CONTEXT_SCHEMA = "nsched-context/v1"
WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


def build(conn: Conn, ward_id: uuid.UUID, ai_session_id: uuid.UUID, pseudo: Pseudonymizer) -> str:
    shifts = load_shift_types(conn, ward_id)
    staff_count = len(load_staff(conn, ward_id))
    version, _entries = head_entries(conn, ward_id)
    rows = conn.execute(
        """
        SELECT * FROM proposal
        WHERE ai_session_id = %s
          AND (status = 'pending' OR decided_at > now() - interval '24 hours')
        ORDER BY created_at
        """,
        (ai_session_id,),
    ).fetchall()
    pending = [r for r in rows if r["status"] == "pending"]
    decided = [r for r in rows if r["status"] != "pending"]
    tz = conn.execute("SELECT timezone FROM ward WHERE id = %s", (ward_id,)).fetchone()
    today = datetime.now(ZoneInfo(tz["timezone"] if tz else "Asia/Shanghai")).date()
    lines = [
        f"<{CONTEXT_SCHEMA}>",
        f"今天：{today.isoformat()}（{WEEKDAYS[today.weekday()]}）",
        "科室班种：" + "、".join(f"{s['code']} {s['display_name']}" for s in shifts),
        f"在册人数：{staff_count}；当前规则集第 {version} 版",
    ]
    lines.append("本对话待护士长确认的提议：" + ("无" if not pending else ""))
    lines += [_line(r, pseudo) for r in pending]
    lines.append("最近 24 小时内状态有变化的提议：" + ("无" if not decided else ""))
    lines += [_line(r, pseudo) for r in decided]
    lines.append(f"</{CONTEXT_SCHEMA}>")
    return "\n".join(lines)


def _line(row: dict[str, Any], pseudo: Pseudonymizer) -> str:
    v = model_view(row, pseudo)
    extra = f"；理由：{v['decision_reason']}" if v["decision_reason"] else ""
    version = f"；规则集第 {v['result_version']} 版" if v["result_version"] else ""
    return f"- {v['proposal_id']} {v['status_text']}：{v['readback']}{extra}{version}"


def envelope(row: dict[str, Any], pseudo: Pseudonymizer) -> str:
    """Wake-up message for a proposal decision (AC-19)."""
    v = model_view(row, pseudo)
    body = [f"提议「{v['readback']}」{STATUS_TEXT[row['status']]}。"]
    if v["decision_reason"]:
        body.append(f"理由：{v['decision_reason']}")
    if v["result_version"]:
        body.append(f"规则集已更新到第 {v['result_version']} 版。")
    if row["status"] == "stale":
        body.append("请根据当前规则重新整理，必要时再提议。")
    return (
        f'<{ENVELOPE} type="proposal.status" proposal_id="{v["proposal_id"]}" '
        f'status="{row["status"]}">\n' + "\n".join(body) + f"\n</{ENVELOPE}>"
    )
