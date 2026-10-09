"""Publishing rosters (PRD F5; S10 AC-01 .. AC-04).

A publication makes one roster version the one nurses follow. It is only allowed
with zero hard violations under the current rules (S10-Q1), is append-only, and
records which cells changed since the previous publication and whom to notify
(S10-Q7). Published cells are hard-fixed afterwards (constitution 2.4).
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from fastapi import Request
from nsched_engine.solve import diff
from psycopg.types.json import Jsonb

from nsched_api import audit
from nsched_api.auth import WardScope
from nsched_api.db import Conn
from nsched_api.domain.rosters import cells_to_roster, load_version, move_head, period_dates
from nsched_api.domain.snapshot import build
from nsched_api.domain.workbench import validation
from nsched_api.errors import ApiError
from nsched_api.ids import uuid7

KIND_BY_SOURCE = {"repair": "repair", "swap": "swap"}


def changes_between(
    start: date, before: dict[str, list[str]], after: dict[str, list[str]]
) -> list[dict[str, Any]]:
    result = diff(cells_to_roster(before, start), cells_to_roster(after, start))
    return [
        {"staff": c.staff_id, "date": c.date.isoformat(), "before": c.before, "after": c.after}
        for c in result.changes
    ]


def check_publishable(conn: Conn, ward_id: uuid.UUID, period: dict[str, Any], cells) -> None:
    """Zero hard violations under the current rules, configuration and requests."""
    from nsched_api.jobs import validated  # local import: jobs imports this module's peers

    problem = validated(build(conn, ward_id, period), "请先修正配置")
    checked = validation(problem, cells_to_roster(cells, period["start_date"]))
    if checked["hard_violations"]:
        raise ApiError(
            422,
            "PUBLISH_BLOCKED",
            "班表还有违反必须遵守的规则的地方，不能发布",
            f"共 {checked['hard_violations']} 处违规，请修正后再发布",
            [
                {
                    "path": "cells",
                    "rule_id": v["rule_id"],
                    "label": v["label"],
                    "staff": v["staff"],
                    "dates": v["dates"],
                    "message": f"{v['label']}：{v['staff'] or '全科'} {'、'.join(v['dates'])}",
                }
                for v in checked["violations"][:100]
            ],
        )


def publish(
    conn: Conn,
    request: Request,
    scope: WardScope,
    period: dict[str, Any],
    version: int,
    expected_head: int,
    note: str | None,
) -> dict[str, Any]:
    """Publish ``version`` (moving the current version to it if needed). Period row locked."""
    if period["roster_version"] != expected_head:
        raise ApiError(
            409,
            "VERSION_CONFLICT",
            "当前班表已被修改，请刷新后重试",
            current_version=period["roster_version"],
        )
    if period["published_version"] == version:
        raise ApiError(409, "ALREADY_PUBLISHED", "这个版本已经发布")
    row = load_version(conn, period["id"], version)
    check_publishable(conn, scope.ward_id, period, row["cells"])
    if version != period["roster_version"]:
        assert move_head(conn, period["id"], period["roster_version"], version)
    previous = period["published_version"]
    if previous is None:
        changes: list[dict[str, Any]] = []
        notify = sorted(row["cells"])
        kind = "publish"
    else:
        before = load_version(conn, period["id"], previous)["cells"]
        changes = changes_between(period["start_date"], before, row["cells"])
        notify = sorted({c["staff"] for c in changes})
        kind = KIND_BY_SOURCE.get(row["source"], "change")
    conn.execute(
        """
        INSERT INTO roster_publication (id, tenant_id, ward_id, period_id, version, kind,
            previous_version, changes, notify, note, published_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            uuid7(),
            scope.tenant_id,
            scope.ward_id,
            period["id"],
            version,
            kind,
            previous,
            Jsonb(changes),
            notify,
            note,
            scope.principal.user_id,
        ),
    )
    conn.execute(
        "UPDATE schedule_period SET published_version = %s WHERE id = %s", (version, period["id"])
    )
    audit.record(
        conn,
        request,
        scope,
        "roster.publish",
        "roster_version",
        f"{period['id']}:{version}",
        {"kind": kind, "changed_cells": len(changes), "notify": len(notify)},
    )
    return {
        "published_version": version,
        "kind": kind,
        "notify": notify,
        "changed_cells": len(changes),
        "changes": changes[:500],
    }


def unlocked_cells(
    period: dict[str, Any], published: dict[str, list[str]], cells: dict[str, list[str]]
) -> list[tuple[str, int, str]]:
    """Published cells a manual version changes: (staff, day index, published code)."""
    out = []
    for staff, row in sorted(published.items()):
        new = cells.get(staff)
        for i, code in enumerate(row):
            if new is not None and i < len(new) and new[i] != code:
                out.append((staff, i, code))
    return out


def unlock_errors(period: dict[str, Any], unlocked: list[tuple[str, int, str]]) -> list[dict]:
    dates = period_dates(period["start_date"], period["end_date"])
    return [
        {
            "path": f"cells.{staff}[{i}]",
            "message": f"{staff} {dates[i].isoformat()} 已发布为 {code}",
        }
        for staff, i, code in unlocked[:200]
    ]
