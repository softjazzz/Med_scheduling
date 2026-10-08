"""Small ward setups for S07 / S08 tests, built through the API."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from conftest import Api, World

A = {
    "code": "A",
    "display_name": "白班",
    "color": "#4096ff",
    "state": "work",
    "segments": [{"start": "08:00", "end": "16:00"}],
    "paid_minutes": 480,
    "tags": ["day"],
}
N = {
    "code": "N",
    "display_name": "大夜班",
    "color": "#722ed1",
    "state": "work",
    "segments": [{"start": "00:00", "end": "08:00"}],
    "paid_minutes": 480,
    "tags": ["night"],
}
B = {
    "code": "B",
    "display_name": "分院白班",
    "color": "#13c2c2",
    "state": "work",
    "segments": [{"start": "08:00", "end": "16:00"}],
    "paid_minutes": 480,
    "tags": ["day"],
    "site": "branch",
}
OFF = {"code": "休", "display_name": "休息", "color": "#e8e8e8", "state": "rest", "tags": ["off"]}


def entry(rule_id: str, template: str, params: dict[str, Any], **extra: Any) -> dict[str, Any]:
    meta = extra.pop("meta", {})
    label = extra.pop("label", rule_id)
    return {
        "rule": {"id": rule_id, "template": template, "business_label": label, "params": params}
        | extra,
        "meta": meta,
    }


BASE_RULES = [
    entry("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 2}, label="白班至少 2 人"),
    entry("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1}, label="大夜班至少 1 人"),
    entry(
        "cov-N-senior",
        "T02",
        {"staff": {"labels_any": ["N3", "N4"]}, "shifts": {"codes": ["N"]}, "min": 1},
        label="大夜班至少 1 名 N3 及以上",
    ),
    entry(
        "no-A-after-N",
        "T05",
        {"kind": "forbid", "from_shifts": {"codes": ["N"]}, "to_shifts": {"codes": ["A"]}},
        label="大夜班次日不上白班",
    ),
    entry(
        "weekly-rest",
        "T06",
        {"basis": "rest_days", "window": "week", "min": 2},
        label="每周至少休息 2 天",
    ),
    entry(
        "fair-nights",
        "T10",
        {"staff": {"pools_any": ["rotating"]}, "shifts": {"codes": ["N"]}},
        priority="high",
        label="夜班尽量均衡",
    ),
]


@dataclass
class Ward:
    api: Api
    ward_id: str
    staff: list[dict[str, Any]] = field(default_factory=list)
    shifts: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def base(self) -> str:
        return f"/wards/{self.ward_id}"

    def code_of(self, i: int) -> str:
        return self.staff[i]["code"]


def small_ward(
    head: Api,
    world: World,
    n_staff: int = 8,
    rules: list[dict[str, Any]] | None = None,
    extra_shifts: tuple[dict[str, Any], ...] = (),
) -> Ward:
    """``n_staff`` rotating nurses (every third one N3), shifts A / N / 休."""
    ward = Ward(head, str(world.ward))
    for shift in (A, N, OFF, *extra_shifts):
        created = head.post(ward.base + "/shift-types", shift)
        assert created.status_code == 201, created.text
        ward.shifts[shift["code"]] = created.json()
    for i in range(n_staff):
        created = head.post(
            ward.base + "/staff",
            {
                "employee_no": f"E{i:03d}",
                "name": f"合成护士{i}",
                "labels": ["N3" if i % 3 == 0 else "N1"],
                "target_minutes": 9600,
            },
        )
        assert created.status_code == 201, created.text
        ward.staff.append(created.json())
    saved = head.put(
        ward.base + "/rule-set",
        {"expected_version": 0, "rules": rules if rules is not None else BASE_RULES},
    )
    assert saved.status_code == 201, saved.text
    return ward


def make_period(ward: Ward, start: str = "2026-12-07", end: str = "2026-12-20", **extra: Any):
    resp = ward.api.post(ward.base + "/periods", {"start_date": start, "end_date": end} | extra)
    assert resp.status_code == 201, resp.text
    return resp.json()
