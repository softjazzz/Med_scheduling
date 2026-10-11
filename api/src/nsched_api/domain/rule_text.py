"""Rules in nursing language (S13-Q2, AC-04).

Shifts appear by display name, staff by code (the web app shows names next to
codes; the AI layer works with codes only). Half-filled rules from the editor
still get a best-effort description.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

WEEKDAYS = "一二三四五六日"
MONTH_ORDINALS = {1: "第一个", 2: "第二个", 3: "第三个", 4: "第四个", 5: "第五个"}
TAG_NAMES = {
    "day": "白班类",
    "evening": "小夜（晚班）类",
    "night": "夜班类",
    "admin": "行政班类",
    "standby": "备班类",
    "post_night": "夜下",
    "off": "休息类",
}
STATE_NAMES = {"work": "上班班次", "rest": "休息", "leave": "假"}
POOL_NAMES = {"rotating": "轮转", "fixed_admin": "固定行政班", "fixed_night": "专职夜班"}
INCOMPLETE = "（规则还没有填写完整）"


def _join(items: list[Any], sep: str = "、") -> str:
    return sep.join(str(i) for i in items)


def staff_text(sel: Mapping[str, Any] | None) -> str:
    """Subject phrase: 所有人 / S001、S002 / 层级或技能为 N3 或 N4 的人员."""
    sel = sel or {}
    parts = []
    if sel.get("ids"):
        parts.append(_join(sorted(sel["ids"])))
    if sel.get("labels_any"):
        parts.append(f"层级或技能为 {_join(sorted(sel['labels_any']), ' 或 ')} 的人员")
    if sel.get("labels_all"):
        parts.append(f"同时具备 {_join(sorted(sel['labels_all']))} 的人员")
    if sel.get("pools_any"):
        pools = [POOL_NAMES.get(p, p) for p in sorted(sel["pools_any"])]
        parts.append(f"{_join(pools, '或')}人员")
    text = "中的".join(parts) if parts else "所有人"
    if sel.get("exclude_ids"):
        text += f"（不含 {_join(sorted(sel['exclude_ids']))}）"
    return text


def shifts_text(sel: Mapping[str, Any] | None, names: Mapping[str, str]) -> str:
    sel = sel or {}
    parts = []
    if sel.get("codes"):
        parts.append(_join([names.get(c, c) for c in sel["codes"]]))
    if sel.get("tags_any"):
        parts.append(_join([TAG_NAMES.get(t, t) for t in sorted(sel["tags_any"])]) + "班次")
    if sel.get("states"):
        parts.append(_join([STATE_NAMES.get(s, s) for s in sel["states"]]))
    text = "中的".join(parts) if parts else "任何班次"
    if sel.get("sites"):
        text = f"{_join(sorted(sel['sites']))}院区的{text}"
    return text


def dates_text(sel: Mapping[str, Any] | None) -> str:
    sel = sel or {}
    parts = []
    if sel.get("range"):
        parts.append(f"{sel['range'].get('start')} 至 {sel['range'].get('end')}")
    if sel.get("dates"):
        parts.append(_join(sorted(sel["dates"])))
    if sel.get("weekdays"):
        parts.append("每周" + _join([WEEKDAYS[d] for d in sorted(sel["weekdays"])]))
    if sel.get("monthly_nth_weekdays"):
        items = sorted(
            sel["monthly_nth_weekdays"],
            key=lambda item: (item.get("ordinal", 0), item.get("weekday", 0)),
        )
        labels = []
        for item in items:
            ordinal, weekday = item.get("ordinal"), item.get("weekday")
            if ordinal in MONTH_ORDINALS and isinstance(weekday, int) and 0 <= weekday <= 6:
                labels.append(f"{MONTH_ORDINALS[ordinal]}周{WEEKDAYS[weekday]}")
        if labels:
            parts.append("每月" + _join(labels, "或"))
    if sel.get("holidays") is True:
        parts.append("节假日")
    elif sel.get("holidays") is False:
        parts.append("非节假日")
    return "中的".join(parts) if parts else "每天"


def _bounds(low: Any, high: Any, unit: str) -> str:
    if low is not None and high is not None:
        if low == high:
            return f"恰好 {low} {unit}"
        return f"至少 {low} {unit}、最多 {high} {unit}"
    if low is not None:
        return f"至少 {low} {unit}"
    if high is not None:
        return f"最多 {high} {unit}"
    return ""


def _hours(minutes: Any) -> str:
    value = minutes / 60
    return f"{value:g}"


def describe(rule: Mapping[str, Any], names: Mapping[str, str]) -> str:
    try:
        return _describe(rule, names)
    except (KeyError, TypeError, AttributeError, IndexError, ValueError):
        return INCOMPLETE


def _describe(rule: Mapping[str, Any], names: Mapping[str, str]) -> str:
    p = rule.get("params") or {}
    template = rule.get("template")
    staff = staff_text(p.get("staff"))
    shifts = shifts_text(p.get("shifts"), names)
    if template == "T02":
        low, high = p.get("min"), p.get("max")
        if not p.get("staff"):
            count = _bounds(low, high, "人")
        elif low is not None and low == high:
            count = f"恰好 {low} 名{staff}"
        elif low is not None and high is not None:
            count = f"至少 {low} 名、最多 {high} 名{staff}"
        elif low is not None:
            count = f"至少 {low} 名{staff}"
        else:
            count = f"最多 {high} 名{staff}"
        return f"{dates_text(p.get('dates'))} {shifts} {count}"
    if template == "T03":
        verb = "只能上" if p.get("mode") == "only" else "不能上"
        return f"{staff} {verb}{shifts}"
    if template == "T04":
        spans = (
            _join([f"{r['start']} 至 {r['end']}" for r in p.get("ranges") or []]) or "（未选日期）"
        )
        kind = "请假" if p.get("kind") == "leave" else "不可用"
        return f"{staff} 在 {spans} {kind}，不排班"
    if template == "T05":
        kind = p.get("kind")
        if kind == "forbid":
            before = shifts_text(p.get("from_shifts"), names)
            after = shifts_text(p.get("to_shifts"), names)
            return f"{staff} 上了{before}后，次日不能上{after}"
        if kind == "min_rest":
            return f"{staff} 两个班之间至少间隔 {p['min_rest_hours']} 小时"
        if kind == "sequence":
            steps = [shifts_text(s, names) for s in p.get("steps") or []]
            if len(steps) < 2:
                return INCOMPLETE
            return f"{staff} 上{steps[0]}后，接下来依次为：{_join(steps[1:], ' → ')}"
        return INCOMPLETE
    if template == "T06":
        window = {
            "rolling": f"任意连续 {p.get('window_days')} 天内",
            "week": "每周",
            "month": "每月",
            "horizon": "整个周期内",
        }[p["window"]]
        basis = p.get("basis", "shifts")
        if basis == "minutes":
            what = f"{shifts}的工时" if p.get("shifts") else "工时"
            low, high = p.get("min"), p.get("max")
            hours = _bounds(
                None if low is None else _hours(low), None if high is None else _hours(high), "小时"
            )
            return f"{staff} {window}{what}{hours}"
        what, unit = {
            "work_days": ("上班天数", "天"),
            "rest_days": ("休息天数", "天"),
            "shifts": (f"{shifts}次数", "次"),
        }[basis]
        return f"{staff} {window}{what}{_bounds(p.get('min'), p.get('max'), unit)}"
    if template == "T07":
        return f"{staff} 连续上{shifts}{_bounds(p.get('min_run'), p.get('max_run'), '天')}"
    if template == "T08":
        a, b = staff_text(p.get("staff_a")), staff_text(p.get("staff_b"))
        prefix = "" if not p.get("dates") else f"{dates_text(p.get('dates'))} "
        mode = p.get("mode")
        if mode == "apart":
            return f"{prefix}{a} 与 {b} 不同时上{shifts}"
        if mode == "together":
            return f"{prefix}{a} 与 {b} 上同样的{shifts}"
        return f"{prefix}{a} 上{shifts}时，同班须有{b}带教"
    if template == "T09":
        tolerance = p.get("tolerance_minutes", 0)
        target = (
            f"{_hours(p['target_minutes'])} 小时"
            if p.get("target_minutes") is not None
            else "个人目标工时"
        )
        extra = f"（允许偏差 {_hours(tolerance)} 小时）" if tolerance else ""
        return f"{staff} 周期工时接近 {target}{extra}".replace("接近 个人", "接近个人")
    if template == "T10":
        scope = "" if not p.get("dates") else f"{dates_text(p.get('dates'))}的"
        text = f"{staff}之间{scope}{shifts}次数尽量均衡（差距不超过 {p.get('max_spread', 0)}）"
        if p.get("ledger_key"):
            text += f"，按台账“{p['ledger_key']}”跨周期累计"
        return text
    if template == "T11":
        must = rule.get("priority") == "hard"
        if p.get("kind") == "prefer":
            wish = "必须" if must else "希望"
        else:
            wish = "不能" if must else "不希望"
        rest_only = (p.get("shifts") or {}).get("states") == ["rest"]
        verb = "" if rest_only else "上"
        return f"{staff} {dates_text(p.get('dates'))}{wish}{verb}{shifts}"
    if template == "T12":
        return (
            f"{staff} 重排时尽量少改动已有班表（每改一格计 {p.get('cell_weight', 1)}，"
            f"每牵动一人计 {p.get('person_weight', 3)}）"
        )
    if template == "T13":
        steps = [shifts_text(step, names) for step in p.get("steps") or []]
        if len(steps) < 2:
            return INCOMPLETE
        window = {
            "rolling": f"任意连续 {p.get('window_days')} 天内",
            "week": "每周",
            "month": "每月",
            "horizon": "整个周期内",
        }[p["window"]]
        start = f"（从{dates_text(p.get('dates'))}开始）" if p.get("dates") else ""
        return (
            f"{staff} {window}至少出现 {p.get('min_occurrences', 1)} 次："
            f"{_join(steps, ' → ')}{start}"
        )
    return INCOMPLETE
