"""Stable problem fingerprint (S01 AC-04).

Set-like collections are sorted and rule params are dumped from their typed,
default-filled form, so only semantic changes alter the fingerprint.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

from nsched_engine.templates.params import PARAM_ADAPTERS

if TYPE_CHECKING:
    from nsched_engine.problem.validate import ValidatedProblem


def _without_absent_monthly_nth_weekdays(value: Any) -> Any:
    """Keep v1 fingerprints stable when the S17 selector field is unused."""
    if isinstance(value, dict):
        return {
            key: _without_absent_monthly_nth_weekdays(item)
            for key, item in value.items()
            if not (key == "monthly_nth_weekdays" and item is None)
        }
    if isinstance(value, list):
        return [_without_absent_monthly_nth_weekdays(item) for item in value]
    return value


def canonical(problem: ValidatedProblem) -> dict[str, Any]:
    model = problem.model
    shift_types = []
    for shift in sorted(model.shift_types, key=lambda s: s.code):
        dumped = shift.model_dump(mode="json")
        if dumped.get("slot") == "primary":
            dumped.pop("slot", None)
        if dumped.get("ward_id") is None:
            dumped.pop("ward_id", None)
        if dumped.get("is_night") is None:
            dumped.pop("is_night", None)
        dumped["segments"] = sorted(dumped["segments"], key=lambda s: (s["day_offset"], s["start"]))
        shift_types.append(dumped)
    staff = []
    for member in sorted(model.staff, key=lambda s: s.id):
        dumped = member.model_dump(mode="json")
        if dumped.get("counts_for_coverage") is True:
            dumped.pop("counts_for_coverage", None)
        if dumped.get("home_ward_id") is None:
            dumped.pop("home_ward_id", None)
        if not dumped.get("support_ward_ids"):
            dumped.pop("support_ward_ids", None)
        dumped["long_absences"] = sorted(
            dumped["long_absences"], key=lambda r: (r["start"], r["end"])
        )
        staff.append(dumped)
    rules = []
    for rule in sorted(model.rules, key=lambda r: r.id):
        dumped = rule.model_dump(mode="json")
        params = problem.params[rule.id]
        params_dumped = _without_absent_monthly_nth_weekdays(
            PARAM_ADAPTERS[rule.template].dump_python(params, mode="json")
        )
        if rule.template == "T02" and params_dumped.get("ward_id") is None:
            params_dumped.pop("ward_id", None)
        elif rule.template == "T03" and params_dumped.get("ranges") is None:
            params_dumped.pop("ranges", None)
        elif (
            rule.template == "T06"
            and params_dumped.get("include_external_published_nights") is False
        ):
            params_dumped.pop("include_external_published_nights", None)
        elif rule.template == "T08":
            if params_dumped.get("max_mentees_per_mentor") is None:
                params_dumped.pop("max_mentees_per_mentor", None)
            if params_dumped.get("ward_id") is None:
                params_dumped.pop("ward_id", None)
        elif rule.template == "T14" and params_dumped.get("ward_ids"):
            params_dumped["ward_ids"] = sorted(params_dumped["ward_ids"])
        dumped["params"] = params_dumped
        rules.append(dumped)
    fixed = []
    for cell in sorted(model.fixed, key=lambda c: (c.staff_id, c.date)):
        cell_dumped = cell.model_dump(mode="json")
        if cell_dumped.get("ward_id") is None:
            cell_dumped.pop("ward_id", None)
        fixed.append(cell_dumped)

    def cells(items) -> list[dict[str, Any]]:
        return sorted(
            (c.model_dump(mode="json") for c in items), key=lambda c: (c["staff_id"], c["date"])
        )

    history_out: dict[str, Any] = {
        "tail": cells(model.history.tail),
        "ledgers": model.history.ledgers,
    }
    if model.history.oncall_tail:
        oc_tail = []
        for c in sorted(
            model.history.oncall_tail,
            key=lambda item: (item.staff_id, item.date, item.slot, item.shift_code),
        ):
            oc_dumped = c.model_dump(mode="json")
            if oc_dumped.get("segments"):
                oc_dumped["segments"] = sorted(
                    oc_dumped["segments"], key=lambda s: (s["day_offset"], s["start"])
                )
            else:
                oc_dumped.pop("segments", None)
            oc_tail.append(oc_dumped)
        history_out["oncall_tail"] = oc_tail
    if model.history.external_published_nights:
        ext_nights = []
        for rec in sorted(
            model.history.external_published_nights,
            key=lambda r: (r.staff_id, r.date, r.assignment_id),
        ):
            rec_dumped = rec.model_dump(mode="json")
            rec_dumped["segments"] = sorted(
                rec_dumped["segments"], key=lambda s: (s["day_offset"], s["start"])
            )
            ext_nights.append(rec_dumped)
        history_out["external_published_nights"] = ext_nights
    if model.history.replaced_assignment_ids:
        history_out["replaced_assignment_ids"] = sorted(model.history.replaced_assignment_ids)
    out: dict[str, Any] = {
        "baseline": cells(model.baseline),
        "history": history_out,
        "schema_version": model.schema_version,
        "horizon": model.horizon.model_dump(mode="json"),
        "shift_types": shift_types,
        "staff": staff,
        "rules": rules,
        "fixed": fixed,
    }
    if model.wards:
        out["wards"] = sorted(
            (w.model_dump(mode="json") for w in model.wards),
            key=lambda w: w["id"],
        )
    if model.oncall_fixed:
        out["oncall_fixed"] = sorted(
            (c.model_dump(mode="json") for c in model.oncall_fixed),
            key=lambda c: (c["staff_id"], c["date"], c["slot"], c["shift_code"]),
        )
    if model.emergency_allow_tier2_tier3:
        out["emergency_allow_tier2_tier3"] = True
    if model.enforce_segment_overlap:
        out["enforce_segment_overlap"] = True
    return out


def fingerprint(problem: ValidatedProblem) -> str:
    payload = json.dumps(
        canonical(problem), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()
