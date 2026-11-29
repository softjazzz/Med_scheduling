"""Rule type catalog for the rule editor (S13-Q1, AC-01 .. AC-03).

One entry per engine template; T05 is split by ``kind``. The fields cover the
engine parameter models exactly (checked by tests), so the generic form in the
web app can express every rule the engine understands.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

FieldKind = Literal[
    "staff", "shifts", "dates", "int", "hours", "enum", "shift_steps", "date_ranges", "text", "bool"
]
Group = Literal["安全覆盖", "休息与工时", "公平与意愿", "变更稳定"]

# Selector conditions the editor supports (all the engine has).
SELECTOR_KEYS: dict[str, set[str]] = {
    "staff": {"ids", "labels_any", "labels_all", "pools_any", "exclude_ids"},
    "shifts": {"codes", "tags_any", "states", "sites"},
    "dates": {"range", "dates", "weekdays", "monthly_nth_weekdays", "holidays"},
}


@dataclass(frozen=True)
class Field:
    name: str
    kind: FieldKind
    label: str
    required: bool = False
    help: str | None = None
    min: int | None = None
    max: int | None = None
    options: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class RuleType:
    id: str
    template: str
    name: str
    group: Group
    description: str
    fields: tuple[Field, ...]
    defaults: dict[str, Any] = field(default_factory=dict)
    default_priority: str = "hard"
    soft_only: bool = False

    def as_json(self) -> dict[str, Any]:
        out = asdict(self)
        out["fields"] = [
            asdict(f) | {"options": [{"value": v, "label": label} for v, label in f.options]}
            for f in self.fields
        ]
        return out


STAFF = Field("staff", "staff", "适用人员", help="不选表示所有人")
DATES = Field("dates", "dates", "日期", help="不选表示每天")
MIN_COUNT = Field("min", "int", "至少", min=0, max=500)
MAX_COUNT = Field("max", "int", "最多", min=0, max=500)

_TYPES = [
    RuleType(
        "T02",
        "T02",
        "每班人数",
        "安全覆盖",
        "每天（或指定日期）某些班次的上班人数下限、上限，可以只计某类人员，如 N3 及以上",
        (
            Field("shifts", "shifts", "班次", required=True),
            Field("staff", "staff", "只计这些人员", help="不选表示所有人都计入"),
            DATES,
            MIN_COUNT,
            MAX_COUNT,
            Field("ward_id", "text", "指定病区", help="多病区联合排班时指定目标病区，单病区不填"),
        ),
        {"shifts": {"codes": []}, "min": 1},
    ),
    RuleType(
        "T03",
        "T03",
        "能上 / 不能上的班",
        "安全覆盖",
        "某些人不能上（或只能上）某些班次，如没有夜班资格、固定行政班、只去本部院区",
        (
            Field("staff", "staff", "哪些人", required=True),
            Field("shifts", "shifts", "哪些班次", required=True),
            Field("mode", "enum", "要求", options=(("deny", "不能上"), ("only", "只能上"))),
            Field(
                "ranges",
                "date_ranges",
                "生效日期区间",
                help="不填表示长期生效；填写后仅在指定日期区间内生效",
            ),
        ),
        {"staff": {"ids": []}, "shifts": {"codes": []}, "mode": "deny"},
    ),
    RuleType(
        "T04",
        "T04",
        "固定不可用",
        "休息与工时",
        "某些人在某些日期不排班（周期内的请假请在“请假与意愿”中登记）",
        (
            Field("staff", "staff", "哪些人", required=True),
            Field("ranges", "date_ranges", "日期区间", required=True),
            Field("kind", "enum", "类型", options=(("unavailable", "不可用"), ("leave", "请假"))),
        ),
        {"staff": {"ids": []}, "ranges": [], "kind": "unavailable"},
    ),
    RuleType(
        "T05.forbid",
        "T05",
        "禁止的班次衔接",
        "休息与工时",
        "前一天上了某些班，次日不能上另一些班，如夜班次日不上白班",
        (
            STAFF,
            Field("from_shifts", "shifts", "前一天的班次", required=True),
            Field("to_shifts", "shifts", "次日不能上的班次", required=True),
        ),
        {"kind": "forbid", "from_shifts": {"codes": []}, "to_shifts": {"codes": []}},
    ),
    RuleType(
        "T05.min_rest",
        "T05",
        "两班之间的最小间隔",
        "休息与工时",
        "相邻两天的班次之间至少间隔若干小时（按班次的实际时段计算）",
        (STAFF, Field("min_rest_hours", "int", "至少间隔（小时）", required=True, min=1, max=48)),
        {"kind": "min_rest", "min_rest_hours": 11},
    ),
    RuleType(
        "T05.sequence",
        "T05",
        "规定的班次序列",
        "休息与工时",
        "上了某个班之后，接下来几天必须依次排某些班，如 大夜 → 夜下 → 休",
        (STAFF, Field("steps", "shift_steps", "依次为", required=True, min=2, max=7)),
        {"kind": "sequence", "steps": [{"codes": []}, {"codes": []}]},
    ),
    RuleType(
        "T06",
        "T06",
        "次数与天数上下限",
        "休息与工时",
        "在一段时间内，上班天数、休息天数、某些班次的次数或工时不能太多或太少，"
        "如每周至少休 2 天、每月夜班不超过 8 个、每周工时不超过 40 小时",
        (
            STAFF,
            Field(
                "basis",
                "enum",
                "统计什么",
                options=(
                    ("work_days", "上班天数"),
                    ("rest_days", "休息天数"),
                    ("shifts", "某些班次的次数"),
                    ("minutes", "工时（小时）"),
                ),
            ),
            Field(
                "shifts",
                "shifts",
                "班次",
                help="统计班次次数时必填；统计工时时不填表示所有班次",
            ),
            Field(
                "window",
                "enum",
                "统计范围",
                options=(
                    ("rolling", "任意连续若干天"),
                    ("week", "每周（周一至周日）"),
                    ("month", "每个自然月"),
                    ("horizon", "整个排班周期"),
                ),
            ),
            Field(
                "window_days",
                "int",
                "连续天数",
                help="统计范围为“任意连续若干天”时填写",
                min=2,
                max=62,
            ),
            Field("min", "int", "至少", min=0, max=62, help="统计工时时按小时填写"),
            Field("max", "int", "最多", min=0, max=62, help="统计工时时按小时填写"),
            Field(
                "include_external_published_nights",
                "bool",
                "合并跨病区已发布夜班",
                help="按自然月统计夜班上限时，合并本周期外的同人已发布夜班",
            ),
        ),
        {"basis": "work_days", "window": "rolling", "window_days": 6, "max": 5},
    ),
    RuleType(
        "T07",
        "T07",
        "连续上同类班",
        "休息与工时",
        "连续上某些班的天数，如连续夜班最少 2 天、最多 3 天",
        (
            STAFF,
            Field("shifts", "shifts", "班次", required=True),
            Field("min_run", "int", "至少连续（天）", min=1, max=31),
            Field("max_run", "int", "最多连续（天）", min=1, max=62),
        ),
        {"shifts": {"codes": []}, "max_run": 3},
    ),
    RuleType(
        "T08",
        "T08",
        "人员搭配",
        "安全覆盖",
        "两组人员不同班、同班，或新人上班时同班须有带教。需要注明理由",
        (
            Field("staff_a", "staff", "第一组人员", required=True),
            Field("staff_b", "staff", "第二组人员", required=True),
            Field("shifts", "shifts", "班次", required=True),
            DATES,
            Field(
                "mode",
                "enum",
                "要求",
                options=(
                    ("apart", "不同班"),
                    ("together", "同班"),
                    ("mentor", "第一组上班时，同班须有第二组的人带教"),
                ),
            ),
            Field(
                "max_mentees_per_mentor",
                "int",
                "每人最多带教人数",
                min=1,
                max=20,
                help="带教模式下填写，如 2 表示 1 名带教最多带 2 名新人",
            ),
            Field("ward_id", "text", "指定病区", help="多病区联合排班时指定目标病区，单病区不填"),
        ),
        {
            "staff_a": {"ids": []},
            "staff_b": {"ids": []},
            "shifts": {"states": ["work"]},
            "mode": "apart",
        },
    ),
    RuleType(
        "T09",
        "T09",
        "工时接近目标",
        "休息与工时",
        "每人在周期内的工时接近目标；不填目标时用人员信息里的个人目标工时",
        (
            STAFF,
            Field("target_minutes", "hours", "目标工时（小时）", min=0, max=1488),
            Field("tolerance_minutes", "hours", "允许偏差（小时）", min=0, max=1488),
        ),
        {"tolerance_minutes": 480},
        default_priority="high",
    ),
    RuleType(
        "T10",
        "T10",
        "次数均衡",
        "公平与意愿",
        "一组人之间夜班、周末、节假日等次数的差距不超过某个值，可以跨周期累计（台账）",
        (
            Field("staff", "staff", "在哪些人之间均衡", help="不选表示所有人"),
            Field("shifts", "shifts", "统计的班次", required=True),
            DATES,
            Field(
                "ledger_key",
                "text",
                "跨周期台账",
                help="填写台账名称后，按台账累计数均衡；不填只看本周期",
            ),
            Field("max_spread", "int", "允许的最大差距", min=0, max=500),
        ),
        {"staff": {"pools_any": ["rotating"]}, "shifts": {"codes": []}, "max_spread": 1},
        default_priority="high",
    ),
    RuleType(
        "T11",
        "T11",
        "个人的固定安排或意愿",
        "公平与意愿",
        "某人在某些日期上或不上某些班，如“每周三不上白班”。“要求”选必须遵守时是硬性安排，"
        "选尽量满足时是个人意愿（周期内的意愿也可以在“请假与意愿”中登记）",
        (
            Field("staff", "staff", "谁", required=True),
            DATES,
            Field("shifts", "shifts", "班次", required=True),
            Field("kind", "enum", "意愿", options=(("avoid", "不希望"), ("prefer", "希望"))),
        ),
        {"staff": {"ids": []}, "shifts": {"states": ["work"]}, "kind": "avoid"},
        default_priority="normal",
    ),
    RuleType(
        "T12",
        "T12",
        "改动尽量少",
        "变更稳定",
        "重排时尽量少改动已有班表：既少改格子，也少牵动人员",
        (
            STAFF,
            DATES,
            Field("cell_weight", "int", "每改动一格计", min=1, max=100),
            Field("person_weight", "int", "每牵动一人计", min=0, max=100),
        ),
        {"cell_weight": 1, "person_weight": 3},
        default_priority="high",
        soft_only=True,
    ),
    RuleType(
        "T13",
        "T13",
        "周期内至少出现一次连续模式",
        "休息与工时",
        "要求每人在每月、每周、任意连续若干天或整个周期内，至少出现若干次指定的连续排法，"
        "如每月至少一个完整周末休息、每两周至少一次连续休息两天",
        (
            STAFF,
            Field("steps", "shift_steps", "连续模式", required=True, min=2, max=7),
            Field("dates", "dates", "模式起始日", help="不选表示可以从任意日期开始"),
            Field(
                "window",
                "enum",
                "统计范围",
                required=True,
                options=(
                    ("rolling", "任意连续若干天"),
                    ("week", "每周（周一至周日）"),
                    ("month", "每个自然月"),
                    ("horizon", "整个排班周期"),
                ),
            ),
            Field(
                "window_days",
                "int",
                "连续天数",
                help="统计范围为“任意连续若干天”时填写，且不能短于连续模式",
                min=2,
                max=62,
            ),
            Field("min_occurrences", "int", "至少出现（次）", min=1, max=62),
        ),
        {
            "steps": [{"tags_any": ["off"]}, {"tags_any": ["off"]}],
            "dates": {"weekdays": [5]},
            "window": "month",
            "min_occurrences": 1,
        },
    ),
]

CATALOG: dict[str, RuleType] = {t.id: t for t in _TYPES}


def rule_type_id(rule: dict[str, Any]) -> str:
    template = str(rule.get("template", ""))
    if template == "T05":
        return f"T05.{(rule.get('params') or {}).get('kind', '')}"
    return template
