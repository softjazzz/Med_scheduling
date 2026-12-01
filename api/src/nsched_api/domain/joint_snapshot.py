"""Multi-ward department joint solve snapshot assembly (S32 AC-01, AC-02, AC-04; Batch 1A)."""

from __future__ import annotations

import calendar
import copy
import hashlib
import json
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
    engine_shift,
    engine_staff,
    load_shift_types,
    load_staff,
)
from nsched_api.domain.quality import SEASON_SYSTEM_RULE_PREFIX
from nsched_api.domain.rosters import _normalize_segments, period_dates
from nsched_api.domain.snapshot import (
    Snapshot,
    _external_published_nights,
    _normalize_external_segments,
    build,
)
from nsched_api.domain.workbench import ONCALL_ONLY_CODE
from nsched_api.errors import ApiError
from nsched_api.jobs import locked_cells, locked_oncall_cells, locked_oncall_scopes


@dataclass(frozen=True)
class WardSnapshotMeta:
    ward_id: uuid.UUID
    ward_code: str
    ward_name: str
    period_id: uuid.UUID
    base_roster_version: int
    rule_set_version: int
    config_version: int
    requests_version: int
    single_snapshot: Snapshot
    staff_code_map: dict[str, str]  # original staff code -> joint staff id
    shift_by_code: dict[str, dict[str, Any]]
    week_index: int = 1


@dataclass(frozen=True)
class JointSnapshot:
    department_id: uuid.UUID
    start_date: date
    end_date: date
    problem: dict[str, Any]
    wards: tuple[WardSnapshotMeta, ...]
    # joint_staff_id -> (home_ward_id, home_ward_code, original_staff_code, staff_uuid)
    staff_origin: dict[str, tuple[uuid.UUID, str, str, uuid.UUID]]
    split_mode: str = "single_period"
    shift_catalog: dict[str, dict[str, Any]] = field(default_factory=dict)
    support_auth_fingerprint: str = ""
    ward_support_fingerprints: dict[uuid.UUID, str] = field(default_factory=dict)
    locked_oncall_scopes: dict[str, dict[str, str]] = field(default_factory=dict)
    unverified_historical_nights: tuple[dict[str, Any], ...] = ()


def compute_support_auth_fingerprint(rows: Sequence[Mapping[str, Any]]) -> str:
    """Deterministic SHA-256 over active staff_support_ward grants."""
    canonical = sorted(
        [
            str(r["id"]),
            str(r["staff_id"]),
            str(r["home_ward_id"]),
            str(r["support_ward_id"]),
        ]
        for r in rows
    )
    payload = json.dumps(canonical, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _remap_staff_selector(
    selector: dict[str, Any],
    code_map: dict[str, str],
    ward_joint_ids: list[str],
    *,
    scope_to_ward: bool,
) -> dict[str, Any]:
    out = copy.deepcopy(selector)
    if "ids" in out and isinstance(out["ids"], list):
        out["ids"] = [code_map[c] for c in out["ids"] if c in code_map]
    elif scope_to_ward:
        out["ids"] = list(ward_joint_ids)
    if "exclude_ids" in out and isinstance(out["exclude_ids"], list):
        out["exclude_ids"] = [code_map[c] for c in out["exclude_ids"] if c in code_map]
    return out


def _safe_rule_id(ward_code: str, rule_id: str, used: set[str]) -> str:
    prefix = f"{ward_code}-"
    base = f"{prefix}{rule_id}"[:60]
    candidate = base
    n = 1
    while candidate in used:
        suffix = f"-{n}"
        candidate = f"{base[: 64 - len(suffix)]}{suffix}"
        n += 1
    used.add(candidate)
    return candidate


def _validate_no_duplicate_employee_no(
    raw_staff_by_ward: Mapping[uuid.UUID, Sequence[Mapping[str, Any]]],
    ward_by_id: Mapping[uuid.UUID, Mapping[str, Any]],
) -> None:
    """P1-08: Reject joint solve when an active employee_no appears in multiple wards."""
    seen: dict[str, tuple[uuid.UUID, str]] = {}
    for wid, rows in raw_staff_by_ward.items():
        wcode = str(ward_by_id[wid]["code"])
        for s in rows:
            emp_no = str(s.get("employee_no") or "").strip()
            if not emp_no:
                continue
            prev = seen.get(emp_no)
            if prev is not None and prev[0] != wid:
                raise ApiError(
                    409,
                    "HR_IDENTITY_CONFLICT",
                    (
                        f"工号 {emp_no} 在病区 {prev[1]} 与 {wcode} 同时存在在册档案，"
                        "请先核对归档后再联合排班"
                    ),
                )
            seen[emp_no] = (wid, wcode)


def _date_ranges_from_dates(sorted_dates: Sequence[date]) -> list[dict[str, str]]:
    if not sorted_dates:
        return []
    ranges: list[dict[str, str]] = []
    run_start = sorted_dates[0]
    run_end = sorted_dates[0]
    for d in sorted_dates[1:]:
        if d == run_end + timedelta(days=1):
            run_end = d
        else:
            ranges.append({"start": run_start.isoformat(), "end": run_end.isoformat()})
            run_start = run_end = d
    ranges.append({"start": run_start.isoformat(), "end": run_end.isoformat()})
    return ranges


def _shift_signature(es: Mapping[str, Any], is_night: bool) -> tuple[Any, ...]:
    segs_sig = tuple(
        (str(seg["start"]), str(seg["end"]), int(seg.get("day_offset") or 0))
        for seg in (es.get("segments") or ())
    )
    return (
        str(es.get("state") or ""),
        str(es.get("slot") or "primary"),
        int(es.get("paid_minutes") or 0),
        tuple(sorted(str(t) for t in (es.get("tags") or ()))),
        es.get("site"),
        es.get("counts_as_rest_day"),
        es.get("counts_as_work_day"),
        segs_sig,
        bool(is_night),
    )


def _allocate_engine_shift_code(orig: str, used: set[str], *, prefer_orig: bool) -> str:
    if prefer_orig and len(orig) <= 16 and orig not in used:
        used.add(orig)
        return orig
    seq = 1
    while True:
        suffix = f".{seq}"
        cand = f"{orig[: 16 - len(suffix)]}{suffix}"
        if cand not in used:
            used.add(cand)
            return cand
        seq += 1


def _allocate_joint_shifts(
    ordered_ward_ids: Sequence[uuid.UUID],
    ward_by_id: Mapping[uuid.UUID, Mapping[str, Any]],
    shifts_by_ward: Mapping[uuid.UUID, Sequence[dict[str, Any]]],
    all_dates: Sequence[date],
) -> tuple[
    list[dict[str, Any]],
    dict[tuple[uuid.UUID, str], list[tuple[str, frozenset[date], dict[str, Any]]]],
    dict[str, dict[str, Any]],
    list[dict[str, Any]],
]:
    """P1-07: Preserve per-ward and per-season shift definitions without cross-ward overwrite."""
    # Group per-(wid, orig_code) into seasonal buckets across all_dates
    per_code_buckets: dict[
        str,
        list[tuple[uuid.UUID, dict[str, Any], list[date], dict[str, Any], bool, tuple[Any, ...]]],
    ] = {}
    for wid in ordered_ward_ids:
        for s in shifts_by_ward[wid]:
            orig = str(s["code"])
            is_night = bool(s.get("is_night") or "night" in (s.get("tags") or ()))
            buckets: dict[tuple[tuple[str, str, int], ...], list[date]] = {}
            bucket_es: dict[tuple[tuple[str, str, int], ...], dict[str, Any]] = {}
            for d in all_dates:
                es = engine_shift(s, on_date=d)
                segs_norm = _normalize_segments(es.get("segments"))
                es["segments"] = segs_norm
                bkey = tuple((x["start"], x["end"], x["day_offset"]) for x in segs_norm)
                buckets.setdefault(bkey, []).append(d)
                bucket_es.setdefault(bkey, es)
            for bkey, bdates in buckets.items():
                es = bucket_es[bkey]
                sig = _shift_signature(es, is_night)
                per_code_buckets.setdefault(orig, []).append((wid, s, bdates, es, is_night, sig))

    n_wards = len(ordered_ward_ids)
    used_codes: set[str] = {ONCALL_ONLY_CODE}
    combined_shifts: list[dict[str, Any]] = []
    ward_code_variants: dict[
        tuple[uuid.UUID, str], list[tuple[str, frozenset[date], dict[str, Any]]]
    ] = {}
    shift_catalog: dict[str, dict[str, Any]] = {}
    seasonal_rules: list[dict[str, Any]] = []
    all_dates_set = frozenset(all_dates)

    for orig in sorted(per_code_buckets):
        entries = per_code_buckets[orig]
        distinct_sigs = {e[5] for e in entries}
        covered_wards = {e[0] for e in entries}
        is_uniform_shared = (
            len(entries) == n_wards
            and len(covered_wards) == n_wards
            and len(distinct_sigs) == 1
            and all(len(e[2]) == len(all_dates) for e in entries)
        )
        if is_uniform_shared:
            first_wid, first_s, _bdates, first_es, first_night, _sig = entries[0]
            ecode = _allocate_engine_shift_code(orig, used_codes, prefer_orig=True)
            es_out = copy.deepcopy(first_es)
            es_out["code"] = ecode
            combined_shifts.append(es_out)
            cat_meta = {
                "orig_code": orig,
                "ward_id": None,
                "shift_version": first_s.get("version"),
                "segments": list(es_out.get("segments") or []),
                "paid_minutes": int(es_out.get("paid_minutes") or 0),
                "is_night": first_night,
                "slot": str(es_out.get("slot") or "primary"),
                "state": str(es_out.get("state") or "work"),
                "tags": sorted(str(t) for t in (es_out.get("tags") or ())),
            }
            shift_catalog[ecode] = cat_meta
            for wid, s_row, _bd, _es, _in, _sg in entries:
                per_w_meta = dict(cat_meta)
                per_w_meta["shift_version"] = s_row.get("version")
                ward_code_variants.setdefault((wid, orig), []).append(
                    (ecode, all_dates_set, per_w_meta)
                )
            continue

        # Non-uniform (ward-specific, private, or seasonal split):
        # Rest/leave shifts without work state can share if identical across participating wards,
        # otherwise disambiguate cleanly. Work/oncall variants get ward_id confinement!
        single_variant = len(entries) == 1
        for wid, s_row, bdates, es, is_night, _sig in entries:
            wcode = str(ward_by_id[wid]["code"])
            ecode = _allocate_engine_shift_code(orig, used_codes, prefer_orig=single_variant)
            es_out = copy.deepcopy(es)
            es_out["code"] = ecode
            if es_out.get("state") == "work":
                es_out["ward_id"] = wcode
            combined_shifts.append(es_out)
            cat_meta = {
                "orig_code": orig,
                "ward_id": str(wid),
                "shift_version": s_row.get("version"),
                "segments": list(es_out.get("segments") or []),
                "paid_minutes": int(es_out.get("paid_minutes") or 0),
                "is_night": is_night,
                "slot": str(es_out.get("slot") or "primary"),
                "state": str(es_out.get("state") or "work"),
                "tags": sorted(str(t) for t in (es_out.get("tags") or ())),
            }
            shift_catalog[ecode] = cat_meta
            bdates_set = frozenset(bdates)
            ward_code_variants.setdefault((wid, orig), []).append((ecode, bdates_set, cat_meta))

            # If this variant is valid only on a subset of horizon dates (seasonal split),
            # forbid it on all other horizon dates via a hard T03 deny rule.
            if bdates_set != all_dates_set:
                forbidden_dates = sorted(all_dates_set - bdates_set)
                safe_ecode = (
                    "".join(
                        ch if (ch.isascii() and (ch.isalnum() or ch in "_.:-")) else "_"
                        for ch in ecode
                    )
                    or "S"
                )
                seasonal_rules.append(
                    {
                        "id": f"{SEASON_SYSTEM_RULE_PREFIX}{wcode}-{safe_ecode}"[:60],
                        "template": "T03",
                        "priority": "hard",
                        "business_label": f"{wcode} 季节时段切换约束（{orig}）",
                        "params": {
                            "staff": {},
                            "shifts": {"codes": [ecode]},
                            "mode": "deny",
                            "ranges": _date_ranges_from_dates(forbidden_dates),
                        },
                    }
                )

    has_oncall = any(
        s.get("slot") in ("standby", "oncall_tier2", "oncall_tier3") for s in combined_shifts
    )
    if has_oncall and not any(s.get("code") == ONCALL_ONLY_CODE for s in combined_shifts):
        combined_shifts.append(
            {
                "code": ONCALL_ONLY_CODE,
                "display_name": "仅听班无主班",
                "state": "oncall_only",
                "counts_as_work_day": False,
                "counts_as_rest_day": False,
                "paid_minutes": 0,
            }
        )

    combined_shifts.sort(key=lambda s: str(s["code"]))
    return combined_shifts, ward_code_variants, shift_catalog, seasonal_rules


def _remap_shift_selector(
    selector: dict[str, Any],
    wid: uuid.UUID,
    ward_code_variants: Mapping[
        tuple[uuid.UUID, str], list[tuple[str, frozenset[date], dict[str, Any]]]
    ],
    *,
    support_wids: Sequence[uuid.UUID] = (),
    extra_codes: Sequence[str] = (),
) -> dict[str, Any]:
    out = copy.deepcopy(selector)
    if isinstance(out.get("codes"), list):
        mapped: list[str] = []
        for orig in out["codes"]:
            orig_s = str(orig)
            variants = ward_code_variants.get((wid, orig_s))
            if variants:
                for ecode, _bdates, _meta in variants:
                    if ecode not in mapped:
                        mapped.append(ecode)
            else:
                if orig_s not in mapped:
                    mapped.append(orig_s)
            for swid in support_wids:
                if swid == wid:
                    continue
                svariants = ward_code_variants.get((swid, orig_s))
                if not svariants:
                    continue
                for ecode, _bdates, meta in svariants:
                    if (
                        meta.get("state") == "work"
                        and not meta.get("is_historical_alias")
                        and ecode not in mapped
                    ):
                        mapped.append(ecode)
        for ecode in extra_codes:
            if ecode not in mapped:
                mapped.append(ecode)
        out["codes"] = mapped
    return out


def _pick_variant_code(
    wid: uuid.UUID,
    orig_code: str,
    on_date: date | None,
    ward_code_variants: Mapping[
        tuple[uuid.UUID, str], list[tuple[str, frozenset[date], dict[str, Any]]]
    ],
) -> str:
    variants = ward_code_variants.get((wid, orig_code))
    if not variants:
        return orig_code
    if on_date is not None:
        for ecode, bdates, _meta in variants:
            if on_date in bdates:
                return ecode
    return variants[0][0]


def _assemble_joint_problem(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    department_id: uuid.UUID,
    ordered_ward_ids: list[uuid.UUID],
    ward_by_id: dict[uuid.UUID, dict[str, Any]],
    ward_snaps: dict[uuid.UUID, Snapshot],
    ward_period_metas: list[tuple[uuid.UUID, dict[str, Any], int]],
    start_date: date,
    end_date: date,
    timezone: str,
    holidays: set[date],
    department_load_balance_enabled: bool,
    max_spread: int,
    split_mode: str,
    locked_oncall_scopes_map: dict[str, dict[str, str]] | None = None,
) -> JointSnapshot:
    support_rows = conn.execute(
        """
        SELECT id, staff_id, home_ward_id, support_ward_id
          FROM staff_support_ward
         WHERE tenant_id = %s
           AND department_id = %s
           AND revoked_at IS NULL
           AND home_ward_id = ANY(%s)
           AND support_ward_id = ANY(%s)
         ORDER BY id
        """,
        (tenant_id, department_id, ordered_ward_ids, ordered_ward_ids),
    ).fetchall()
    support_auth_fp = compute_support_auth_fingerprint(support_rows)
    ward_support_fps: dict[uuid.UUID, str] = {
        wid: compute_support_auth_fingerprint(
            [r for r in support_rows if r["home_ward_id"] == wid or r["support_ward_id"] == wid]
        )
        for wid in ordered_ward_ids
    }

    support_by_staff_uuid: dict[uuid.UUID, set[str]] = {}
    support_ward_uuids_by_staff: dict[uuid.UUID, set[uuid.UUID]] = {}
    supporters_to_ward: dict[uuid.UUID, set[uuid.UUID]] = {wid: set() for wid in ordered_ward_ids}
    for sr in support_rows:
        target_wid = sr["support_ward_id"]
        target_code = ward_by_id[target_wid]["code"]
        support_by_staff_uuid.setdefault(sr["staff_id"], set()).add(target_code)
        support_ward_uuids_by_staff.setdefault(sr["staff_id"], set()).add(target_wid)
        supporters_to_ward.setdefault(target_wid, set()).add(sr["staff_id"])

    raw_staff_by_ward: dict[uuid.UUID, list[dict[str, Any]]] = {}
    code_counts: dict[str, int] = {}
    for wid in ordered_ward_ids:
        st_rows = load_staff(conn, wid)
        raw_staff_by_ward[wid] = st_rows
        for s in st_rows:
            code_counts[s["code"]] = code_counts.get(s["code"], 0) + 1

    # P1-08: Reject duplicate active employee_no across participating wards
    _validate_no_duplicate_employee_no(raw_staff_by_ward, ward_by_id)

    all_dates = period_dates(start_date, end_date)
    shifts_by_ward: dict[uuid.UUID, list[dict[str, Any]]] = {
        wid: load_shift_types(conn, wid) for wid in ordered_ward_ids
    }
    combined_shifts, ward_code_variants, shift_catalog, seasonal_rules = _allocate_joint_shifts(
        ordered_ward_ids, ward_by_id, shifts_by_ward, all_dates
    )

    # R7-A Item 4: Preserve each ward's historical frozen shift aliases (HN1.* / HD1.*) with
    # ward-safe unique codes in combined_shifts, shift_catalog, and ward_code_variants so both
    # 7-day and 14-day joint snapshots retain exact historical night/day semantics without
    # UNKNOWN_SHIFT errors.
    used_joint_shift_codes = {str(s["code"]) for s in combined_shifts} | {ONCALL_ONLY_CODE}
    joint_hist_night_aliases: list[str] = []
    joint_hist_day_aliases: list[str] = []
    for wid in ordered_ward_ids:
        single_snap = ward_snaps[wid]
        for alias_code, meta in sorted(single_snap.historical_shift_aliases.items()):
            j_alias = _allocate_engine_shift_code(
                alias_code, used_joint_shift_codes, prefer_orig=True
            )
            es_out = copy.deepcopy(meta["shift"])
            es_out["code"] = j_alias
            combined_shifts.append(es_out)
            is_hist_night = bool(meta.get("is_night"))
            cat_meta: dict[str, Any] = {
                "orig_code": str(meta.get("orig_code") or alias_code),
                "ward_id": str(wid),
                "shift_version": None,
                "segments": list(es_out.get("segments") or []),
                "paid_minutes": int(es_out.get("paid_minutes") or 0),
                "is_night": is_hist_night,
                "slot": str(es_out.get("slot") or "primary"),
                "state": str(es_out.get("state") or "work"),
                "tags": sorted(str(t) for t in (es_out.get("tags") or ())),
                "is_historical_alias": True,
            }
            shift_catalog[j_alias] = cat_meta
            ward_code_variants[(wid, alias_code)] = [(j_alias, frozenset(), cat_meta)]
            if is_hist_night:
                joint_hist_night_aliases.append(j_alias)
            else:
                joint_hist_day_aliases.append(j_alias)
    if joint_hist_night_aliases or joint_hist_day_aliases:
        combined_shifts.sort(key=lambda s: str(s["code"]))

    # First pass over staff to build guaranteed-unique joint IDs and mentor lookup
    used_jids: set[str] = set()
    code_map_by_ward: dict[uuid.UUID, dict[str, str]] = {}
    ward_joint_ids_by_ward: dict[uuid.UUID, list[str]] = {}
    jid_by_staff_uuid: dict[uuid.UUID, str] = {}
    mentor_staff_uuids: set[uuid.UUID] = set()
    intern_staff_uuids: set[uuid.UUID] = set()
    staff_origin: dict[str, tuple[uuid.UUID, str, str, uuid.UUID]] = {}
    combined_wards: list[dict[str, Any]] = []
    combined_staff: list[dict[str, Any]] = []

    for wid in ordered_ward_ids:
        w = ward_by_id[wid]
        wcode: str = w["code"]
        combined_wards.append({"id": wcode, "display_name": w["name"]})

        code_map: dict[str, str] = {}
        ward_joint_ids: list[str] = []
        for s in raw_staff_by_ward[wid]:
            orig = str(s["code"])
            base_jid = orig if code_counts[orig] == 1 else f"{wcode}:{orig}"[:64]
            jid = base_jid
            seq = 1
            while jid in used_jids:
                suffix = f":{seq}"
                jid = f"{base_jid[: 64 - len(suffix)]}{suffix}"
                seq += 1
            used_jids.add(jid)
            code_map[orig] = jid
            ward_joint_ids.append(jid)
            jid_by_staff_uuid[s["id"]] = jid
            staff_origin[jid] = (wid, wcode, orig, s["id"])
            is_non_cov = bool(set(s.get("labels") or ()) & NON_COVERAGE_LABELS)
            if is_non_cov:
                intern_staff_uuids.add(s["id"])
            elif s.get("mentor_qualified"):
                mentor_staff_uuids.add(s["id"])

            es = engine_staff(s)
            es["id"] = jid
            es["home_ward_id"] = wcode
            sup_codes = sorted(support_by_staff_uuid.get(s["id"], set()) - {wcode})
            if sup_codes:
                es["support_ward_ids"] = sup_codes
            combined_staff.append(es)
        code_map_by_ward[wid] = code_map
        ward_joint_ids_by_ward[wid] = ward_joint_ids

    combined_rules: list[dict[str, Any]] = []
    combined_fixed: list[dict[str, Any]] = []
    combined_oncall_fixed: list[dict[str, Any]] = []
    combined_tail: list[dict[str, Any]] = []
    combined_oncall_tail: list[dict[str, Any]] = []
    combined_external_nights: list[dict[str, Any]] = []
    combined_unverified_nights: list[dict[str, Any]] = []
    combined_replaced_ids: set[str] = set()
    seen_ext_night_keys: set[tuple[str, str]] = set()
    seen_ext_night_mirrors: set[
        tuple[str, str, str, str, str, tuple[tuple[str, str, int], ...]]
    ] = set()
    seen_unverified_keys: set[tuple[str, str]] = set()

    def _ext_mirror_key(
        jid_val: str,
        work_iso: str,
        slot_str: str,
        scope_str: str,
        shift_code_str: str,
        raw_segs: Any,
    ) -> tuple[str, str, str, str, str, tuple[tuple[str, str, int], ...]] | None:
        if not scope_str or not shift_code_str:
            return None
        norm = _normalize_external_segments(raw_segs)
        if not norm:
            return None
        seg_sig = tuple(
            (str(sg["start"])[:5], str(sg["end"])[:5], int(sg.get("day_offset") or 0))
            for sg in norm
        )
        return (jid_val, work_iso, slot_str, scope_str, shift_code_str, seg_sig)

    combined_tail_index: dict[tuple[str, str], int] = {}
    staff_night_ecodes_by_jid: dict[str, list[str]] = {}
    max_joint_night_interval = 48
    all_joint_period_ids = {str(p_week["id"]) for _wid, p_week, _widx in ward_period_metas}
    combined_ledgers: dict[str, dict[str, int]] = {}
    emergency_allow_t2_t3 = False
    enforce_overlap = False
    used_rule_ids: set[str] = set()

    for s_rule in seasonal_rules:
        rule = copy.deepcopy(s_rule)
        rule["id"] = _safe_rule_id("SEASON", str(rule["id"]), used_rule_ids)
        combined_rules.append(rule)

    ward_work_ecodes: dict[uuid.UUID, list[str]] = {wid: [] for wid in ordered_ward_ids}
    ward_night_ecodes: dict[uuid.UUID, set[str]] = {wid: set() for wid in ordered_ward_ids}
    ward_high_risk_ecodes: dict[uuid.UUID, set[str]] = {wid: set() for wid in ordered_ward_ids}
    ward_tier2_ecodes: dict[uuid.UUID, set[str]] = {wid: set() for wid in ordered_ward_ids}
    ward_tier3_ecodes: dict[uuid.UUID, set[str]] = {wid: set() for wid in ordered_ward_ids}
    for (v_wid, _orig), variants in ward_code_variants.items():
        for ecode, _bdates, meta in variants:
            if meta.get("is_historical_alias"):
                if meta.get("is_night"):
                    ward_night_ecodes[v_wid].add(ecode)
                continue
            if (
                meta.get("state") == "work"
                and meta.get("slot") == "primary"
                and ecode not in ward_work_ecodes[v_wid]
            ):
                ward_work_ecodes[v_wid].append(ecode)
            if meta.get("is_night"):
                ward_night_ecodes[v_wid].add(ecode)
            if "high_risk" in (meta.get("tags") or ()):
                ward_high_risk_ecodes[v_wid].add(ecode)
            if meta.get("slot") == "oncall_tier2":
                ward_tier2_ecodes[v_wid].add(ecode)
            if meta.get("slot") == "oncall_tier3":
                ward_tier3_ecodes[v_wid].add(ecode)
    for v_wid in ward_work_ecodes:
        ward_work_ecodes[v_wid].sort()

    for wid in ordered_ward_ids:
        w = ward_by_id[wid]
        wcode = str(w["code"])
        single_snap = ward_snaps[wid]
        code_map = code_map_by_ward[wid]
        ward_joint_ids = ward_joint_ids_by_ward[wid]
        shift_by_code = {s["code"]: s for s in shifts_by_ward[wid]}

        # Authorized cross-ward qualified mentors who can support this ward
        ext_mentor_jids = sorted(
            jid_by_staff_uuid[sid]
            for sid in supporters_to_ward.get(wid, set())
            if sid in mentor_staff_uuids and sid in jid_by_staff_uuid
        )

        for raw_rule in single_snap.problem.get("rules", []):
            rule = copy.deepcopy(raw_rule)
            tmpl = str(rule.get("template", ""))
            orig_rid = str(rule["id"])
            is_system_rule = orig_rid in single_snap.system_rule_ids
            # P0-06, R3-A Item 2, R4-A P0-1, R7-A Item 4: Replace ONLY genuine system-generated
            # governance & historical-alias deny rules (via single_snap.system_rule_ids, NEVER
            # by prefix alone so legacy user hard rules named `gov-restrict-*` are preserved!).
            if is_system_rule and (
                (tmpl == "T08" and orig_rid.startswith("gov-mentor-capacity"))
                or orig_rid.startswith("gov-restrict-")
                or orig_rid.startswith("gov-independent-duty")
                or orig_rid.startswith("gov-night-interval")
                or orig_rid.startswith("gov-monthly-night-max")
                or orig_rid.startswith("gov-consecutive-night-max")
                or orig_rid.startswith("gov-hist-night-deny")
                or orig_rid.startswith("gov-hist-day-deny")
            ):
                continue
            rule["id"] = _safe_rule_id(wcode, orig_rid, used_rule_ids)
            params = rule.get("params") or {}

            # Remap StaffSelector fields first so we know which wards the rule's staff may serve
            if tmpl == "T02":
                params["ward_id"] = wcode
                if isinstance(params.get("staff"), dict):
                    params["staff"] = _remap_staff_selector(
                        params["staff"], code_map, ward_joint_ids, scope_to_ward=False
                    )
            else:
                for field_name, kind in RAW_SELECTOR_FIELDS.get(tmpl, {}).items():
                    if kind is not StaffSelector:
                        continue
                    sel = params.get(field_name)
                    if isinstance(sel, dict):
                        params[field_name] = _remap_staff_selector(
                            sel, code_map, ward_joint_ids, scope_to_ward=True
                        )
                    else:
                        params[field_name] = {"ids": list(ward_joint_ids)}
                # Allow authorized external mentors to mentor interns in this service ward (T08)
                if tmpl == "T08" and params.get("mode") == "mentor":
                    params["ward_id"] = wcode
                    if (
                        ext_mentor_jids
                        and isinstance(params.get("staff_b"), dict)
                        and isinstance(params["staff_b"].get("ids"), list)
                    ):
                        b_ids = list(params["staff_b"]["ids"])
                        for m_jid in ext_mentor_jids:
                            if m_jid not in b_ids:
                                b_ids.append(m_jid)
                        params["staff_b"]["ids"] = b_ids

            # P1-07: For staff-scoped rules (not ward-scoped T02/T08-mentor), expand shift
            # aliases across all wards those staff are authorized to support.
            rule_support_wids: list[uuid.UUID] = []
            extra_shift_codes: list[str] = []
            if tmpl != "T02" and not (tmpl == "T08" and params.get("mode") == "mentor"):
                staff_sel = params.get("staff")
                if isinstance(staff_sel, dict) and isinstance(staff_sel.get("ids"), list):
                    selected_jids = [str(j) for j in staff_sel["ids"]]
                else:
                    selected_jids = list(ward_joint_ids)
                sup_set: set[uuid.UUID] = set()
                for jid in selected_jids:
                    ori = staff_origin.get(jid)
                    if ori is not None:
                        sup_set.update(support_ward_uuids_by_staff.get(ori[3], ()))
                sup_set.discard(wid)
                rule_support_wids = sorted(sup_set)
                if rule_support_wids and is_system_rule:
                    extra_set: set[str] = set()
                    if orig_rid.startswith("gov-restrict-"):
                        for swid in rule_support_wids:
                            extra_set.update(ward_night_ecodes[swid])
                            extra_set.update(ward_high_risk_ecodes[swid])
                            extra_set.update(ward_tier2_ecodes[swid])
                    elif orig_rid == "gov-independent-duty":
                        for swid in rule_support_wids:
                            extra_set.update(ward_night_ecodes[swid])
                            extra_set.update(ward_tier2_ecodes[swid])
                            extra_set.update(ward_tier3_ecodes[swid])
                    elif orig_rid in (
                        "gov-night-interval",
                        "gov-monthly-night-max",
                        "gov-consecutive-night-max",
                    ):
                        for swid in rule_support_wids:
                            extra_set.update(ward_night_ecodes[swid])
                    extra_shift_codes = sorted(extra_set)

            # Remap ShiftSelector fields
            for field_name, kind in RAW_SELECTOR_FIELDS.get(tmpl, {}).items():
                if kind is ShiftSelector and isinstance(params.get(field_name), dict):
                    params[field_name] = _remap_shift_selector(
                        params[field_name],
                        wid,
                        ward_code_variants,
                        support_wids=rule_support_wids,
                        extra_codes=extra_shift_codes if field_name == "shifts" else (),
                    )
            if tmpl == "T05" and isinstance(params.get("steps"), list):
                params["steps"] = [
                    _remap_shift_selector(
                        st, wid, ward_code_variants, support_wids=rule_support_wids
                    )
                    if isinstance(st, dict)
                    else st
                    for st in params["steps"]
                ]
            if tmpl == "T13" and isinstance(params.get("steps"), list):
                params["steps"] = [
                    _remap_shift_selector(
                        st, wid, ward_code_variants, support_wids=rule_support_wids
                    )
                    if isinstance(st, dict)
                    else st
                    for st in params["steps"]
                ]

            rule["params"] = params
            combined_rules.append(rule)

        # R3-A Item 2: Build pregnancy/lactation restriction rules directly from active DB
        # restriction windows across ALL serviceable wards (even if home ward has no night shifts).
        ordered_ward_set = set(ordered_ward_ids)
        home_preg_on = bool(
            single_snap.governance_effective.get("pregnancy_prohibition_enabled", True)
        )
        restriction_rows = conn.execute(
            """
            SELECT staff_code, start_date, end_date
              FROM effective_ward_restriction_windows(%s, %s, %s)
            """,
            (wid, start_date, end_date),
        ).fetchall()
        per_staff_idx: dict[str, int] = {}
        for rrow in restriction_rows:
            scode = str(rrow["staff_code"])
            jid = code_map.get(scode)
            if jid is None:
                continue
            ori = staff_origin.get(jid)
            sup_wids = (
                (support_ward_uuids_by_staff.get(ori[3], set()) & ordered_ward_set)
                if ori is not None
                else set()
            )
            serviceable_wids = sorted({wid} | sup_wids)
            banned_ecodes: set[str] = set()
            for swid in serviceable_wids:
                sw_preg_on = bool(
                    ward_snaps[swid].governance_effective.get("pregnancy_prohibition_enabled", True)
                )
                if home_preg_on or sw_preg_on:
                    banned_ecodes.update(ward_night_ecodes[swid])
                    banned_ecodes.update(ward_high_risk_ecodes[swid])
                    banned_ecodes.update(ward_tier2_ecodes[swid])
            if not banned_ecodes:
                continue
            idx = per_staff_idx.get(scode, 0) + 1
            per_staff_idx[scode] = idx
            combined_rules.append(
                {
                    "id": _safe_rule_id(wcode, f"gov-restrict-{scode[:44]}-{idx}", used_rule_ids),
                    "template": "T03",
                    "priority": "hard",
                    "business_label": "受限班次禁排",
                    "params": {
                        "staff": {"ids": [jid]},
                        "shifts": {"codes": sorted(banned_ecodes)},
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

        # Also emit independent-duty bans directly across serviceable wards even if home ward
        # has no night/tier2/tier3 shifts.
        home_indep_on = bool(
            single_snap.governance_effective.get("independent_duty_check_enabled", True)
        )
        non_indep_staff = [
            s for s in raw_staff_by_ward[wid] if set(s.get("labels") or ()) & NON_INDEPENDENT_LABELS
        ]
        if non_indep_staff:
            indep_by_banned: dict[tuple[str, ...], list[str]] = {}
            for s in non_indep_staff:
                jid = code_map.get(str(s["code"]))
                if jid is None:
                    continue
                sup_wids = support_ward_uuids_by_staff.get(s["id"], set()) & ordered_ward_set
                banned_indep: set[str] = set()
                for swid in sorted({wid} | sup_wids):
                    sw_indep_on = bool(
                        ward_snaps[swid].governance_effective.get(
                            "independent_duty_check_enabled", True
                        )
                    )
                    if home_indep_on or sw_indep_on:
                        banned_indep.update(ward_night_ecodes[swid])
                        banned_indep.update(ward_tier2_ecodes[swid])
                        banned_indep.update(ward_tier3_ecodes[swid])
                if banned_indep:
                    indep_by_banned.setdefault(tuple(sorted(banned_indep)), []).append(jid)
            for b_codes, jids in indep_by_banned.items():
                combined_rules.append(
                    {
                        "id": _safe_rule_id(wcode, "gov-independent-duty", used_rule_ids),
                        "template": "T03",
                        "priority": "hard",
                        "business_label": "无独立值班资质禁排夜班及听班",
                        "params": {
                            "staff": {"ids": sorted(jids)},
                            "shifts": {"codes": list(b_codes)},
                            "mode": "deny",
                        },
                    }
                )

        # R4-A P0-1: Emit night governance rules (48h interval, monthly night cap, consecutive
        # night max) for EVERY staff member who can serve in any ward with night shifts,
        # including regular nurses from day-only home wards floating to night-bearing wards!
        night_gov_groups: dict[tuple[tuple[str, ...], int, int, int], list[str]] = {}
        ward_max_interval = 0
        for s in raw_staff_by_ward[wid]:
            jid = code_map.get(str(s["code"]))
            if jid is None:
                continue
            sup_wids = support_ward_uuids_by_staff.get(s["id"], set()) & ordered_ward_set
            serviceable_wids = sorted({wid} | sup_wids)
            night_wids = [swid for swid in serviceable_wids if ward_night_ecodes[swid]]
            gov_wids = [swid for swid in serviceable_wids if ward_snaps[swid].has_governance_config]
            if not night_wids or not gov_wids:
                continue
            staff_nights = sorted({ec for swid in night_wids for ec in ward_night_ecodes[swid]})
            eff_interval = max(
                int(ward_snaps[swid].governance_effective.get("night_interval_hours", 48))
                for swid in gov_wids
            )
            eff_monthly_max = min(
                int(ward_snaps[swid].governance_effective.get("monthly_night_max", 8))
                for swid in gov_wids
            )
            eff_consec_max = min(
                int(ward_snaps[swid].governance_effective.get("consecutive_night_max", 3))
                for swid in gov_wids
            )
            ward_max_interval = max(ward_max_interval, eff_interval)
            max_joint_night_interval = max(max_joint_night_interval, eff_interval)
            staff_night_ecodes_by_jid[jid] = staff_nights
            night_gov_groups.setdefault(
                (tuple(staff_nights), eff_interval, eff_monthly_max, eff_consec_max), []
            ).append(jid)

        for (n_codes, n_interval, n_monthly_max, n_consec_max), jids in night_gov_groups.items():
            sorted_jids = sorted(jids)
            codes_list = list(n_codes)
            combined_rules.append(
                {
                    "id": _safe_rule_id(wcode, "gov-night-interval", used_rule_ids),
                    "template": "T05",
                    "priority": "hard",
                    "business_label": f"夜班间隔不少于{n_interval}小时",
                    "params": {
                        "staff": {"ids": sorted_jids},
                        "kind": "min_shift_interval",
                        "shifts": {"codes": codes_list},
                        "min_interval_hours": n_interval,
                    },
                }
            )
            combined_rules.append(
                {
                    "id": _safe_rule_id(wcode, "gov-monthly-night-max", used_rule_ids),
                    "template": "T06",
                    "priority": "hard",
                    "business_label": f"自然月有效夜班上限（{n_monthly_max}个）",
                    "params": {
                        "staff": {"ids": sorted_jids},
                        "basis": "shifts",
                        "shifts": {"codes": codes_list},
                        "window": "month",
                        "max": n_monthly_max,
                        "include_external_published_nights": True,
                    },
                }
            )
            combined_rules.append(
                {
                    "id": _safe_rule_id(wcode, "gov-consecutive-night-max", used_rule_ids),
                    "template": "T07",
                    "priority": "hard",
                    "business_label": f"连续夜班上限（{n_consec_max}天）",
                    "params": {
                        "staff": {"ids": sorted_jids},
                        "shifts": {"codes": codes_list},
                        "max_run": n_consec_max,
                    },
                }
            )

        # P0-06: Unified service-ward mentor capacity rule counting ALL interns (local + external
        # supporters) against ALL qualified mentors (local + external supporters) serving in `wid`.
        service_intern_jids = sorted(
            {
                jid_by_staff_uuid[s["id"]]
                for s in raw_staff_by_ward[wid]
                if s["id"] in intern_staff_uuids and s["id"] in jid_by_staff_uuid
            }
            | {
                jid_by_staff_uuid[sid]
                for sid in supporters_to_ward.get(wid, set())
                if sid in intern_staff_uuids and sid in jid_by_staff_uuid
            }
        )
        service_mentor_jids = sorted(
            {
                jid_by_staff_uuid[s["id"]]
                for s in raw_staff_by_ward[wid]
                if s["id"] in mentor_staff_uuids and s["id"] in jid_by_staff_uuid
            }
            | {
                jid_by_staff_uuid[sid]
                for sid in supporters_to_ward.get(wid, set())
                if sid in mentor_staff_uuids and sid in jid_by_staff_uuid
            }
        )
        w_work_ecodes = ward_work_ecodes.get(wid, [])
        if service_intern_jids and w_work_ecodes:
            mentor_cap = int(single_snap.governance_effective.get("mentor_capacity", 1))
            combined_rules.append(
                {
                    "id": _safe_rule_id(wcode, "gov-mentor-capacity", used_rule_ids),
                    "template": "T08",
                    "priority": "hard",
                    "business_label": f"带教容量（1师最多带{mentor_cap}名实习生）",
                    "allow_empty": True,
                    "params": {
                        "ward_id": wcode,
                        "staff_a": {"ids": service_intern_jids},
                        "staff_b": {"ids": service_mentor_jids},
                        "shifts": {"codes": w_work_ecodes},
                        "mode": "mentor",
                        "max_mentees_per_mentor": mentor_cap,
                    },
                }
            )

        # Remap fixed primary cells
        for fx in single_snap.problem.get("fixed", []):
            jid = code_map.get(str(fx["staff_id"]))
            if jid is None:
                continue
            item = dict(fx)
            item["staff_id"] = jid
            fx_date = date.fromisoformat(str(fx["date"]))
            orig_sc = str(fx["shift_code"])
            item["shift_code"] = _pick_variant_code(wid, orig_sc, fx_date, ward_code_variants)
            shift_meta = shift_by_code.get(orig_sc)
            if shift_meta and shift_meta.get("state") == "work":
                item["ward_id"] = wcode
            combined_fixed.append(item)

        # Remap fixed on-call cells (P0-02)
        for ocfx in single_snap.problem.get("oncall_fixed", []):
            jid = code_map.get(str(ocfx["staff_id"]))
            if jid is None:
                continue
            item = dict(ocfx)
            item["staff_id"] = jid
            oc_date = date.fromisoformat(str(ocfx["date"]))
            orig_sc = str(ocfx["shift_code"])
            item["shift_code"] = _pick_variant_code(wid, orig_sc, oc_date, ward_code_variants)
            combined_oncall_fixed.append(item)

        # Remap history (tail, oncall_tail, external_published_nights, ledgers)
        hist = single_snap.problem.get("history") or {}
        for tail_item in hist.get("tail", []):
            jid = code_map.get(str(tail_item["staff_id"]))
            if jid is not None:
                orig_sc = str(tail_item["shift_code"])
                mapped_sc = _pick_variant_code(wid, orig_sc, None, ward_code_variants)
                tkey = (jid, str(tail_item["date"]))
                combined_tail_index[tkey] = len(combined_tail)
                combined_tail.append(dict(tail_item) | {"staff_id": jid, "shift_code": mapped_sc})
        for oc_tail_item in hist.get("oncall_tail", []):
            jid = code_map.get(str(oc_tail_item["staff_id"]))
            if jid is not None:
                orig_sc = str(oc_tail_item["shift_code"])
                mapped_sc = _pick_variant_code(wid, orig_sc, None, ward_code_variants)
                combined_oncall_tail.append(
                    dict(oc_tail_item) | {"staff_id": jid, "shift_code": mapped_sc}
                )
        for ext_item in hist.get("external_published_nights", []):
            jid = code_map.get(str(ext_item["staff_id"]))
            if jid is not None:
                aid = str(ext_item["assignment_id"])
                work_iso = str(ext_item["date"])
                slot_str = str(ext_item.get("slot") or "primary")
                eff_scope = str(
                    ext_item.get("service_scope_id") or ext_item.get("source_ward_id") or ""
                )
                mkey = _ext_mirror_key(
                    jid,
                    work_iso,
                    slot_str,
                    eff_scope,
                    str(ext_item.get("shift_code") or ""),
                    ext_item.get("segments"),
                )
                if (jid, aid) not in seen_ext_night_keys and (
                    mkey is None or mkey not in seen_ext_night_mirrors
                ):
                    seen_ext_night_keys.add((jid, aid))
                    if mkey is not None:
                        seen_ext_night_mirrors.add(mkey)
                    combined_external_nights.append(dict(ext_item) | {"staff_id": jid})
        for unv_item in single_snap.unverified_historical_nights:
            jid = code_map.get(str(unv_item["staff_id"]))
            if jid is not None:
                aid = str(unv_item["assignment_id"])
                if (jid, aid) not in seen_unverified_keys:
                    seen_unverified_keys.add((jid, aid))
                    combined_unverified_nights.append(dict(unv_item) | {"staff_id": jid})
        combined_replaced_ids.update(hist.get("replaced_assignment_ids", []))
        # If day-only home ward had no governance config (or narrower night_interval_hours),
        # load its staff's external published nights directly now that they have night rules.
        home_loaded_interval = (
            int(single_snap.governance_effective.get("night_interval_hours", 48))
            if single_snap.has_governance_config
            else 0
        )
        if ward_max_interval > 0 and (
            not single_snap.has_governance_config or ward_max_interval > home_loaded_interval
        ):
            extra_ext, extra_rep, extra_unv = _external_published_nights(
                conn,
                wid,
                {"id": wid, "start_date": start_date, "end_date": end_date},
                set(code_map),
                ward_max_interval,
                replaced_period_ids=all_joint_period_ids,
            )
            combined_replaced_ids.update(extra_rep)
            for ext_item in extra_ext:
                jid = code_map.get(str(ext_item["staff_id"]))
                if jid is not None:
                    aid = str(ext_item["assignment_id"])
                    work_iso = str(ext_item["date"])
                    slot_str = str(ext_item.get("slot") or "primary")
                    eff_scope = str(
                        ext_item.get("service_scope_id") or ext_item.get("source_ward_id") or ""
                    )
                    mkey = _ext_mirror_key(
                        jid,
                        work_iso,
                        slot_str,
                        eff_scope,
                        str(ext_item.get("shift_code") or ""),
                        ext_item.get("segments"),
                    )
                    if (jid, aid) not in seen_ext_night_keys and (
                        mkey is None or mkey not in seen_ext_night_mirrors
                    ):
                        seen_ext_night_keys.add((jid, aid))
                        if mkey is not None:
                            seen_ext_night_mirrors.add(mkey)
                        combined_external_nights.append(dict(ext_item) | {"staff_id": jid})
            for unv_item in extra_unv:
                jid = code_map.get(str(unv_item["staff_id"]))
                if jid is not None:
                    aid = str(unv_item["assignment_id"])
                    if (jid, aid) not in seen_unverified_keys:
                        seen_unverified_keys.add((jid, aid))
                        combined_unverified_nights.append(dict(unv_item) | {"staff_id": jid})
        for lkey, balances_map in (hist.get("ledgers") or {}).items():
            dest = combined_ledgers.setdefault(lkey, {})
            for orig_code, val in balances_map.items():
                if orig_code in code_map:
                    dest[code_map[orig_code]] = val

        if single_snap.problem.get("emergency_allow_tier2_tier3"):
            emergency_allow_t2_t3 = True
        if single_snap.problem.get("enforce_segment_overlap"):
            enforce_overlap = True

    # P2-B: Isolate ward-private non-work shifts (e.g. private rest/leave codes) so other
    # wards' staff cannot be assigned an unknown rest/leave shift during joint solve.
    for ecode, cat in sorted(shift_catalog.items()):
        if cat.get("ward_id") is None or cat.get("state") == "work":
            continue
        owner_wid = uuid.UUID(str(cat["ward_id"]))
        owner_wcode = str(ward_by_id[owner_wid]["code"])
        other_jids = [
            jid
            for w_id, jids in ward_joint_ids_by_ward.items()
            if w_id != owner_wid
            for jid in jids
        ]
        if not other_jids:
            continue
        safe_ecode = (
            "".join(
                ch if (ch.isascii() and (ch.isalnum() or ch in "_.:-")) else "_" for ch in ecode
            )
            or "S"
        )
        combined_rules.append(
            {
                "id": _safe_rule_id(owner_wcode, f"priv-nonwork-{safe_ecode}", used_rule_ids),
                "template": "T03",
                "priority": "hard",
                "business_label": f"{owner_wcode} 私有非在岗班种隔离（{cat['orig_code']}）",
                "params": {
                    "staff": {"ids": other_jids},
                    "shifts": {"codes": [ecode]},
                    "mode": "deny",
                },
            }
        )

    if joint_hist_night_aliases:
        combined_rules.append(
            {
                "id": _safe_rule_id("HIST", "gov-hist-night-deny", used_rule_ids),
                "template": "T03",
                "priority": "hard",
                "business_label": "历史冻结夜班占位禁排",
                "params": {
                    "staff": {},
                    "shifts": {"codes": sorted(joint_hist_night_aliases)},
                    "mode": "deny",
                },
            }
        )
    if joint_hist_day_aliases:
        combined_rules.append(
            {
                "id": _safe_rule_id("HIST", "gov-hist-day-deny", used_rule_ids),
                "template": "T03",
                "priority": "hard",
                "business_label": "历史冻结白班占位禁排",
                "params": {
                    "staff": {},
                    "shifts": {"codes": sorted(joint_hist_day_aliases)},
                    "mode": "deny",
                },
            }
        )

    if department_load_balance_enabled:
        combined_rules.append(
            {
                "id": _safe_rule_id("DEPT", "load-balance", used_rule_ids),
                "template": "T14",
                "priority": "dept_balance",
                "business_label": "大科内各病区负荷均衡",
                "params": {
                    "ward_ids": [w["id"] for w in combined_wards],
                    "shifts": {"states": ["work"]},
                    "max_spread": max_spread,
                },
            }
        )

    # R4-A P0-1: Also check published_support_staff_night_audit on target wards so historical
    # external-support nights published only on the target ward (not yet on home ward) are
    # never missed, and backfill pre-horizon primary nights into combined_tail for T07.
    if staff_night_ecodes_by_jid:
        margin_days = math.ceil(max_joint_night_interval / 24) + 2
        first_month_start = start_date.replace(day=1)
        last_month_end = date(
            end_date.year, end_date.month, calendar.monthrange(end_date.year, end_date.month)[1]
        )
        audit_start = min(first_month_start, start_date - timedelta(days=margin_days))
        audit_end = max(last_month_end, end_date + timedelta(days=margin_days))
        for wid in ordered_ward_ids:
            if not supporters_to_ward.get(wid) or not ward_night_ecodes[wid]:
                continue
            sup_rows = conn.execute(
                """
                SELECT staff_id, assignment_id, work_date, shift_code, slot, segments,
                       service_scope_id, source_ward_id, source_period_id, source_version,
                       night_status
                  FROM published_support_staff_night_audit(%s, %s, %s)
                """,
                (wid, audit_start, audit_end),
            ).fetchall()
            for srow in sup_rows:
                jid = jid_by_staff_uuid.get(srow["staff_id"])
                if jid is None or jid not in staff_night_ecodes_by_jid:
                    continue
                aid = str(srow["assignment_id"])
                source_pid = (
                    str(srow["source_period_id"]) if srow["source_period_id"] is not None else None
                )
                if source_pid is not None and source_pid in all_joint_period_ids:
                    combined_replaced_ids.add(aid)
                    continue
                status = str(srow.get("night_status") or "true")
                if status == "unknown":
                    if (jid, aid) not in seen_unverified_keys:
                        seen_unverified_keys.add((jid, aid))
                        combined_unverified_nights.append(
                            {
                                "assignment_id": aid,
                                "staff_id": jid,
                                "date": srow["work_date"].isoformat(),
                                "shift_code": str(srow["shift_code"]),
                                "slot": str(srow["slot"] or "primary"),
                                "source_ward_id": (
                                    str(srow["source_ward_id"])
                                    if srow["source_ward_id"] is not None
                                    else None
                                ),
                                "source_period_id": source_pid,
                                "source_version": int(srow["source_version"] or 1),
                            }
                        )
                    continue
                work_iso = srow["work_date"].isoformat()
                slot_str = str(srow["slot"] or "primary")
                norm_segs = _normalize_external_segments(srow["segments"])
                eff_scope = str(srow.get("service_scope_id") or srow.get("source_ward_id") or "")
                mkey = _ext_mirror_key(
                    jid,
                    work_iso,
                    slot_str,
                    eff_scope,
                    str(srow["shift_code"] or ""),
                    norm_segs,
                )
                if (jid, aid) in seen_ext_night_keys or (
                    mkey is not None and mkey in seen_ext_night_mirrors
                ):
                    continue
                seen_ext_night_keys.add((jid, aid))
                if mkey is not None:
                    seen_ext_night_mirrors.add(mkey)
                ext_entry: dict[str, Any] = {
                    "assignment_id": aid,
                    "staff_id": jid,
                    "date": work_iso,
                    "shift_code": str(srow["shift_code"]),
                    "slot": slot_str,
                    "segments": norm_segs,
                    "source_version": int(srow["source_version"] or 1),
                }
                if srow["source_ward_id"] is not None:
                    ext_entry["source_ward_id"] = str(srow["source_ward_id"])
                if source_pid is not None:
                    ext_entry["source_period_id"] = source_pid
                combined_external_nights.append(ext_entry)

        def _resolve_joint_ext_night_code(
            ext_item: Mapping[str, Any],
            jid_val: str,
            n_codes_list: Sequence[str],
        ) -> str:
            ext_sc = str(ext_item.get("shift_code") or "")
            n_set = set(n_codes_list)
            raw_src_wid = ext_item.get("source_ward_id")
            if raw_src_wid and ext_sc:
                try:
                    src_uuid = uuid.UUID(str(raw_src_wid))
                except ValueError:
                    src_uuid = None
                if src_uuid is not None:
                    for ecode, _bdates, meta in ward_code_variants.get((src_uuid, ext_sc), ()):
                        if ecode in n_set or bool(meta.get("is_night")):
                            return ecode
            ori_info = staff_origin.get(jid_val)
            if ori_info is not None and ext_sc:
                home_wid_u = ori_info[0]
                for ecode, _bdates, meta in ward_code_variants.get((home_wid_u, ext_sc), ()):
                    if ecode in n_set or bool(meta.get("is_night")):
                        return ecode
            if ext_sc:
                if ext_sc in n_set:
                    return ext_sc
                for ecode in n_codes_list:
                    if str((shift_catalog.get(ecode) or {}).get("orig_code") or "") == ext_sc:
                        return ecode
            return n_codes_list[0]

        hist_first = start_date - timedelta(days=MAX_HISTORY_DAYS)
        for ext_item in combined_external_nights:
            if str(ext_item.get("slot") or "primary") != "primary":
                continue
            ext_aid = str(ext_item.get("assignment_id") or "")
            if ext_aid in combined_replaced_ids:
                continue
            ext_day = date.fromisoformat(str(ext_item["date"]))
            if not (hist_first <= ext_day < start_date):
                continue
            jid = str(ext_item["staff_id"])
            n_codes = staff_night_ecodes_by_jid.get(jid)
            if not n_codes:
                continue
            resolved_night = _resolve_joint_ext_night_code(ext_item, jid, n_codes)
            tkey = (jid, str(ext_item["date"]))
            existing_idx = combined_tail_index.get(tkey)
            if existing_idx is not None:
                existing_sc = str(combined_tail[existing_idx]["shift_code"])
                if existing_sc in n_codes or bool(
                    (shift_catalog.get(existing_sc) or {}).get("is_night")
                ):
                    continue
                # R5-A P0-2 / R6-A P1-6: Home ward's published rest/day cell (e.g. OFF) MUST NOT
                # mask an authoritative external-support night on the same (staff, day) for
                # T07/T05; preserve the exact joint shift code instead of a sorted representative.
                combined_tail[existing_idx] = {
                    "staff_id": jid,
                    "date": str(ext_item["date"]),
                    "shift_code": resolved_night,
                }
                continue
            combined_tail_index[tkey] = len(combined_tail)
            combined_tail.append(
                {
                    "staff_id": jid,
                    "date": str(ext_item["date"]),
                    "shift_code": resolved_night,
                }
            )

    history_out: dict[str, Any] = {"tail": combined_tail}
    if combined_oncall_tail:
        history_out["oncall_tail"] = combined_oncall_tail
    if combined_external_nights:
        history_out["external_published_nights"] = combined_external_nights
    if combined_replaced_ids:
        history_out["replaced_assignment_ids"] = sorted(combined_replaced_ids)
    if combined_ledgers:
        history_out["ledgers"] = combined_ledgers

    problem: dict[str, Any] = {
        "schema_version": "nsched-problem/v1",
        "horizon": {
            "start": start_date.isoformat(),
            "end": end_date.isoformat(),
            "timezone": timezone,
            "holidays": sorted(d.isoformat() for d in holidays),
        },
        "wards": combined_wards,
        "shift_types": combined_shifts,
        "staff": combined_staff,
        "rules": combined_rules,
        "history": history_out,
    }
    if emergency_allow_t2_t3:
        problem["emergency_allow_tier2_tier3"] = True
    if enforce_overlap:
        problem["enforce_segment_overlap"] = True
    if combined_fixed:
        problem["fixed"] = combined_fixed
    if combined_oncall_fixed:
        problem["oncall_fixed"] = combined_oncall_fixed

    ward_metas: list[WardSnapshotMeta] = []
    for wid, p_week, week_idx in ward_period_metas:
        w = ward_by_id[wid]
        single_snap = ward_snaps[wid]
        ward_metas.append(
            WardSnapshotMeta(
                ward_id=wid,
                ward_code=str(w["code"]),
                ward_name=str(w["name"]),
                period_id=p_week["id"],
                base_roster_version=int(p_week["roster_version"]),
                rule_set_version=single_snap.rule_set_version,
                config_version=single_snap.config_version,
                requests_version=int(p_week["requests_version"]),
                single_snapshot=single_snap,
                staff_code_map=code_map_by_ward[wid],
                shift_by_code={s["code"]: s for s in shifts_by_ward[wid]},
                week_index=week_idx,
            )
        )

    return JointSnapshot(
        department_id=department_id,
        start_date=start_date,
        end_date=end_date,
        problem=problem,
        wards=tuple(ward_metas),
        staff_origin=staff_origin,
        split_mode=split_mode,
        shift_catalog=shift_catalog,
        support_auth_fingerprint=support_auth_fp,
        ward_support_fingerprints=ward_support_fps,
        locked_oncall_scopes=dict(locked_oncall_scopes_map or {}),
        unverified_historical_nights=tuple(combined_unverified_nights),
    )


def build_joint_snapshot(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    department_id: uuid.UUID,
    ward_period_pairs: list[tuple[uuid.UUID, uuid.UUID]],
    department_load_balance_enabled: bool = True,
    max_spread: int = 0,
) -> JointSnapshot:
    """Assemble a validated-ready multi-ward ScheduleProblem from locked wards and periods."""
    if len(ward_period_pairs) < 2:
        raise ApiError(
            422,
            "JOINT_WARDS_TOO_FEW",
            "大科联合排班至少需要选择 2 个病区",
        )

    ward_ids = [w for w, _p in ward_period_pairs]
    period_ids = [p for _w, p in ward_period_pairs]
    if len(set(ward_ids)) != len(ward_ids) or len(set(period_ids)) != len(period_ids):
        raise ApiError(422, "JOINT_DUPLICATE_WARD", "联合排班病区或周期不能重复")

    ward_rows = conn.execute(
        """
        SELECT id, code, name, department_id, timezone, rule_set_version, config_version
          FROM ward
         WHERE id = ANY(%s)
         ORDER BY id
        """,
        (ward_ids,),
    ).fetchall()
    ward_by_id = {r["id"]: r for r in ward_rows}
    for wid in ward_ids:
        w = ward_by_id.get(wid)
        if w is None or w["department_id"] != department_id:
            raise ApiError(
                403,
                "WARD_FORBIDDEN",
                "所选病区不属于当前大科或没有访问权限",
            )

    period_rows = conn.execute(
        """
        SELECT id, ward_id, start_date, end_date, origin, holidays,
               roster_version, published_version, requests_version
          FROM schedule_period
         WHERE id = ANY(%s)
         ORDER BY id
        """,
        (period_ids,),
    ).fetchall()
    period_by_id = {r["id"]: r for r in period_rows}

    start_date: date | None = None
    end_date: date | None = None
    holidays: set[date] = set()
    timezone: str = "Asia/Shanghai"

    ordered_pairs = sorted(ward_period_pairs, key=lambda x: (x[0], x[1]))
    for wid, pid in ordered_pairs:
        p = period_by_id.get(pid)
        if p is None or p["ward_id"] != wid:
            raise ApiError(404, "PERIOD_NOT_FOUND", "没有找到对应病区的排班周期")
        if p["origin"] != "planned":
            raise ApiError(409, "PERIOD_NOT_PLANNED", "仅待排班周期可发起联合排班")
        if p["published_version"] is not None:
            raise ApiError(
                409,
                "PERIOD_PUBLISHED",
                "存在已发布的排班周期，不能发起大科联合生成",
            )
        if start_date is None:
            start_date = p["start_date"]
            end_date = p["end_date"]
            timezone = ward_by_id[wid]["timezone"]
        elif p["start_date"] != start_date or p["end_date"] != end_date:
            raise ApiError(
                422,
                "JOINT_PERIOD_MISMATCH",
                "联合排班的各病区周期起止日期必须一致",
            )
        holidays.update(p["holidays"] or ())

    assert start_date is not None and end_date is not None

    ordered_ward_ids = [wid for wid, _pid in ordered_pairs]
    ward_snaps: dict[uuid.UUID, Snapshot] = {}
    ward_period_metas: list[tuple[uuid.UUID, dict[str, Any], int]] = []
    locked_oc_scopes_all: dict[str, dict[str, str]] = {}
    for wid, pid in ordered_pairs:
        p = period_by_id[pid]
        fixed_local = locked_cells(conn, p)
        oc_fixed_local = locked_oncall_cells(conn, p)
        for k, sc in locked_oncall_scopes(conn, p).items():
            locked_oc_scopes_all[f"{wid}|{k}"] = sc
        ward_snaps[wid] = build(
            conn,
            wid,
            p,
            fixed=fixed_local,
            oncall_fixed=oc_fixed_local or None,
            expand_seasonal_shifts=False,
        )
        ward_period_metas.append((wid, p, 1))

    return _assemble_joint_problem(
        conn,
        tenant_id=tenant_id,
        department_id=department_id,
        ordered_ward_ids=ordered_ward_ids,
        ward_by_id=ward_by_id,
        ward_snaps=ward_snaps,
        ward_period_metas=ward_period_metas,
        start_date=start_date,
        end_date=end_date,
        timezone=timezone,
        holidays=holidays,
        department_load_balance_enabled=department_load_balance_enabled,
        max_spread=max_spread,
        split_mode="single_period",
        locked_oncall_scopes_map=locked_oc_scopes_all,
    )


def build_fortnight_joint_snapshot(
    conn: Conn,
    *,
    tenant_id: uuid.UUID,
    department_id: uuid.UUID,
    fortnight_wards: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID]],
    department_load_balance_enabled: bool = True,
    max_spread: int = 0,
) -> JointSnapshot:
    """Assemble a 14-day merged multi-ward ScheduleProblem from contiguous 7+7 weekly periods."""
    if len(fortnight_wards) < 2:
        raise ApiError(
            422,
            "JOINT_WARDS_TOO_FEW",
            "大科联合排班至少需要选择 2 个病区",
        )

    ward_ids = [w for w, _p1, _p2 in fortnight_wards]
    all_period_ids = [pid for _w, p1, p2 in fortnight_wards for pid in (p1, p2)]
    if len(set(ward_ids)) != len(ward_ids) or len(set(all_period_ids)) != len(all_period_ids):
        raise ApiError(422, "JOINT_DUPLICATE_WARD", "联合排班病区或周期不能重复")

    ward_rows = conn.execute(
        """
        SELECT id, code, name, department_id, timezone, rule_set_version, config_version
          FROM ward
         WHERE id = ANY(%s)
         ORDER BY id
        """,
        (ward_ids,),
    ).fetchall()
    ward_by_id = {r["id"]: r for r in ward_rows}
    for wid in ward_ids:
        w = ward_by_id.get(wid)
        if w is None or w["department_id"] != department_id:
            raise ApiError(
                403,
                "WARD_FORBIDDEN",
                "所选病区不属于当前大科或没有访问权限",
            )

    period_rows = conn.execute(
        """
        SELECT id, ward_id, start_date, end_date, origin, holidays,
               roster_version, published_version, requests_version
          FROM schedule_period
         WHERE id = ANY(%s)
         ORDER BY id
        """,
        (all_period_ids,),
    ).fetchall()
    period_by_id = {r["id"]: r for r in period_rows}

    w1_start: date | None = None
    w1_end: date | None = None
    w2_start: date | None = None
    w2_end: date | None = None
    holidays: set[date] = set()
    timezone: str = "Asia/Shanghai"

    ordered_wards = sorted(fortnight_wards, key=lambda x: x[0])
    for wid, p1_id, p2_id in ordered_wards:
        p1 = period_by_id.get(p1_id)
        p2 = period_by_id.get(p2_id)
        if p1 is None or p1["ward_id"] != wid or p2 is None or p2["ward_id"] != wid:
            raise ApiError(404, "PERIOD_NOT_FOUND", "没有找到对应病区的排班周期")
        for p in (p1, p2):
            if p["origin"] != "planned":
                raise ApiError(409, "PERIOD_NOT_PLANNED", "仅待排班周期可发起联合排班")
            if p["published_version"] is not None:
                raise ApiError(
                    409,
                    "PERIOD_PUBLISHED",
                    "存在已发布的排班周期，不能发起大科联合生成",
                )
        d1 = (p1["end_date"] - p1["start_date"]).days + 1
        d2 = (p2["end_date"] - p2["start_date"]).days + 1
        if d1 != 7 or d2 != 7:
            raise ApiError(
                422,
                "FORTNIGHT_WEEK_LENGTH_INVALID",
                "14 天拆两周联合求解要求每周周期长度严格为 7 天",
            )
        if p2["start_date"] != p1["end_date"] + timedelta(days=1):
            raise ApiError(
                422,
                "FORTNIGHT_WEEKS_NOT_CONTIGUOUS",
                "第 2 周起始日期必须紧邻第 1 周结束日期的次日，不能存在间隔或重叠",
            )
        if w1_start is None:
            w1_start, w1_end = p1["start_date"], p1["end_date"]
            w2_start, w2_end = p2["start_date"], p2["end_date"]
            timezone = ward_by_id[wid]["timezone"]
        elif (
            p1["start_date"] != w1_start
            or p1["end_date"] != w1_end
            or p2["start_date"] != w2_start
            or p2["end_date"] != w2_end
        ):
            raise ApiError(
                422,
                "JOINT_PERIOD_MISMATCH",
                "联合排班的各病区两周起止日期必须完全一致",
            )
        holidays.update(p1["holidays"] or ())
        holidays.update(p2["holidays"] or ())

    assert w1_start is not None and w2_end is not None

    ordered_ward_ids = [wid for wid, _p1, _p2 in ordered_wards]
    ward_snaps: dict[uuid.UUID, Snapshot] = {}
    ward_period_metas: list[tuple[uuid.UUID, dict[str, Any], int]] = []
    locked_oc_scopes_all: dict[str, dict[str, str]] = {}
    for wid, p1_id, p2_id in ordered_wards:
        p1 = period_by_id[p1_id]
        p2 = period_by_id[p2_id]
        merged_period = {
            "id": p1["id"],
            "ward_id": wid,
            "start_date": w1_start,
            "end_date": w2_end,
            "holidays": sorted(set(p1["holidays"] or ()) | set(p2["holidays"] or ())),
            "requests_version": p1["requests_version"],
        }
        fixed_local = locked_cells(conn, p1) + locked_cells(conn, p2)
        oc_fixed_local = locked_oncall_cells(conn, p1) + locked_oncall_cells(conn, p2)
        for p_part in (p1, p2):
            for k, sc in locked_oncall_scopes(conn, p_part).items():
                locked_oc_scopes_all[f"{wid}|{k}"] = sc
        ward_snaps[wid] = build(
            conn,
            wid,
            merged_period,
            fixed=fixed_local,
            oncall_fixed=oc_fixed_local or None,
            extra_period_ids=[p2["id"]],
            expand_seasonal_shifts=False,
        )
        ward_period_metas.append((wid, p1, 1))
        ward_period_metas.append((wid, p2, 2))

    return _assemble_joint_problem(
        conn,
        tenant_id=tenant_id,
        department_id=department_id,
        ordered_ward_ids=ordered_ward_ids,
        ward_by_id=ward_by_id,
        ward_snaps=ward_snaps,
        ward_period_metas=ward_period_metas,
        start_date=w1_start,
        end_date=w2_end,
        timezone=timezone,
        holidays=holidays,
        department_load_balance_enabled=department_load_balance_enabled,
        max_spread=max_spread,
        split_mode="fortnight_split",
        locked_oncall_scopes_map=locked_oc_scopes_all,
    )
