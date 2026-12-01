"""Solve input snapshots (S07 AC-03 .. AC-06).

Assembles the engine's ``ScheduleProblem`` for a period from the ward's current
configuration, rule set, requests and the previous period's tail. Only staff
codes go in: no names, employee numbers or leave reasons (AC-04).
"""

from __future__ import annotations

import calendar
import copy
import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from nsched_engine.problem.models import ShiftSelector, StaffSelector
from nsched_engine.problem.validate import MAX_HISTORY_DAYS
from nsched_engine.templates.params import RAW_SELECTOR_FIELDS

from nsched_api.db import Conn
from nsched_api.domain.config import (
    NON_COVERAGE_LABELS,
    NON_INDEPENDENT_LABELS,
    effective_shift_segments,
    engine_shift,
    engine_staff,
    load_shift_types,
    load_staff,
)
from nsched_api.domain.ledgers import balances, definitions, engine_key
from nsched_api.domain.quality import SEASON_SYSTEM_RULE_PREFIX, is_current_system_seasonal_rule
from nsched_api.domain.rosters import (
    _normalize_segments,
    cells_to_roster,
    load_head_cells,
    load_version_solve_input_shifts,
    period_dates,
    segments_scheduled_minutes,
    version_assignments,
)
from nsched_api.domain.rule_governance import resolve_effective_governance
from nsched_api.domain.rule_memory import for_period
from nsched_api.domain.rules import head_entries


@dataclass(frozen=True)
class Snapshot:
    problem: dict[str, Any]
    rule_set_version: int
    config_version: int
    requests_version: int
    # Rules applied to the whole period although valid for part of it (S05-Q11).
    notices: list[dict[str, Any]] = field(default_factory=list)
    governance_effective: dict[str, bool | int] = field(default_factory=dict)
    has_governance_config: bool = False
    unverified_historical_nights: list[dict[str, Any]] = field(default_factory=list)
    system_rule_ids: frozenset[str] = frozenset()
    historical_shift_aliases: dict[str, dict[str, Any]] = field(default_factory=dict)


def request_rules(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Leave -> hard T04; wishes -> normal-priority T11 (S07-Q2)."""
    rules = []
    for r in requests:
        rid = f"req-{r['id'].hex}"
        staff = {"ids": [r["code"]]}
        span = {"start": r["start_date"].isoformat(), "end": r["end_date"].isoformat()}
        if r["kind"] == "leave":
            rules.append(
                {
                    "id": rid,
                    "template": "T04",
                    "business_label": "请假",
                    "params": {"staff": staff, "ranges": [span], "kind": "leave"},
                }
            )
            continue
        target = r["wish_target"]
        shifts = (
            {"codes": sorted(r["shift_codes"])}
            if target == "shifts"
            else {"states": ["work" if target == "work" else "rest"]}
        )
        rules.append(
            {
                "id": rid,
                "template": "T11",
                "priority": "normal",
                "business_label": "个人意愿",
                "params": {
                    "staff": staff,
                    "dates": {"range": span},
                    "shifts": shifts,
                    "kind": r["wish_mode"],
                },
            }
        )
    return rules


def site_rules(staff: list[dict[str, Any]], shifts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Staff limited to some sites may not work shifts of the other sites (S07-Q3)."""
    shift_sites = {s["site"] for s in shifts if s["site"]}
    rules = []
    for member in staff:
        if not member["sites"]:
            continue
        denied = sorted(shift_sites - set(member["sites"]))
        if denied:
            rules.append(
                {
                    "id": f"site-{member['code']}",
                    "template": "T03",
                    "business_label": "只去指定院区",
                    "params": {"staff": {"ids": [member["code"]]}, "shifts": {"sites": denied}},
                }
            )
    return rules


def prune_selectors(rules: list[dict[str, Any]], labels: set[str], pools: set[str]) -> None:
    """Drop labels / pools nobody holds from ``*_any`` staff selectors (S07-Q4).

    ``labels_any: [N3, N4]`` selects exactly the same people as ``[N3]`` when nobody
    holds N4. A selector left empty selects nobody, which the engine reports.
    """
    for rule in rules:
        params = rule.get("params") or {}
        for name, kind in RAW_SELECTOR_FIELDS.get(rule.get("template", ""), {}).items():
            selector = params.get(name)
            if kind is not StaffSelector or not isinstance(selector, dict):
                continue
            for key, held in (("labels_any", labels), ("pools_any", pools)):
                if isinstance(selector.get(key), list):
                    selector[key] = [v for v in selector[key] if v in held]


def history_tail(
    conn: Conn, ward_id: uuid.UUID, start: date, codes: set[str], shift_codes: set[str]
) -> list[dict[str, Any]]:
    """Last days of the adjacent previous period: its published roster, or its current
    one while unpublished (S07-Q5, S10-Q8)."""
    prev = conn.execute(
        "SELECT id, start_date, coalesce(published_version, roster_version) AS version "
        "FROM schedule_period WHERE ward_id = %s AND end_date = %s",
        (ward_id, start - timedelta(days=1)),
    ).fetchone()
    if prev is None or prev["version"] == 0:
        return []
    cells = load_head_cells(conn, prev["id"], prev["version"])
    roster = cells_to_roster(cells, prev["start_date"])
    first = start - timedelta(days=MAX_HISTORY_DAYS)
    return [
        {"staff_id": s, "date": d.isoformat(), "shift_code": code}
        for (s, d), code in sorted(roster.items())
        if d >= first and s in codes and code in shift_codes
    ]


def _history_tail_frozen_items(
    conn: Conn,
    ward_id: uuid.UUID,
    start: date,
    codes: set[str],
    shift_by_code: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Last days of the adjacent previous period with frozen ``is_night`` and ``segments``
    preserved so template mutations (night<->day) never corrupt cross-period history."""
    prev = conn.execute(
        "SELECT id, start_date, end_date, coalesce(published_version, roster_version) AS version "
        "FROM schedule_period WHERE ward_id = %s AND end_date = %s",
        (ward_id, start - timedelta(days=1)),
    ).fetchone()
    if prev is None or prev["version"] == 0:
        return []
    prev_rv = conn.execute(
        "SELECT cells, assignments, input_id, source FROM roster_version "
        "WHERE period_id = %s AND version = %s",
        (prev["id"], prev["version"]),
    ).fetchone()
    if prev_rv is None:
        return []
    prev_dates = period_dates(prev["start_date"], prev["end_date"])
    prev_input_shifts = load_version_solve_input_shifts(conn, prev_rv)
    prev_assigns = version_assignments(
        prev_rv,
        prev_dates,
        ward_id,
        shift_by_code,
        conn=conn,
        input_shifts=prev_input_shifts,
    )
    first = start - timedelta(days=MAX_HISTORY_DAYS)
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for item in prev_assigns:
        if item.get("is_external_support") or str(item.get("slot") or "primary") != "primary":
            continue
        staff_code = str(item.get("staff") or "")
        if staff_code not in codes:
            continue
        raw_day = item.get("date")
        if not raw_day:
            continue
        day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
        if not (first <= day < start):
            continue
        shift_code = str(item.get("shift_code") or "")
        if not shift_code:
            continue
        key = (staff_code, day.isoformat())
        if key in seen:
            continue
        seen.add(key)
        raw_is_night = item.get("is_night")
        frozen_is_night = raw_is_night if isinstance(raw_is_night, bool) else None
        in_shift = prev_input_shifts.get(shift_code)
        frozen_segs = _normalize_external_segments(item.get("segments"))
        if not frozen_segs and in_shift is not None:
            frozen_segs = _normalize_external_segments(in_shift.get("segments"))
        valid_states = ("work", "rest", "leave", "oncall_only")
        raw_state = item.get("state")
        frozen_state: str | None = None
        if isinstance(raw_state, str) and raw_state in valid_states:
            frozen_state = raw_state
        elif (
            in_shift is not None
            and isinstance(in_shift.get("state"), str)
            and in_shift["state"] in valid_states
        ):
            frozen_state = str(in_shift["state"])
        elif frozen_segs:
            frozen_state = "work"
        raw_pm = item.get("paid_minutes")
        if isinstance(raw_pm, int | float) and not isinstance(raw_pm, bool):
            frozen_paid_minutes = int(raw_pm)
        elif (
            in_shift is not None
            and isinstance(in_shift.get("paid_minutes"), int | float)
            and not isinstance(in_shift.get("paid_minutes"), bool)
        ):
            frozen_paid_minutes = int(in_shift["paid_minutes"])
        elif frozen_segs:
            frozen_paid_minutes = segments_scheduled_minutes(frozen_segs)
        elif shift_code in shift_by_code and (
            frozen_state is None
            or frozen_state == str(shift_by_code[shift_code].get("state") or "work")
        ):
            frozen_paid_minutes = int(shift_by_code[shift_code].get("paid_minutes") or 0)
        else:
            frozen_paid_minutes = 0
        if frozen_state is None:
            if (
                isinstance(item.get("segments"), list)
                and len(frozen_segs) == 0
                and frozen_is_night is not True
            ):
                live_shift = shift_by_code.get(shift_code)
                live_st = str(live_shift.get("state") or "work") if live_shift else "work"
                if live_st in ("rest", "leave", "oncall_only"):
                    frozen_state = live_st
                else:
                    frozen_state = "leave" if frozen_paid_minutes > 0 else "rest"
            elif frozen_is_night is True:
                frozen_state = "work"
        out.append(
            {
                "staff_id": staff_code,
                "date": day.isoformat(),
                "shift_code": shift_code,
                "state": frozen_state,
                "is_night": frozen_is_night,
                "segments": frozen_segs,
                "paid_minutes": frozen_paid_minutes,
            }
        )
    out.sort(key=lambda e: (e["staff_id"], e["date"]))
    return out


def history_oncall_tail(
    conn: Conn,
    ward_id: uuid.UUID,
    start: date,
    codes: set[str],
    shift_by_code: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Non-primary on-call assignments (with frozen segments) from the adjacent previous period."""
    prev = conn.execute(
        "SELECT id, start_date, coalesce(published_version, roster_version) AS version "
        "FROM schedule_period WHERE ward_id = %s AND end_date = %s",
        (ward_id, start - timedelta(days=1)),
    ).fetchone()
    if prev is None or prev["version"] == 0:
        return []
    rv = conn.execute(
        "SELECT assignments FROM roster_version WHERE period_id = %s AND version = %s",
        (prev["id"], prev["version"]),
    ).fetchone()
    if rv is None or not rv.get("assignments"):
        return []
    first = start - timedelta(days=MAX_HISTORY_DAYS)
    seen: set[tuple[str, str, str]] = set()
    out: list[dict[str, Any]] = []
    for item in rv["assignments"]:
        if not isinstance(item, dict):
            continue
        slot = str(item.get("slot") or "primary")
        if slot not in ("standby", "oncall_tier2", "oncall_tier3"):
            continue
        if item.get("is_external_support"):
            continue
        staff_code = str(item.get("staff") or "")
        if staff_code not in codes:
            continue
        raw_day = item.get("date")
        if not raw_day:
            continue
        day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
        if not (first <= day < start):
            continue
        shift_code = str(item.get("shift_code") or "")
        if not shift_code:
            continue
        dedup_key = (staff_code, day.isoformat(), slot)
        if dedup_key in seen:
            continue
        segs = _normalize_external_segments(item.get("segments"))
        if not segs and shift_code in shift_by_code:
            segs = _normalize_external_segments(
                effective_shift_segments(shift_by_code[shift_code], day)
            )
        if not segs and shift_code not in shift_by_code:
            continue
        seen.add(dedup_key)
        entry: dict[str, Any] = {
            "staff_id": staff_code,
            "date": day.isoformat(),
            "shift_code": shift_code,
            "slot": slot,
        }
        if segs:
            entry["segments"] = segs
        scope_raw = item.get("service_scope")
        if isinstance(scope_raw, dict) and scope_raw.get("id"):
            entry["service_scope"] = str(scope_raw["id"])
        out.append(entry)
    out.sort(key=lambda e: (e["staff_id"], e["date"], e["slot"], e["shift_code"]))
    return out


def _normalize_external_segments(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for seg in raw:
        if not isinstance(seg, dict) or "start" not in seg or "end" not in seg:
            continue
        item: dict[str, Any] = {"start": str(seg["start"]), "end": str(seg["end"])}
        if seg.get("day_offset") is not None:
            item["day_offset"] = int(seg["day_offset"])
        out.append(item)
    return out


def _needs_external_published_nights(
    has_gov_config: bool,
    rules: list[dict[str, Any]],
) -> tuple[bool, int]:
    """Return (should_load_external_nights, max_interval_hours) across governance and rules."""
    needed = has_gov_config
    max_interval = 48
    for r in rules:
        tmpl = str(r.get("template") or "")
        params = r.get("params") or {}
        if tmpl == "T06" and bool(params.get("include_external_published_nights")):
            needed = True
        elif tmpl == "T05" and str(params.get("kind") or "") == "min_shift_interval":
            needed = True
            raw_h = params.get("min_interval_hours")
            if isinstance(raw_h, int | float) and raw_h > max_interval:
                max_interval = int(raw_h)
    return needed, max_interval


def _external_published_nights(
    conn: Conn,
    ward_id: uuid.UUID,
    period: dict[str, Any],
    codes: set[str],
    night_interval_hours: int,
    *,
    replaced_period_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    margin_days = math.ceil(night_interval_hours / 24) + 2
    start_d: date = period["start_date"]
    end_d: date = period["end_date"]
    first_month_start = start_d.replace(day=1)
    last_month_end = date(end_d.year, end_d.month, calendar.monthrange(end_d.year, end_d.month)[1])
    range_start = min(first_month_start, start_d - timedelta(days=margin_days))
    range_end = max(last_month_end, end_d + timedelta(days=margin_days))
    rows = conn.execute(
        """
        SELECT staff_code, assignment_id, work_date, shift_code, slot, segments,
               source_ward_id, source_period_id, source_version, night_status
          FROM published_external_night_audit(%s, %s, %s)
        """,
        (ward_id, range_start, range_end),
    ).fetchall()
    replaced_pids = replaced_period_ids or {str(period["id"])}
    external: list[dict[str, Any]] = []
    replaced: set[str] = set()
    unverified: list[dict[str, Any]] = []
    for row in rows:
        staff_code = str(row["staff_code"])
        if staff_code not in codes:
            continue
        aid = str(row["assignment_id"])
        source_pid = str(row["source_period_id"]) if row["source_period_id"] is not None else None
        status = str(row.get("night_status") or "true")
        if source_pid is not None and source_pid in replaced_pids:
            replaced.add(aid)
        if status == "unknown":
            if source_pid is None or source_pid not in replaced_pids:
                unverified.append(
                    {
                        "assignment_id": aid,
                        "staff_id": staff_code,
                        "date": row["work_date"].isoformat(),
                        "shift_code": str(row["shift_code"]),
                        "slot": str(row["slot"] or "primary"),
                        "source_ward_id": (
                            str(row["source_ward_id"])
                            if row["source_ward_id"] is not None
                            else None
                        ),
                        "source_period_id": source_pid,
                        "source_version": int(row["source_version"] or 1),
                    }
                )
            continue
        entry: dict[str, Any] = {
            "assignment_id": aid,
            "staff_id": staff_code,
            "date": row["work_date"].isoformat(),
            "shift_code": str(row["shift_code"]),
            "slot": str(row["slot"] or "primary"),
            "segments": _normalize_external_segments(row["segments"]),
            "source_version": int(row["source_version"] or 1),
        }
        if row["source_ward_id"] is not None:
            entry["source_ward_id"] = str(row["source_ward_id"])
        if source_pid is not None:
            entry["source_period_id"] = source_pid
        external.append(entry)
    return external, sorted(replaced), unverified


def _date_ranges_from_dates(dates: Sequence[date]) -> list[dict[str, str]]:
    if not dates:
        return []
    ordered = sorted(set(dates))
    ranges: list[dict[str, str]] = []
    run_start = run_end = ordered[0]
    for d in ordered[1:]:
        if d == run_end + timedelta(days=1):
            run_end = d
        else:
            ranges.append({"start": run_start.isoformat(), "end": run_end.isoformat()})
            run_start = run_end = d
    ranges.append({"start": run_start.isoformat(), "end": run_end.isoformat()})
    return ranges


def seasonal_shift_variants(
    shifts: Sequence[Mapping[str, Any]],
    dates: Sequence[date],
    *,
    existing_rule_ids: set[str] | None = None,
) -> tuple[
    list[dict[str, Any]],
    dict[str, list[tuple[str, frozenset[date]]]],
    dict[str, str],
    list[dict[str, Any]],
]:
    """Expand shifts whose winter/summer segments change mid-period into date-gated engine variants.

    When every shift has uniform segments across ``dates``, produces the exact single-date
    ``engine_shift`` list with zero aliases and zero extra rules.
    """
    if not dates:
        return ([engine_shift(s, on_date=None) for s in shifts], {}, {}, [])

    used_codes: set[str] = {str(s["code"]) for s in shifts} | {"__ONCALL_ONLY__"}
    all_dates_set = frozenset(dates)
    engine_shifts: list[dict[str, Any]] = []
    variants_by_orig: dict[str, list[tuple[str, frozenset[date]]]] = {}
    alias_to_orig: dict[str, str] = {}
    seasonal_rules: list[dict[str, Any]] = []
    used_rule_ids: set[str] = set(existing_rule_ids or ())

    def _alloc_code(orig: str) -> str:
        seq = 1
        while True:
            suffix = f".{seq}"
            cand = f"{orig[: 16 - len(suffix)]}{suffix}"
            if cand not in used_codes:
                used_codes.add(cand)
                return cand
            seq += 1

    for s in shifts:
        orig = str(s["code"])
        bucket_order: list[tuple[tuple[str, str, int], ...]] = []
        bucket_dates: dict[tuple[tuple[str, str, int], ...], list[date]] = {}
        bucket_es: dict[tuple[tuple[str, str, int], ...], dict[str, Any]] = {}
        for d in dates:
            es = engine_shift(s, on_date=d)
            segs_norm = _normalize_segments(es.get("segments"))
            es["segments"] = segs_norm
            bkey = tuple((x["start"], x["end"], x["day_offset"]) for x in segs_norm)
            if bkey not in bucket_dates:
                bucket_order.append(bkey)
                bucket_dates[bkey] = []
                bucket_es[bkey] = es
            bucket_dates[bkey].append(d)

        if len(bucket_order) <= 1:
            engine_shifts.append(bucket_es[bucket_order[0]])
            continue

        orig_variants: list[tuple[str, frozenset[date]]] = []
        for b_idx, bkey in enumerate(bucket_order):
            ecode = orig if b_idx == 0 else _alloc_code(orig)
            es_out = dict(bucket_es[bkey])
            es_out["code"] = ecode
            engine_shifts.append(es_out)
            bdates_set = frozenset(bucket_dates[bkey])
            orig_variants.append((ecode, bdates_set))
            if ecode != orig:
                alias_to_orig[ecode] = orig
            forbidden_dates = sorted(all_dates_set - bdates_set)
            if forbidden_dates:
                safe_ecode = (
                    "".join(
                        ch if (ch.isascii() and (ch.isalnum() or ch in "_.:-")) else "_"
                        for ch in ecode
                    )
                    or "S"
                )
                base_rid = f"{SEASON_SYSTEM_RULE_PREFIX}{b_idx}-{safe_ecode}"[:56]
                rid = base_rid
                rseq = 1
                while rid in used_rule_ids:
                    rid = f"{base_rid[:52]}-{rseq}"
                    rseq += 1
                used_rule_ids.add(rid)
                seasonal_rules.append(
                    {
                        "id": rid,
                        "template": "T03",
                        "priority": "hard",
                        "business_label": f"季节时段切换（{orig}）",
                        "params": {
                            "staff": {},
                            "shifts": {"codes": [ecode]},
                            "mode": "deny",
                            "ranges": _date_ranges_from_dates(forbidden_dates),
                        },
                    }
                )
        variants_by_orig[orig] = orig_variants

    return engine_shifts, variants_by_orig, alias_to_orig, seasonal_rules


def _expand_rules_for_seasonal_variants(
    rules: list[dict[str, Any]],
    variants_by_orig: Mapping[str, list[tuple[str, frozenset[date]]]],
) -> None:
    if not variants_by_orig:
        return
    extra_by_orig = {
        orig: [ecode for ecode, _bdates in variants if ecode != orig]
        for orig, variants in variants_by_orig.items()
    }

    def _expand_sel(sel: Any) -> None:
        if not isinstance(sel, dict) or not isinstance(sel.get("codes"), list):
            return
        codes_list: list[str] = sel["codes"]
        for orig, extras in extra_by_orig.items():
            if orig in codes_list:
                for ec in extras:
                    if ec not in codes_list:
                        codes_list.append(ec)

    for rule in rules:
        if is_current_system_seasonal_rule(rule):
            continue
        tmpl = str(rule.get("template") or "")
        params = rule.get("params") or {}
        for field_name, kind in RAW_SELECTOR_FIELDS.get(tmpl, {}).items():
            if kind is ShiftSelector:
                _expand_sel(params.get(field_name))
        if tmpl in ("T05", "T13") and isinstance(params.get("steps"), list):
            for step in params["steps"]:
                _expand_sel(step)


def _pick_seasonal_variant(
    orig_code: str,
    on_date: date,
    variants_by_orig: Mapping[str, list[tuple[str, frozenset[date]]]],
) -> str:
    variants = variants_by_orig.get(orig_code)
    if not variants:
        return orig_code
    for ecode, bdates in variants:
        if on_date in bdates:
            return ecode
    return variants[0][0]


def build(
    conn: Conn,
    ward_id: uuid.UUID,
    period: dict[str, Any],
    fixed: list[dict[str, Any]] | None = None,
    baseline: list[dict[str, Any]] | None = None,
    extra_rules: list[dict[str, Any]] | None = None,
    *,
    oncall_fixed: list[dict[str, Any]] | None = None,
    apply_default_governance: bool = False,
    extra_period_ids: list[uuid.UUID] | None = None,
    expand_seasonal_shifts: bool = True,
) -> Snapshot:
    """``fixed``: locked or published cells (S08, S10) as engine ``Fixed`` entries;
    ``baseline`` and ``extra_rules`` serve gap repair (S10). Cells of people or shift
    types no longer in the configuration are left out."""
    ward = conn.execute(
        "SELECT tenant_id, timezone, config_version FROM ward WHERE id = %s", (ward_id,)
    ).fetchone()
    assert ward is not None
    shifts = load_shift_types(conn, ward_id)
    staff = load_staff(conn, ward_id)
    rule_set_version, entries = head_entries(conn, ward_id)
    all_period_ids = [period["id"], *(extra_period_ids or ())]
    requests = conn.execute(
        """
        SELECT r.id, r.kind, r.start_date, r.end_date, r.wish_mode, r.wish_target,
               r.shift_codes, s.code
        FROM period_request r JOIN staff s ON s.id = r.staff_id
        WHERE r.period_id = ANY(%s) AND r.withdrawn_at IS NULL AND s.archived_at IS NULL
        ORDER BY r.created_at, r.id
        """,
        (all_period_ids,),
    ).fetchall()
    rules, notices = for_period(entries, period["start_date"], period["end_date"])
    prune_selectors(
        rules,
        {label for s in staff for label in s["labels"]},
        {pool for s in staff for pool in s["pools"]},
    )
    rules += list(extra_rules or [])
    used_rule_ids: set[str] = {str(r.get("id") or "") for r in rules}
    system_rule_ids: set[str] = set()
    system_night_gov_rids: set[str] = set()

    def _append_system_rule(rule_dict: dict[str, Any], *, is_night_gov: bool = False) -> str:
        rid = str(rule_dict["id"])
        while rid in used_rule_ids:
            rid = f"{rid[:63]}x"
        rule_dict["id"] = rid
        used_rule_ids.add(rid)
        system_rule_ids.add(rid)
        if is_night_gov:
            system_night_gov_rids.add(rid)
        rules.append(rule_dict)
        return rid

    for sys_r in site_rules(staff, shifts) + request_rules(requests):
        _append_system_rule(sys_r)
    codes = {s["code"] for s in staff}
    shift_codes = {s["code"] for s in shifts}
    shift_by_code = {s["code"]: s for s in shifts}
    if expand_seasonal_shifts:
        all_dates = period_dates(period["start_date"], period["end_date"])
        engine_shifts, seasonal_variants, _seasonal_alias_to_orig, seasonal_rules = (
            seasonal_shift_variants(
                shifts,
                all_dates,
                existing_rule_ids=set(used_rule_ids),
            )
        )
    else:
        engine_shifts = [engine_shift(s, on_date=period["start_date"]) for s in shifts]
        seasonal_variants = {}
        seasonal_rules = []
    has_oncall_shift = any(
        es.get("slot") in ("standby", "oncall_tier2", "oncall_tier3") for es in engine_shifts
    )
    if has_oncall_shift and "__ONCALL_ONLY__" not in shift_codes:
        engine_shifts.append(
            {
                "code": "__ONCALL_ONLY__",
                "display_name": "仅听班无主班",
                "state": "oncall_only",
                "counts_as_work_day": False,
                "counts_as_rest_day": False,
                "paid_minutes": 0,
            }
        )

    gov = resolve_effective_governance(conn, ward["tenant_id"], ward_id)
    gov_values: dict[str, bool | int] = {k: item["value"] for k, item in gov["effective"].items()}
    has_gov_config = bool(gov["has_configured_row"]) or apply_default_governance

    night_codes = sorted(
        {s["code"] for s in shifts if s.get("is_night") or "night" in (s.get("tags") or ())}
    )
    work_codes = sorted({s["code"] for s in shifts if s.get("state") == "work"})
    high_risk_codes = {s["code"] for s in shifts if "high_risk" in (s.get("tags") or ())}
    tier2_codes = {es["code"] for es in engine_shifts if es.get("slot") == "oncall_tier2"}
    tier3_codes = {es["code"] for es in engine_shifts if es.get("slot") == "oncall_tier3"}
    pregnancy_banned = sorted(set(night_codes) | tier2_codes | high_risk_codes)
    independent_banned = sorted(set(night_codes) | tier2_codes | tier3_codes)

    restricted_staff: set[str] = set()
    if gov_values["pregnancy_prohibition_enabled"] and pregnancy_banned:
        restriction_rows = conn.execute(
            """
            SELECT staff_code, start_date, end_date
              FROM effective_ward_restriction_windows(%s, %s, %s)
            """,
            (ward_id, period["start_date"], period["end_date"]),
        ).fetchall()
        per_staff_idx: dict[str, int] = {}
        for rrow in restriction_rows:
            scode = str(rrow["staff_code"])
            if scode not in codes:
                continue
            restricted_staff.add(scode)
            idx = per_staff_idx.get(scode, 0) + 1
            per_staff_idx[scode] = idx
            _append_system_rule(
                {
                    "id": f"gov-restrict-{scode[:44]}-{idx}",
                    "template": "T03",
                    "priority": "hard",
                    "business_label": "受限班次禁排",
                    "params": {
                        "staff": {"ids": [scode]},
                        "shifts": {"codes": list(pregnancy_banned)},
                        "mode": "deny",
                        "ranges": [
                            {
                                "start": rrow["start_date"].isoformat(),
                                "end": rrow["end_date"].isoformat(),
                            }
                        ],
                    },
                }
            )

    if gov_values["independent_duty_check_enabled"] and independent_banned:
        non_independent = sorted(
            s["code"] for s in staff if set(s["labels"]) & NON_INDEPENDENT_LABELS
        )
        if non_independent:
            _append_system_rule(
                {
                    "id": "gov-independent-duty",
                    "template": "T03",
                    "priority": "hard",
                    "business_label": "无独立值班资质禁排夜班及听班",
                    "params": {
                        "staff": {"ids": non_independent},
                        "shifts": {"codes": list(independent_banned)},
                        "mode": "deny",
                    },
                }
            )

    intern_codes = sorted(s["code"] for s in staff if set(s["labels"]) & NON_COVERAGE_LABELS)
    if intern_codes and work_codes:
        intern_set = set(intern_codes)
        mentor_codes = sorted(
            s["code"] for s in staff if s.get("mentor_qualified") and s["code"] not in intern_set
        )
        mentor_cap = int(gov_values["mentor_capacity"])
        _append_system_rule(
            {
                "id": "gov-mentor-capacity",
                "template": "T08",
                "priority": "hard",
                "business_label": f"带教容量（1师最多带{mentor_cap}名实习生）",
                "allow_empty": True,
                "params": {
                    "staff_a": {"ids": intern_codes},
                    "staff_b": {"ids": mentor_codes},
                    "shifts": {"codes": list(work_codes)},
                    "mode": "mentor",
                    "max_mentees_per_mentor": mentor_cap,
                },
            }
        )

    external_nights: list[dict[str, Any]] = []
    replaced_ids: list[str] = []
    unverified_nights: list[dict[str, Any]] = []
    if has_gov_config:
        if night_codes:
            night_interval = int(gov_values["night_interval_hours"])
            monthly_max = int(gov_values["monthly_night_max"])
            consec_max = int(gov_values["consecutive_night_max"])
            _append_system_rule(
                {
                    "id": "gov-night-interval",
                    "template": "T05",
                    "priority": "hard",
                    "business_label": f"夜班间隔不少于{night_interval}小时",
                    "params": {
                        "kind": "min_shift_interval",
                        "shifts": {"codes": list(night_codes)},
                        "min_interval_hours": night_interval,
                    },
                },
                is_night_gov=True,
            )
            _append_system_rule(
                {
                    "id": "gov-monthly-night-max",
                    "template": "T06",
                    "priority": "hard",
                    "business_label": f"自然月有效夜班上限（{monthly_max}个）",
                    "params": {
                        "basis": "shifts",
                        "shifts": {"codes": list(night_codes)},
                        "window": "month",
                        "max": monthly_max,
                        "include_external_published_nights": True,
                    },
                },
                is_night_gov=True,
            )
            _append_system_rule(
                {
                    "id": "gov-consecutive-night-max",
                    "template": "T07",
                    "priority": "hard",
                    "business_label": f"连续夜班上限（{consec_max}天）",
                    "params": {
                        "shifts": {"codes": list(night_codes)},
                        "max_run": consec_max,
                    },
                },
                is_night_gov=True,
            )
        if work_codes:
            daily_max = int(gov_values["daily_work_minutes_max"])
            _append_system_rule(
                {
                    "id": "gov-daily-work-max",
                    "template": "T06",
                    "priority": "hard",
                    "business_label": f"单日工时上限（{daily_max}分钟）",
                    "params": {
                        "basis": "minutes",
                        "window": "day",
                        "max": daily_max,
                    },
                }
            )
    elif restricted_staff and work_codes:
        daily_max = int(gov_values["daily_work_minutes_max"])
        _append_system_rule(
            {
                "id": "gov-daily-work-max",
                "template": "T06",
                "priority": "hard",
                "business_label": f"受限人员单日工时上限（{daily_max}分钟）",
                "params": {
                    "staff": {"ids": sorted(restricted_staff)},
                    "basis": "minutes",
                    "window": "day",
                    "max": daily_max,
                },
            }
        )

    need_ext_nights, rule_interval_hours = _needs_external_published_nights(has_gov_config, rules)
    if need_ext_nights:
        eff_interval = max(
            int(gov_values["night_interval_hours"]) if has_gov_config else 0,
            rule_interval_hours,
        )
        external_nights, replaced_ids, unverified_nights = _external_published_nights(
            conn,
            ward_id,
            period,
            codes,
            eff_interval,
            replaced_period_ids={str(pid) for pid in all_period_ids},
        )

    if seasonal_variants:
        _expand_rules_for_seasonal_variants(rules, seasonal_variants)
        for s_rule in seasonal_rules:
            _append_system_rule(s_rule)

    def known(cells: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for c in cells:
            if c["staff_id"] not in codes or c["shift_code"] not in shift_codes:
                continue
            if seasonal_variants:
                raw_d = c["date"]
                d_obj = raw_d if isinstance(raw_d, date) else date.fromisoformat(str(raw_d))
                mapped = _pick_seasonal_variant(str(c["shift_code"]), d_obj, seasonal_variants)
                out.append(dict(c) | {"shift_code": mapped})
            else:
                out.append(c)
        return out

    slot_by_code = {es["code"]: es.get("slot", "primary") for es in engine_shifts}

    def known_oncall(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for c in items:
            if c["staff_id"] not in codes:
                continue
            sc = str(c["shift_code"])
            if seasonal_variants and sc in seasonal_variants:
                raw_d = c["date"]
                d_obj = raw_d if isinstance(raw_d, date) else date.fromisoformat(str(raw_d))
                sc = _pick_seasonal_variant(sc, d_obj, seasonal_variants)
            if sc in slot_by_code and slot_by_code[sc] == c.get("slot"):
                out.append(dict(c) | {"shift_code": sc} if sc != c["shift_code"] else c)
        return out

    engine_shift_by_code: dict[str, dict[str, Any]] = {str(es["code"]): es for es in engine_shifts}
    night_code_set = {
        str(es["code"])
        for es in engine_shifts
        if bool(es.get("is_night")) or "night" in (es.get("tags") or ())
    }
    existing_engine_codes = set(engine_shift_by_code)
    hist_alias_cache: dict[tuple[str, str, bool, tuple[tuple[str, str, int], ...], int], str] = {}
    hist_night_aliases: list[str] = []
    hist_day_aliases: list[str] = []
    historical_shift_aliases: dict[str, dict[str, Any]] = {}
    same_ward_hist_alias_by_orig: dict[str, list[str]] = {}

    def _seg_sig(raw_segs: Sequence[Mapping[str, Any]]) -> tuple[tuple[str, str, int], ...]:
        return tuple(
            (str(sg["start"])[:5], str(sg["end"])[:5], int(sg.get("day_offset") or 0))
            for sg in raw_segs
            if isinstance(sg, Mapping) and sg.get("start") and sg.get("end")
        )

    def _alloc_hist_alias(
        prefix: str,
        orig_sc: str,
        raw_segs: list[dict[str, Any]],
        *,
        is_night: bool,
        paid_minutes: int = 0,
        state: str = "work",
    ) -> str:
        eff_state = state if state in ("work", "rest", "leave", "oncall_only") else "work"
        eff_is_night = bool(is_night) if eff_state == "work" else False
        if eff_state == "work":
            eff_segs = raw_segs or (
                [{"start": "22:00", "end": "06:00", "day_offset": 0}]
                if eff_is_night
                else [{"start": "08:00", "end": "16:00", "day_offset": 0}]
            )
            eff_paid_min = max(0, int(paid_minutes))
        else:
            eff_segs = []
            eff_paid_min = 0
        seg_sig = _seg_sig(eff_segs)
        base_sc = orig_sc or ("N" if eff_is_night else ("D" if eff_state == "work" else "R"))
        cache_key = (base_sc, eff_state, eff_is_night, seg_sig, eff_paid_min)
        alias_code = hist_alias_cache.get(cache_key)
        if alias_code is None:
            seq = 1
            while True:
                cand = f"{prefix}{seq}.{base_sc}"[:16]
                if cand not in existing_engine_codes:
                    alias_code = cand
                    break
                seq += 1
            existing_engine_codes.add(alias_code)
            hist_alias_cache[cache_key] = alias_code
            orig_es = engine_shift_by_code.get(orig_sc)
            orig_tags = {str(t) for t in (orig_es.get("tags") or ())} if orig_es else set()
            if eff_state == "work":
                if eff_is_night:
                    alias_tags = sorted((orig_tags - {"day"}) | {"night"})
                    display_name = f"{base_sc}(历史夜班)"
                else:
                    alias_tags = sorted((orig_tags - {"night"}) | {"day"})
                    display_name = f"{base_sc}(历史白班)"
                counts_as_work = True
                counts_as_rest = False
            else:
                alias_tags = sorted(orig_tags - {"night", "day"})
                if eff_state == "rest":
                    display_name = f"{base_sc}(历史休班)"
                elif eff_state == "leave":
                    display_name = f"{base_sc}(历史假期)"
                else:
                    display_name = f"{base_sc}(历史非上班)"
                counts_as_work = False
                counts_as_rest = eff_state == "rest"
            es_alias: dict[str, Any] = {
                "code": alias_code,
                "display_name": display_name,
                "state": eff_state,
                "segments": eff_segs,
                "paid_minutes": eff_paid_min,
                "tags": alias_tags,
                "is_night": eff_is_night,
                "counts_as_work_day": counts_as_work,
                "counts_as_rest_day": counts_as_rest,
            }
            engine_shifts.append(es_alias)
            engine_shift_by_code[alias_code] = es_alias
            historical_shift_aliases[alias_code] = {
                "orig_code": orig_sc or base_sc,
                "is_night": eff_is_night,
                "shift": copy.deepcopy(es_alias),
            }
            if eff_is_night:
                hist_night_aliases.append(alias_code)
            else:
                hist_day_aliases.append(alias_code)
        return alias_code

    prev_tail_frozen = _history_tail_frozen_items(
        conn, ward_id, period["start_date"], codes, shift_by_code
    )
    tail_entries: list[dict[str, Any]] = []
    tail_idx: dict[tuple[str, str], int] = {}
    for pt in prev_tail_frozen:
        s_code = str(pt["staff_id"])
        day_iso = str(pt["date"])
        orig_sc = str(pt["shift_code"])
        frozen_state = pt.get("state")
        frozen_is_night = pt["is_night"]
        frozen_segs = list(pt["segments"])
        frozen_paid_min = pt.get("paid_minutes")
        live_es = engine_shift_by_code.get(orig_sc)
        if live_es is not None:
            live_state = str(live_es.get("state") or "work")
            live_is_night = orig_sc in night_code_set
            live_segs = _normalize_external_segments(live_es.get("segments"))
            live_segs_sig = _seg_sig(live_segs)
            live_paid_min = int(live_es.get("paid_minutes") or 0)
            frozen_segs_sig = _seg_sig(frozen_segs)
            state_diff = (frozen_state is not None) and (frozen_state != live_state)
            night_diff = (frozen_is_night is not None) and (frozen_is_night != live_is_night)
            segs_diff = bool(frozen_segs_sig) and (frozen_segs_sig != live_segs_sig)
            paid_diff = (frozen_paid_min is not None) and (int(frozen_paid_min) != live_paid_min)
            if state_diff or night_diff or segs_diff or paid_diff:
                eff_state = frozen_state if frozen_state is not None else live_state
                if eff_state == "work":
                    eff_is_night = frozen_is_night if frozen_is_night is not None else live_is_night
                    eff_segs = frozen_segs or live_segs
                    prefix = "HN" if eff_is_night else "HD"
                else:
                    eff_is_night = False
                    eff_segs = []
                    prefix = "HR"
                eff_paid_min = (
                    int(frozen_paid_min) if frozen_paid_min is not None else live_paid_min
                )
                mapped_sc = _alloc_hist_alias(
                    prefix,
                    orig_sc,
                    eff_segs,
                    is_night=eff_is_night,
                    paid_minutes=eff_paid_min,
                    state=eff_state,
                )
                aliases_for_orig = same_ward_hist_alias_by_orig.setdefault(orig_sc, [])
                if mapped_sc not in aliases_for_orig:
                    aliases_for_orig.append(mapped_sc)
            else:
                mapped_sc = orig_sc
        else:
            eff_state = frozen_state or (
                "work" if (frozen_is_night is True or bool(frozen_segs)) else None
            )
            if eff_state is None:
                continue
            eff_is_night = (frozen_is_night is True) if eff_state == "work" else False
            eff_segs = frozen_segs if eff_state == "work" else []
            eff_paid_min = (
                int(frozen_paid_min)
                if frozen_paid_min is not None
                else (segments_scheduled_minutes(eff_segs) if eff_segs else 0)
            )
            prefix = "HN" if eff_is_night else ("HD" if eff_state == "work" else "HR")
            mapped_sc = _alloc_hist_alias(
                prefix,
                orig_sc,
                eff_segs,
                is_night=eff_is_night,
                paid_minutes=eff_paid_min,
                state=eff_state,
            )
            aliases_for_orig = same_ward_hist_alias_by_orig.setdefault(orig_sc, [])
            if mapped_sc not in aliases_for_orig:
                aliases_for_orig.append(mapped_sc)
        tkey = (s_code, day_iso)
        tail_idx[tkey] = len(tail_entries)
        tail_entries.append({"staff_id": s_code, "date": day_iso, "shift_code": mapped_sc})

    if external_nights:
        ward_id_str = str(ward_id)
        replaced_set = set(replaced_ids)
        hist_first = period["start_date"] - timedelta(days=MAX_HISTORY_DAYS)
        hist_night_alias_set = set(hist_night_aliases)
        for ext_item in external_nights:
            if str(ext_item.get("slot") or "primary") != "primary":
                continue
            if str(ext_item.get("assignment_id") or "") in replaced_set:
                continue
            ext_day = date.fromisoformat(str(ext_item["date"]))
            if not (hist_first <= ext_day < period["start_date"]):
                continue
            s_code = str(ext_item["staff_id"])
            if s_code not in codes:
                continue
            is_same_ward = str(ext_item.get("source_ward_id") or "") == ward_id_str
            tkey = (s_code, ext_day.isoformat())
            existing_i = tail_idx.get(tkey)
            if existing_i is not None:
                existing_code = str(tail_entries[existing_i]["shift_code"])
                if existing_code in night_code_set or existing_code in hist_night_alias_set:
                    continue
            ext_sc = str(ext_item.get("shift_code") or "")
            if ext_sc in night_code_set:
                mapped_night = ext_sc
            else:
                ext_segs = _normalize_external_segments(ext_item.get("segments"))
                ext_paid = segments_scheduled_minutes(ext_segs) if ext_segs else 0
                mapped_night = _alloc_hist_alias(
                    "HN", ext_sc, ext_segs, is_night=True, paid_minutes=ext_paid
                )
                hist_night_alias_set.add(mapped_night)
                if is_same_ward and ext_sc:
                    aliases_for_orig = same_ward_hist_alias_by_orig.setdefault(ext_sc, [])
                    if mapped_night not in aliases_for_orig:
                        aliases_for_orig.append(mapped_night)
            if existing_i is not None:
                tail_entries[existing_i] = {
                    "staff_id": s_code,
                    "date": ext_day.isoformat(),
                    "shift_code": mapped_night,
                }
            else:
                tail_idx[tkey] = len(tail_entries)
                tail_entries.append(
                    {"staff_id": s_code, "date": ext_day.isoformat(), "shift_code": mapped_night}
                )

    if hist_night_aliases or hist_day_aliases:

        def _extend_selector_codes(sel: Any, alias_map: Mapping[str, list[str]]) -> None:
            if not isinstance(sel, dict) or not isinstance(sel.get("codes"), list):
                return
            codes_list: list[str] = sel["codes"]
            for orig_sc, acs in alias_map.items():
                if orig_sc in codes_list:
                    for ac in acs:
                        if ac not in codes_list:
                            codes_list.append(ac)

        for rule in rules:
            rid = str(rule.get("id") or "")
            tmpl = str(rule.get("template") or "")
            params = rule.get("params") or {}
            if rid in system_night_gov_rids:
                if hist_night_aliases:
                    sel = params.get("shifts")
                    if isinstance(sel, dict) and isinstance(sel.get("codes"), list):
                        for ac in hist_night_aliases:
                            if ac not in sel["codes"]:
                                sel["codes"].append(ac)
                continue
            if (
                rid not in system_rule_ids
                and same_ward_hist_alias_by_orig
                and tmpl in ("T05", "T06", "T07", "T13")
            ):
                for field_name, kind in RAW_SELECTOR_FIELDS.get(tmpl, {}).items():
                    if kind is ShiftSelector:
                        _extend_selector_codes(params.get(field_name), same_ward_hist_alias_by_orig)
                if tmpl in ("T05", "T13") and isinstance(params.get("steps"), list):
                    for step in params["steps"]:
                        _extend_selector_codes(step, same_ward_hist_alias_by_orig)

        if hist_night_aliases:
            _append_system_rule(
                {
                    "id": "gov-hist-night-deny",
                    "template": "T03",
                    "priority": "hard",
                    "business_label": "历史冻结夜班占位禁排",
                    "params": {
                        "staff": {},
                        "shifts": {"codes": list(hist_night_aliases)},
                        "mode": "deny",
                    },
                }
            )
        if hist_day_aliases:
            _append_system_rule(
                {
                    "id": "gov-hist-day-deny",
                    "template": "T03",
                    "priority": "hard",
                    "business_label": "历史冻结白班占位禁排",
                    "params": {
                        "staff": {},
                        "shifts": {"codes": list(hist_day_aliases)},
                        "mode": "deny",
                    },
                }
            )
    history: dict[str, Any] = {"tail": tail_entries}
    oc_tail = history_oncall_tail(conn, ward_id, period["start_date"], codes, shift_by_code)
    if oc_tail:
        history["oncall_tail"] = oc_tail
    if external_nights:
        history["external_published_nights"] = external_nights
    if replaced_ids:
        history["replaced_assignment_ids"] = replaced_ids

    problem: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {
            "start": period["start_date"].isoformat(),
            "end": period["end_date"].isoformat(),
            "timezone": ward["timezone"],
            "holidays": sorted(d.isoformat() for d in period["holidays"]),
        },
        "shift_types": engine_shifts,
        "staff": [engine_staff(s) for s in staff],
        "rules": rules,
        "history": history,
    }
    if bool(gov_values["emergency_tier2_tier3_enabled"]):
        problem["emergency_allow_tier2_tier3"] = True
    if has_gov_config:
        problem["enforce_segment_overlap"] = True

    ledger_defs, _conflicts = definitions(rules)
    if ledger_defs:
        found = balances(conn, ward_id, period["start_date"], ledger_defs, codes)
        problem["history"]["ledgers"] = {engine_key(k): v for k, v in found.items()}
        for rule in rules:
            params = rule.get("params") or {}
            if rule.get("template") == "T10" and params.get("ledger_key") in ledger_defs:
                params["ledger_key"] = engine_key(params["ledger_key"])
    if fixed:
        problem["fixed"] = known(fixed)
    if oncall_fixed:
        known_oc = known_oncall(oncall_fixed)
        if known_oc:
            problem["oncall_fixed"] = known_oc
    if baseline:
        problem["baseline"] = known(baseline)
    return Snapshot(
        problem,
        rule_set_version,
        ward["config_version"],
        period["requests_version"],
        notices,
        governance_effective=gov_values,
        has_governance_config=has_gov_config,
        unverified_historical_nights=unverified_nights,
        system_rule_ids=frozenset(system_rule_ids),
        historical_shift_aliases=historical_shift_aliases,
    )
