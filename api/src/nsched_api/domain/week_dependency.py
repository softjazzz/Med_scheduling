"""Week-1 dependency fingerprinting, resolution, and stale evaluation (S33 T2/T3/T4)."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from nsched_api.db import Conn
from nsched_api.errors import ApiError


@dataclass(frozen=True)
class WeekDependencySnapshot:
    period_id: uuid.UUID
    version: int
    published_version: int | None
    fingerprint: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "period_id": str(self.period_id),
            "version": int(self.version),
            "published_version": (
                int(self.published_version) if self.published_version is not None else None
            ),
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any] | None) -> WeekDependencySnapshot | None:
        if not raw or not raw.get("period_id") or raw.get("version") is None:
            return None
        pub_raw = raw.get("published_version")
        return cls(
            period_id=uuid.UUID(str(raw["period_id"])),
            version=int(raw["version"]),
            published_version=int(pub_raw) if pub_raw is not None else None,
            fingerprint=str(raw.get("fingerprint") or ""),
        )


@dataclass(frozen=True)
class WeekDependencyCheck:
    stale: bool
    depends_on_period_id: uuid.UUID | None = None
    expected_week1_version: int | None = None
    current_week1_version: int | None = None
    reason: str | None = None

    def to_details(self) -> dict[str, Any]:
        return {
            "week1_period_id": (
                str(self.depends_on_period_id) if self.depends_on_period_id is not None else None
            ),
            "expected_week1_version": self.expected_week1_version,
            "current_week1_version": self.current_week1_version,
        }


def _normalize_assignment_for_fp(item: Mapping[str, Any]) -> dict[str, Any]:
    scope = item.get("service_scope")
    scope_out = (
        {"level": str(scope.get("level") or ""), "id": str(scope.get("id") or "")}
        if isinstance(scope, Mapping)
        else None
    )
    segs_out = [
        {
            "start": str(s.get("start") or ""),
            "end": str(s.get("end") or ""),
            "day_offset": int(s.get("day_offset") or 0),
        }
        for s in (item.get("segments") or ())
        if isinstance(s, Mapping)
    ]
    return {
        "staff": str(item.get("staff") or ""),
        "date": str(item.get("date") or ""),
        "slot": str(item.get("slot") or "primary"),
        "shift_code": str(item.get("shift_code") or ""),
        "shift_version": item.get("shift_version"),
        "service_scope": scope_out,
        "segments": segs_out,
        "paid_minutes": int(item.get("paid_minutes") or 0),
        "is_external_support": bool(item.get("is_external_support")),
        "home_ward_id": (
            str(item["home_ward_id"]) if item.get("home_ward_id") is not None else None
        ),
    }


def roster_content_fingerprint(
    cells: Mapping[str, list[str]],
    assignments: Sequence[Mapping[str, Any]] | None,
) -> str:
    """Deterministic SHA-256 hex digest of roster cells and normalized assignments."""
    norm_cells = {str(k): [str(c) for c in v] for k, v in sorted(cells.items())}
    norm_assignments: list[dict[str, Any]] | None = None
    if assignments is not None:
        norm_assignments = sorted(
            (_normalize_assignment_for_fp(a) for a in assignments),
            key=lambda x: (
                x["staff"],
                x["date"],
                x["slot"],
                x["shift_code"],
                bool(x["is_external_support"]),
                str(x["home_ward_id"] or ""),
            ),
        )
    payload = json.dumps(
        {"cells": norm_cells, "assignments": norm_assignments},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def resolve_prev_week_dependency(
    conn: Conn,
    ward_id: uuid.UUID,
    period: Mapping[str, Any],
) -> WeekDependencySnapshot | None:
    """Find the immediately preceding 7-day period in the same ward and snapshot its authority."""
    prev = conn.execute(
        """
        SELECT id, roster_version, published_version
          FROM schedule_period
         WHERE ward_id = %s
           AND end_date = %s
           AND (end_date - start_date) = 6
        """,
        (ward_id, period["start_date"] - timedelta(days=1)),
    ).fetchone()
    if prev is None:
        return None
    pub = prev["published_version"]
    auth_ver = int(pub) if pub is not None else int(prev["roster_version"] or 0)
    if auth_ver <= 0:
        return None
    rv = conn.execute(
        "SELECT cells, assignments FROM roster_version WHERE period_id = %s AND version = %s",
        (prev["id"], auth_ver),
    ).fetchone()
    if rv is None:
        return None
    fp = roster_content_fingerprint(rv["cells"] or {}, rv["assignments"])
    return WeekDependencySnapshot(
        period_id=prev["id"],
        version=auth_ver,
        published_version=int(pub) if pub is not None else None,
        fingerprint=fp,
    )


def evaluate_week1_dependency(
    conn: Conn,
    ward_id: uuid.UUID,
    version_row: Mapping[str, Any],
    approval_row: Mapping[str, Any] | None = None,
) -> WeekDependencyCheck:
    """Evaluate whether a week2 roster version's week1 dependency is stale."""
    dep_pid = version_row.get("depends_on_period_id")
    if dep_pid is None:
        return WeekDependencyCheck(stale=False)

    w1 = conn.execute(
        """
        SELECT id, roster_version, published_version
          FROM schedule_period
         WHERE id = %s AND ward_id = %s
        """,
        (dep_pid, ward_id),
    ).fetchone()
    if w1 is None:
        return WeekDependencyCheck(stale=False)

    dep_ver_raw = version_row.get("depends_on_version")
    dep_pub_raw = version_row.get("depends_on_published_version")
    expected_ver = (
        int(dep_pub_raw)
        if dep_pub_raw is not None
        else (int(dep_ver_raw) if dep_ver_raw is not None else None)
    )
    dep_fp: str | None = version_row.get("depends_on_fingerprint")

    w1_pub = w1["published_version"]
    w1_ver = int(w1["roster_version"] or 0)

    if w1_pub is not None:
        current_ver = int(w1_pub)
        if expected_ver is not None and current_ver != expected_ver:
            return WeekDependencyCheck(
                stale=True,
                depends_on_period_id=w1["id"],
                expected_week1_version=expected_ver,
                current_week1_version=current_ver,
                reason="week1_published_version_changed",
            )
        if approval_row is not None and approval_row.get("depends_on_period_id") == w1["id"]:
            appr_exp_raw = approval_row.get("depends_on_published_version") or approval_row.get(
                "depends_on_version"
            )
            if appr_exp_raw is not None and current_ver != int(appr_exp_raw):
                return WeekDependencyCheck(
                    stale=True,
                    depends_on_period_id=w1["id"],
                    expected_week1_version=int(appr_exp_raw),
                    current_week1_version=current_ver,
                    reason="approval_week1_version_changed",
                )
        if dep_fp:
            rv = conn.execute(
                "SELECT cells, assignments FROM roster_version "
                "WHERE period_id = %s AND version = %s",
                (w1["id"], current_ver),
            ).fetchone()
            if (
                rv is None
                or roster_content_fingerprint(rv["cells"] or {}, rv["assignments"]) != dep_fp
            ):
                return WeekDependencyCheck(
                    stale=True,
                    depends_on_period_id=w1["id"],
                    expected_week1_version=expected_ver,
                    current_week1_version=current_ver,
                    reason="week1_fingerprint_changed",
                )
        return WeekDependencyCheck(
            stale=False,
            depends_on_period_id=w1["id"],
            expected_week1_version=expected_ver,
            current_week1_version=current_ver,
        )

    # W1 is not published yet
    if dep_ver_raw is not None and w1_ver != int(dep_ver_raw):
        if w1_ver <= 0:
            return WeekDependencyCheck(
                stale=True,
                depends_on_period_id=w1["id"],
                expected_week1_version=expected_ver,
                current_week1_version=w1_ver,
                reason="week1_draft_missing",
            )
        rv = conn.execute(
            "SELECT cells, assignments FROM roster_version WHERE period_id = %s AND version = %s",
            (w1["id"], w1_ver),
        ).fetchone()
        if (
            rv is None
            or not dep_fp
            or roster_content_fingerprint(rv["cells"] or {}, rv["assignments"]) != dep_fp
        ):
            return WeekDependencyCheck(
                stale=True,
                depends_on_period_id=w1["id"],
                expected_week1_version=expected_ver,
                current_week1_version=w1_ver,
                reason="week1_draft_changed",
            )

    return WeekDependencyCheck(
        stale=False,
        depends_on_period_id=w1["id"],
        expected_week1_version=expected_ver,
        current_week1_version=w1_ver if w1_ver > 0 else None,
    )


def evaluate_period_week1_dependency(
    conn: Conn,
    ward_id: uuid.UUID,
    period: Mapping[str, Any],
) -> WeekDependencyCheck | None:
    """Evaluate week1 dependency for a period's current head roster version."""
    head_ver = int(period.get("roster_version") or 0)
    if head_ver <= 0:
        return None
    rv = conn.execute(
        """
        SELECT depends_on_period_id, depends_on_version, depends_on_published_version,
               depends_on_fingerprint
          FROM roster_version
         WHERE period_id = %s AND version = %s
        """,
        (period["id"], head_ver),
    ).fetchone()
    if rv is None or rv["depends_on_period_id"] is None:
        return None
    return evaluate_week1_dependency(conn, ward_id, rv)


def raise_if_week1_dependency_stale(
    conn: Conn,
    ward_id: uuid.UUID,
    version_row: Mapping[str, Any],
    approval_row: Mapping[str, Any] | None = None,
) -> WeekDependencyCheck:
    """Raise 409 WEEK1_DEPENDENCY_STALE when week2's week1 dependency is stale."""
    chk = evaluate_week1_dependency(conn, ward_id, version_row, approval_row)
    if (
        not chk.stale
        and approval_row is not None
        and approval_row.get("invalidated_reason") == "week1_dependency_changed"
    ):
        chk = WeekDependencyCheck(
            stale=True,
            depends_on_period_id=chk.depends_on_period_id
            or approval_row.get("depends_on_period_id"),
            expected_week1_version=(
                chk.expected_week1_version
                or approval_row.get("depends_on_published_version")
                or approval_row.get("depends_on_version")
            ),
            current_week1_version=chk.current_week1_version,
            reason="week1_dependency_changed",
        )
    if chk.stale:
        raise ApiError(
            409,
            "WEEK1_DEPENDENCY_STALE",
            "第 1 周已发布版本已变更，当前第 2 周班表依赖已过期",
            "请先基于第 1 周最新已发布版本重新校验第 2 周班表，再重新送审",
            details=chk.to_details(),
        )
    return chk
