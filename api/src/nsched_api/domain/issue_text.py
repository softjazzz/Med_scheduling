"""Engine validation issues in nursing language (PRD section 9: errors say what happened).

The engine reports issues in English for developers; head nurses see these
translations. Values such as codes or labels are kept from the engine message.
"""

from __future__ import annotations

import re

from nsched_engine.problem.issues import IssueCode, ProblemIssue

FIELD_NAMES = {
    "min": "至少",
    "max": "最多",
    "min_run": "至少连续",
    "max_run": "最多连续",
    "shifts": "班次",
    "window_days": "连续天数",
}

BY_CODE: dict[IssueCode, str] = {
    IssueCode.SCHEMA_INVALID: "填写的内容格式不正确",
    IssueCode.DATE_RANGE_INVERTED: "结束日期早于开始日期",
    IssueCode.DATE_OUT_OF_HORIZON: "有日期不在排班周期内",
    IssueCode.DUPLICATE_RULE_ID: "规则编号重复",
    IssueCode.UNKNOWN_SHIFT: "科室没有这些班种",
    IssueCode.UNKNOWN_STAFF: "科室没有这些人员",
    IssueCode.UNKNOWN_LABEL: "目前没有人员带有这些层级或技能",
    IssueCode.UNKNOWN_POOL: "目前没有人员属于这些人员池",
    IssueCode.UNKNOWN_TAG: "没有班种带有这些属性",
    IssueCode.UNKNOWN_SITE: "没有班种属于这些院区",
    IssueCode.UNSUPPORTED_TEMPLATE: "不支持这种规则类型",
    IssueCode.UNSUPPORTED_PRIORITY: "这种规则不能设为这个要求",
    IssueCode.PARAM_INVALID: "填写的内容不正确",
    IssueCode.PARAM_OUT_OF_RANGE: "数值超出允许的范围",
    IssueCode.EMPTY_SELECTION: "按目前的人员和班种，这个条件选不中任何人、班次或日期",
    IssueCode.UNKNOWN_LEDGER: "还没有这个台账的数据",
    IssueCode.BASELINE_REQUIRED: "这种规则只在重排时使用",
    IssueCode.DUPLICATE_SHIFT_CODE: "班种代码重复",
    IssueCode.SEGMENT_ZERO_LENGTH: "时段的开始和结束时间不能相同",
    IssueCode.SEGMENT_OVERLAP: "时段之间不能重叠",
}

_UNKNOWN = re.compile(r"^unknown: (.+)$")
_AT_LEAST = re.compile(r"at least one of (\w+) / (\w+) is required")
_NOT_EXCEED = re.compile(r"(\w+) must not exceed (\w+)")
_EXACTLY = re.compile(r"(\w+) is required exactly when")
_NO_TARGET = re.compile(r"no target_minutes for: (.+)$")


def _name(field: str) -> str:
    return FIELD_NAMES.get(field, field)


def translate(issue: ProblemIssue) -> str:
    text = issue.message
    base = BY_CODE.get(issue.code, "填写的内容不正确")
    if m := _UNKNOWN.match(text):
        return f"{base}：{m.group(1)}"
    if m := _AT_LEAST.search(text):
        return f"请至少填写“{_name(m.group(1))}”或“{_name(m.group(2))}”中的一项"
    if m := _NOT_EXCEED.search(text):
        return f"“{_name(m.group(1))}”不能大于“{_name(m.group(2))}”"
    if m := _EXACTLY.search(text):
        if m.group(1) == "shifts":
            return "统计“某些班次的次数”时需要选择班次，统计天数时不要选择班次"
        return "统计范围为“任意连续若干天”时需要填写连续天数，其他统计范围不要填写"
    if m := _NO_TARGET.search(text):
        return f"这些人员没有个人目标工时，请填写目标工时：{m.group(1)}"
    if issue.code == IssueCode.SHIFT_STATE_MISMATCH:
        if "need segments" in text:
            return "上班班种至少需要一个时段"
        return "休息或假的班种不能有时段，也不计工时"
    if issue.code == IssueCode.DATE_OUT_OF_HORIZON and ":" in text:
        return f"{base}：{text.split(':', 1)[1].strip()}"
    return base
