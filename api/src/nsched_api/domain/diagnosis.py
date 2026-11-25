"""Infeasibility diagnosis in nursing language, with 1-3 suggestions (S07 AC-13).

Everything is derived from the engine's diagnosis; suggestions are guidance only
and are never applied automatically (``publishable: false``).
"""

from __future__ import annotations

from typing import Any

from nsched_engine.diagnose import Diagnosis
from nsched_engine.problem.validate import ValidatedProblem

STRUCTURAL_REASONS = {
    "staff.employment_window": "不在册",
    "staff.long_absence": "长期不可用",
    "fixed": "已锁定为其他班次",
    "route_a.overlap": "班次时段存在物理重叠",
    "route_a.whitelist": "同日岗位组合不符合白名单",
    "route_a.emergency_required": "同日二值与三值需开启应急开关",
    "route_a.oncall_not_rest": "听班不可与休息班同日叠加",
    "route_a.placeholder_without_oncall": "仅听班占位缺少有效听班安排",
}
MAX_SUGGESTIONS = 3


def _reason(problem: ValidatedProblem, reason: str) -> str:
    if reason in STRUCTURAL_REASONS:
        return STRUCTURAL_REASONS[reason]
    for rule in problem.rules:
        if rule.id == reason:
            return rule.business_label
    return reason


def diagnosis_out(problem: ValidatedProblem, diagnosis: Diagnosis) -> dict[str, Any]:
    names = {s.code: s.display_name for s in problem.shift_types}
    labels = {r.id: r.business_label for r in problem.rules}
    gaps = [
        {
            "rule_id": g.rule_id,
            "label": g.business_label,
            "date": g.date.isoformat(),
            "shift_codes": list(g.shift_codes),
            "shift_names": [names.get(c, c) for c in g.shift_codes],
            "required": g.required,
            "available": g.available,
            "shortfall": g.shortfall,
            "excluded": [
                {"staff": e.staff_id, "reason": _reason(problem, e.reason), "rule_id": e.reason}
                for e in g.excluded
            ],
        }
        for g in diagnosis.gaps
    ]
    fixed = [
        {
            "staff": f.staff_id,
            "date": f.date.isoformat(),
            "shift_code": f.shift_code,
            "reason": _reason(problem, f.reason),
        }
        for f in diagnosis.fixed_conflicts
    ]
    conflicts = [
        {
            "rule_ids": list(c.rule_ids),
            "labels": [labels.get(r, r) for r in c.rule_ids],
            "verified": c.verified,
            "minimal": c.minimal,
        }
        for c in diagnosis.conflicts
    ]
    return {
        "publishable": False,
        "complete": diagnosis.complete,
        "gaps": gaps,
        "fixed_conflicts": fixed,
        "conflicts": conflicts,
        "suggestions": suggestions(gaps, fixed, conflicts, diagnosis.complete),
    }


def suggestions(
    gaps: list[dict[str, Any]],
    fixed: list[dict[str, Any]],
    conflicts: list[dict[str, Any]],
    complete: bool,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def add(kind: str, text: str, rule_ids: list[str]) -> None:
        if len(out) < MAX_SUGGESTIONS:
            out.append({"kind": kind, "text": text, "rule_ids": rule_ids, "publishable": False})

    if gaps:
        g = gaps[0]
        shift = "、".join(g["shift_names"])
        leave = sorted({e["staff"] for e in g["excluded"] if e["reason"] == "请假"})
        text = (
            f"{g['date']} {shift}缺 {g['shortfall']} 人（要求 {g['required']} 人，"
            f"当天只有 {g['available']} 人能上）。"
        )
        if leave:
            text += f"可以调整 {'、'.join(leave)} 的请假，或临时降低“{g['label']}”的人数要求。"
        else:
            text += f"可以临时降低“{g['label']}”的人数要求，或安排支援人员。"
        if len(gaps) > 1:
            text += f"另有 {len(gaps) - 1} 处类似缺口。"
        add("coverage_gap", text, [g["rule_id"]])
    if fixed:
        f = fixed[0]
        add(
            "fixed_conflict",
            f"{f['staff']} 在 {f['date']} 被锁定为 {f['shift_code']}，但{f['reason']}。"
            "请解除锁定或调整相关规则。",
            [],
        )
    for c in conflicts:
        names = "、".join(f"“{label}”" for label in c["labels"])
        add(
            "rule_conflict",
            f"这些规则不能同时满足：{names}。可以放宽其中一条的参数，或把其中一条改为“尽量满足”。",
            c["rule_ids"],
        )
    if not complete:
        add(
            "incomplete",
            "冲突分析没有在时限内完成。可以先处理上面的问题，再重新生成。",
            [],
        )
    if not out:
        add("unknown", "没有找到具体原因。请检查最近修改的规则和请假，再重新生成。", [])
    return out
