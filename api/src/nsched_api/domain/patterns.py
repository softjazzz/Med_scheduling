"""Pattern statistics over historical rosters (PRD F13, statistical part; S04 AC-05 .. AC-08).

Deterministic detectors turn stable regularities into rule hypotheses, each with
its evidence (samples, matches, counterexamples, date span) and a suggested rule
from the rule type catalog. "Never" patterns are reported only when the chance of
seeing them by coincidence, Bonferroni-corrected for the number of comparisons,
is below 5% (S04-Q6). Patterns already covered by a current rule are dropped
(S04-Q7). The language model (S06) only phrases these; it does not find them.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import combinations
from typing import Any

WEEKDAYS = "一二三四五六日"
ALPHA = 0.05
MIN_TRANSITIONS = 10
MIN_SHARE = 0.95
MIN_RUNS = 10
MIN_WEEKS = 10

Cells = Mapping[tuple[str, date], str]


@dataclass(frozen=True)
class Hypothesis:
    kind: str
    key: str
    text: str
    evidence: dict[str, Any]
    rule: dict[str, Any]

    def as_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "key": self.key,
            "text": self.text,
            "evidence": self.evidence,
            "rule": self.rule,
        }


@dataclass
class _Context:
    cells: Cells
    shifts: list[dict[str, Any]]
    rules: list[dict[str, Any]]
    dates: list[date] = field(default_factory=list)
    staff: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.dates = sorted({d for _s, d in self.cells})
        self.staff = sorted({s for s, _d in self.cells})
        self.work = [s["code"] for s in self.shifts if s["state"] == "work"]
        self.names = {s["code"]: s["display_name"] for s in self.shifts}
        self.rest_days = {
            s["code"]
            for s in self.shifts
            if s["state"] != "work" and s.get("counts_as_rest_day") is not False
        }

    def name(self, code: str) -> str:
        return self.names.get(code, code)

    @property
    def span(self) -> dict[str, str]:
        return {"start": self.dates[0].isoformat(), "end": self.dates[-1].isoformat()}


def _key(kind: str, **params: Any) -> str:
    text = kind + "|" + json.dumps(params, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _entry(
    rule_key: str,
    template: str,
    label: str,
    params: dict[str, Any],
    *,
    priority: str = "hard",
    reason: str | None = None,
) -> dict[str, Any]:
    return {
        "rule": {
            "id": f"hist-{rule_key[:10]}",
            "template": template,
            "priority": priority,
            "business_label": label[:80],
            "params": params,
        },
        "meta": {"source_level": "ward", "reason": reason, "origin": "history_pattern"},
    }


def _codes(selector: Any) -> set[str]:
    return set((selector or {}).get("codes") or [])


def _ids(selector: Any) -> set[str]:
    return set((selector or {}).get("ids") or [])


# -- detectors ----------------------------------------------------------------------------


def never_on_weekday(ctx: _Context) -> list[Hypothesis]:
    found, tests = [], 0
    for staff in ctx.staff:
        worked = [
            (d, ctx.cells[(staff, d)]) for d in ctx.dates if ctx.cells.get((staff, d)) in ctx.work
        ]
        if not worked:
            continue
        for shift in ctx.work:
            total = sum(1 for _d, c in worked if c == shift)
            if total == 0 or total == len(worked):
                continue
            q = total / len(worked)
            for wd in range(7):
                on_day = [c for d, c in worked if d.weekday() == wd]
                if not on_day:
                    continue
                tests += 1
                if shift not in on_day:
                    found.append((staff, shift, wd, len(on_day), total, (1 - q) ** len(on_day)))
    out = []
    for staff, shift, wd, n, total, p in found:
        chance = min(1.0, max(0.0, p * tests))
        if chance >= ALPHA:
            continue
        if _covered_weekday(ctx.rules, staff, shift, wd):
            continue
        key = _key("never_on_weekday", staff=staff, shift=shift, weekday=wd)
        name = ctx.name(shift)
        out.append(
            Hypothesis(
                "never_on_weekday",
                key,
                f"{staff} 在 {ctx.span['start']} 至 {ctx.span['end']} 共上了 {total} 次{name}，"
                f"但周{WEEKDAYS[wd]}一次也没有（周{WEEKDAYS[wd]}上班 {n} 天）",
                ctx.span
                | {
                    "staff": staff,
                    "shift": shift,
                    "weekday": wd,
                    "samples": n,
                    "matches": 0,
                    "total_shift": total,
                    "chance": round(chance, 4),
                    "counterexamples": [],
                },
                _entry(
                    key,
                    "T11",
                    f"{staff} 周{WEEKDAYS[wd]}不上{name}",
                    {
                        "staff": {"ids": [staff]},
                        "dates": {"weekdays": [wd]},
                        "shifts": {"codes": [shift]},
                        "kind": "avoid",
                    },
                    priority="normal",
                    reason="历史班表中从未出现；请注明原因（如本人意愿、科室安排）",
                ),
            )
        )
    return out


def _covered_weekday(rules: list[dict[str, Any]], staff: str, shift: str, wd: int) -> bool:
    for r in rules:
        p = r.get("params") or {}
        if (
            r.get("template") in {"T11", "T03"}
            and staff in _ids(p.get("staff"))
            and shift in _codes(p.get("shifts"))
        ):
            weekdays = (p.get("dates") or {}).get("weekdays")
            if weekdays is None or wd in weekdays:
                return True
    return False


def never_together(ctx: _Context) -> list[Hypothesis]:
    found, tests = [], 0
    for shift in ctx.work:
        daily = Counter(d for (s, d), c in ctx.cells.items() if c == shift)
        if max(daily.values(), default=0) < 2:
            continue  # at most one person a day: being apart is not a choice
        on = {s: {d for d in ctx.dates if ctx.cells.get((s, d)) == shift} for s in ctx.staff}
        for a, b in combinations(ctx.staff, 2):
            if not on[a] or not on[b]:
                continue
            both = {d for d in ctx.dates if (a, d) in ctx.cells and (b, d) in ctx.cells}
            a_days, b_days = on[a] & both, on[b] & both  # judged on shared days only
            if not a_days or not b_days:
                continue
            tests += 1
            if not a_days & b_days:
                qa, qb = len(a_days) / len(both), len(b_days) / len(both)
                found.append((a, b, shift, len(both), (1 - qa * qb) ** len(both)))
    out = []
    for a, b, shift, n, p in found:
        chance = min(1.0, max(0.0, p * tests))
        if chance >= ALPHA or _covered_pair(ctx.rules, a, b, shift):
            continue
        key = _key("never_together", staff=a, other=b, shift=shift)
        name = ctx.name(shift)
        out.append(
            Hypothesis(
                "never_together",
                key,
                f"{a} 和 {b} 在 {ctx.span['start']} 至 {ctx.span['end']} 从未同时上{name}",
                ctx.span
                | {
                    "staff": a,
                    "other": b,
                    "shift": shift,
                    "samples": n,
                    "matches": 0,
                    "chance": round(chance, 4),
                    "counterexamples": [],
                },
                _entry(
                    key,
                    "T08",
                    f"{a} 与 {b} 不同时上{name}",
                    {
                        "staff_a": {"ids": [a]},
                        "staff_b": {"ids": [b]},
                        "shifts": {"codes": [shift]},
                        "mode": "apart",
                    },
                    reason="历史班表中两人从未同班；请注明原因",
                ),
            )
        )
    return out


def _covered_pair(rules: list[dict[str, Any]], a: str, b: str, shift: str) -> bool:
    for r in rules:
        p = r.get("params") or {}
        if r.get("template") != "T08" or p.get("mode") != "apart":
            continue
        pair = {frozenset(_ids(p.get("staff_a"))), frozenset(_ids(p.get("staff_b")))}
        if pair == {frozenset({a}), frozenset({b})} and (
            shift in _codes(p.get("shifts")) or not _codes(p.get("shifts"))
        ):
            return True
    return False


def next_day(ctx: _Context) -> list[Hypothesis]:
    out = []
    for shift in ctx.work:
        following = []
        for (staff, d), code in sorted(ctx.cells.items()):
            if code == shift and (staff, d + timedelta(days=1)) in ctx.cells:
                following.append(
                    (staff, d + timedelta(days=1), ctx.cells[(staff, d + timedelta(days=1))])
                )
        if len(following) < MIN_TRANSITIONS:
            continue
        nxt, matches = Counter(c for _s, _d, c in following).most_common(1)[0]
        if nxt == shift or matches / len(following) < MIN_SHARE:
            continue
        if _covered_sequence(ctx.rules, shift, nxt):
            continue
        key = _key("next_day", shift=shift, next=nxt)
        out.append(
            Hypothesis(
                "next_day",
                key,
                f"{ctx.name(shift)}之后的次日，{len(following)} 次中有 {matches} 次是"
                f"{ctx.name(nxt)}",
                ctx.span
                | {
                    "shift": shift,
                    "next": nxt,
                    "samples": len(following),
                    "matches": matches,
                    "counterexamples": [
                        {"staff": s, "date": d.isoformat(), "shift": c}
                        for s, d, c in following
                        if c != nxt
                    ][:10],
                },
                _entry(
                    key,
                    "T05",
                    f"{ctx.name(shift)}之后次日为{ctx.name(nxt)}",
                    {"kind": "sequence", "steps": [{"codes": [shift]}, {"codes": [nxt]}]},
                ),
            )
        )
    return out


def _covered_sequence(rules: list[dict[str, Any]], shift: str, nxt: str) -> bool:
    for r in rules:
        p = r.get("params") or {}
        steps = p.get("steps") or []
        if (
            r.get("template") == "T05"
            and p.get("kind") == "sequence"
            and len(steps) >= 2
            and shift in _codes(steps[0])
            and nxt in _codes(steps[1])
        ):
            return True
    return False


def limits(ctx: _Context) -> list[Hypothesis]:
    out = []
    runs = []
    for staff in ctx.staff:
        length = 0
        for d in ctx.dates:
            if ctx.cells.get((staff, d)) in ctx.work:
                length += 1
            else:
                if length:
                    runs.append(length)
                length = 0
        if length:
            runs.append(length)
    bounds: list[int] = [
        (r.get("params") or {})["max"]
        for r in ctx.rules
        if r.get("template") == "T06"
        and (r.get("params") or {}).get("basis") == "work_days"
        and (r.get("params") or {}).get("window") == "rolling"
        and (r.get("params") or {}).get("max") is not None
    ]
    rule_max = min(bounds) if bounds else None
    if len(runs) >= MIN_RUNS:
        observed = max(runs)
        if rule_max is None or observed < rule_max:
            key = _key("max_consecutive_work", observed=observed)
            out.append(
                Hypothesis(
                    "max_consecutive_work",
                    key,
                    f"历史上连续上班最多 {observed} 天（{len(runs)} 段连续上班），"
                    f"当前规则{'允许 ' + str(rule_max) + ' 天' if rule_max else '没有限制'}",
                    ctx.span
                    | {
                        "observed": observed,
                        "rule": rule_max,
                        "samples": len(runs),
                        "matches": len(runs),
                        "counterexamples": [],
                    },
                    _entry(
                        key,
                        "T06",
                        f"最多连续上班 {observed} 天",
                        {
                            "basis": "work_days",
                            "window": "rolling",
                            "window_days": observed + 1,
                            "max": observed,
                        },
                    ),
                )
            )
    weeks = []
    mondays = [d for d in ctx.dates if d.weekday() == 0]
    for monday in mondays:
        week = [monday + timedelta(days=i) for i in range(7)]
        for staff in ctx.staff:
            codes = [ctx.cells.get((staff, d)) for d in week]
            if None in codes:
                continue
            weeks.append(sum(1 for c in codes if c in ctx.rest_days))
    mins: list[int] = [
        (r.get("params") or {})["min"]
        for r in ctx.rules
        if r.get("template") == "T06"
        and (r.get("params") or {}).get("basis") == "rest_days"
        and (r.get("params") or {}).get("window") == "week"
        and (r.get("params") or {}).get("min") is not None
    ]
    rule_min = max(mins) if mins else None
    if len(weeks) >= MIN_WEEKS:
        observed = min(weeks)
        if observed >= 1 and (rule_min is None or observed > rule_min):
            key = _key("weekly_rest", observed=observed)
            out.append(
                Hypothesis(
                    "weekly_rest",
                    key,
                    f"历史上每周至少休息 {observed} 天（{len(weeks)} 个人周），"
                    "当前规则" + (f"要求 {rule_min} 天" if rule_min is not None else "没有要求"),
                    ctx.span
                    | {
                        "observed": observed,
                        "rule": rule_min,
                        "samples": len(weeks),
                        "matches": len(weeks),
                        "counterexamples": [],
                    },
                    _entry(
                        key,
                        "T06",
                        f"每周至少休息 {observed} 天",
                        {"basis": "rest_days", "window": "week", "min": observed},
                    ),
                )
            )
    return out


def coverage_min(ctx: _Context) -> list[Hypothesis]:
    out = []
    for shift in ctx.work:
        counts = [sum(1 for s in ctx.staff if ctx.cells.get((s, d)) == shift) for d in ctx.dates]
        observed = min(counts)
        mins: list[int] = [
            (r.get("params") or {})["min"]
            for r in ctx.rules
            if r.get("template") == "T02"
            and _codes((r.get("params") or {}).get("shifts")) == {shift}
            and not (r.get("params") or {}).get("staff")
            and not (r.get("params") or {}).get("dates")
            and (r.get("params") or {}).get("min") is not None
        ]
        rule_min = max(mins) if mins else None
        if observed < 1 or (rule_min is not None and observed <= rule_min):
            continue
        key = _key("coverage_min", shift=shift, observed=observed)
        name = ctx.name(shift)
        out.append(
            Hypothesis(
                "coverage_min",
                key,
                f"历史上{name}每天至少 {observed} 人（{len(counts)} 天），"
                "当前规则" + (f"要求至少 {rule_min} 人" if rule_min is not None else "没有要求"),
                ctx.span
                | {
                    "shift": shift,
                    "observed": observed,
                    "rule": rule_min,
                    "samples": len(counts),
                    "matches": len(counts),
                    "counterexamples": [],
                },
                _entry(
                    key,
                    "T02",
                    f"{name}至少 {observed} 人",
                    {"shifts": {"codes": [shift]}, "min": observed},
                ),
            )
        )
    return out


DETECTORS = (never_on_weekday, never_together, next_day, limits, coverage_min)


def detect(
    cells: Cells, shifts: Iterable[Mapping[str, Any]], rules: Iterable[Mapping[str, Any]]
) -> list[Hypothesis]:
    """All hypotheses for the history ``cells`` given the current ``rules``."""
    if not cells:
        return []
    ctx = _Context(cells, [dict(s) for s in shifts], [dict(r) for r in rules])
    found: list[Hypothesis] = []
    for detector in DETECTORS:
        found += detector(ctx)
    return found
