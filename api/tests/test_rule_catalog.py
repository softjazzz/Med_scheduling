"""S13 AC-01 .. AC-05: rule type catalog, consistency with the engine, descriptions."""

from __future__ import annotations

import copy
import typing
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import Api, World, assert_problem
from nsched_engine.templates import params
from wardkit import BASE_RULES, entry, small_ward

from nsched_api.domain.rule_catalog import (
    CATALOG,
    SELECTOR_KEYS,
    rule_type_id,
)
from nsched_api.domain.rule_text import describe

CARDS = Path(__file__).resolve().parents[2] / "engine" / "tests" / "cards" / "fixtures"
GROUPS = {"安全覆盖", "休息与工时", "公平与意愿", "变更稳定"}


def load_card(path: Path) -> dict[str, Any]:
    """Same convention as the engine's card tests: ``extends`` copies a base problem."""
    card = yaml.safe_load(path.read_text(encoding="utf-8"))
    if "extends" in card:
        base = load_card(CARDS / f"{card['extends']}.yaml")
        card["problem"] = copy.deepcopy(base["problem"])
        card["problem"]["rules"].extend(copy.deepcopy(card.get("rules_add", [])))
    return card


def card_rules() -> list[tuple[str, dict[str, Any], dict[str, str]]]:
    """Every rule of every card, including rules changed or added by infeasible variants."""
    out = []
    for path in sorted(CARDS.glob("*.yaml")):
        card = load_card(path)
        problem = card["problem"]
        names = {s["code"]: s["display_name"] for s in problem["shift_types"]}
        rules = {r["id"]: r for r in problem.get("rules", [])}
        out += [(card["id"], r, names) for r in rules.values()]
        variant = card.get("infeasible") or {}
        for rule_id, update in (variant.get("rules_update") or {}).items():
            changed = copy.deepcopy(rules[rule_id])
            changed["params"].update(update)
            out.append((f"{card['id']}-infeasible", changed, names))
        out += [(f"{card['id']}-infeasible", r, names) for r in variant.get("rules_add") or []]
    return out


MODELS = {
    "T02": params.CoverageParams,
    "T03": params.EligibilityParams,
    "T04": params.AvailabilityParams,
    "T05.forbid": params.TransitionForbid,
    "T05.min_rest": params.TransitionMinRest,
    "T05.sequence": params.TransitionSequence,
    "T06": params.CounterParams,
    "T07": params.RunLengthParams,
    "T08": params.PairingParams,
    "T09": params.WorkloadParams,
    "T10": params.FairnessParams,
    "T11": params.PreferenceParams,
    "T12": params.StabilityParams,
    "T13": params.PatternOccurrenceParams,
}


def test_catalog_endpoint(head: Api) -> None:
    """AC-01."""
    types = head.get("/rule-types").json()
    assert {t["id"] for t in types} == set(CATALOG)
    for t in types:
        assert t["name"] and t["description"] and t["group"] in GROUPS
        assert t["fields"] and isinstance(t["defaults"], dict)
        for f in t["fields"]:
            assert f["name"] and f["label"] and f["kind"]


@pytest.mark.parametrize("type_id", sorted(CATALOG))
def test_catalog_matches_engine_models(type_id: str) -> None:
    """AC-02: fields cover the engine model exactly; enum options are valid literals."""
    model = MODELS[type_id]
    discriminator = {"kind"} if type_id.startswith("T05.") else set()
    engine_fields = set(model.model_fields) - {"template"} - discriminator
    fields = {f.name: f for f in CATALOG[type_id].fields}
    assert set(fields) == engine_fields
    for name, f in fields.items():
        if f.kind == "enum":
            allowed = set(typing.get_args(model.model_fields[name].annotation))
            assert {o[0] for o in f.options} <= allowed, name


@pytest.mark.parametrize(("card", "rule", "names"), card_rules(), ids=lambda v: str(v)[:20])
def test_every_card_rule_is_expressible(card: str, rule: dict, names: dict) -> None:
    """AC-03."""
    type_id = rule_type_id(rule)
    assert type_id in CATALOG, (card, rule["id"])
    fields = {f.name: f for f in CATALOG[type_id].fields}
    for key, value in rule["params"].items():
        if key == "kind" and type_id.startswith("T05."):
            continue
        assert key in fields, (card, rule["id"], key)
        f = fields[key]
        if f.kind in SELECTOR_KEYS:
            assert set(value) <= SELECTOR_KEYS[f.kind], (card, rule["id"], key, value)
        elif f.kind == "shift_steps":
            assert all(set(step) <= SELECTOR_KEYS["shifts"] for step in value)
        elif f.kind == "enum":
            assert value in {o[0] for o in f.options}, (card, rule["id"], key, value)
    assert describe(rule, names)  # AC-04: every card rule has a description


def test_descriptions_read_like_nursing_language() -> None:
    """AC-04."""
    names = {"A": "白班", "N": "大夜班", "夜下": "夜下", "休": "休息"}
    cases = [
        (
            {
                "template": "T02",
                "params": {"shifts": {"codes": ["A"]}, "dates": {"weekdays": [5, 6]}, "min": 2},
            },
            "每周六、日 白班 至少 2 人",
        ),
        (
            {
                "template": "T02",
                "params": {
                    "staff": {"labels_any": ["N3", "N4"]},
                    "shifts": {"codes": ["N"]},
                    "min": 1,
                },
            },
            "每天 大夜班 至少 1 名层级或技能为 N3 或 N4 的人员",
        ),
        (
            {
                "template": "T05",
                "params": {
                    "kind": "forbid",
                    "from_shifts": {"codes": ["N"]},
                    "to_shifts": {"codes": ["A"]},
                },
            },
            "所有人 上了大夜班后，次日不能上白班",
        ),
        (
            {
                "template": "T05",
                "params": {
                    "kind": "sequence",
                    "steps": [{"codes": ["N"]}, {"codes": ["夜下"]}, {"codes": ["休"]}],
                },
            },
            "所有人 上大夜班后，接下来依次为：夜下 → 休息",
        ),
        (
            {
                "template": "T06",
                "params": {"basis": "work_days", "window": "rolling", "window_days": 6, "max": 5},
            },
            "所有人 任意连续 6 天内上班天数最多 5 天",
        ),
        (
            {"template": "T03", "params": {"staff": {"ids": ["S005"]}, "shifts": {"codes": ["N"]}}},
            "S005 不能上大夜班",
        ),
        (
            {"template": "T09", "params": {"target_minutes": 9600, "tolerance_minutes": 960}},
            "所有人 周期工时接近 160 小时（允许偏差 16 小时）",
        ),
    ]
    for rule, text in cases:
        assert describe(rule, names) == text


def test_validate_and_rule_set_return_descriptions(head: Api, world: World) -> None:
    """AC-04."""
    ward = small_ward(head, world)
    rule_set = head.get(f"{ward.base}/rule-set").json()
    first = rule_set["rules"][0]
    assert first["description"] == "每天 白班 至少 2 人"
    dry = head.post(f"{ward.base}/rule-set/validate", {"rules": BASE_RULES}).json()
    assert dry["descriptions"][1] == "每天 大夜班 至少 1 人"
    assert len(dry["descriptions"]) == len(BASE_RULES)


def test_explicit_empty_lists_are_errors(head: Api, world: World) -> None:
    """AC-05."""
    ward = small_ward(head, world)
    bad = [entry("empty", "T02", {"shifts": {"codes": []}, "min": 1})]
    dry = head.post(f"{ward.base}/rule-set/validate", {"rules": bad}).json()
    assert dry["valid"] is False
    assert [(e["code"], e["path"]) for e in dry["errors"]] == [
        ("SELECTOR_EMPTY", "rules[0].rule.params.shifts.codes")
    ]
    steps = [entry("seq", "T05", {"kind": "sequence", "steps": [{"codes": ["N"]}, {"codes": []}]})]
    dry = head.post(f"{ward.base}/rule-set/validate", {"rules": steps}).json()
    assert any(e["path"] == "rules[0].rule.params.steps[1].codes" for e in dry["errors"])
    body = assert_problem(
        head.put(f"{ward.base}/rule-set", {"expected_version": 1, "rules": bad}),
        422,
        "RULE_INVALID",
    )
    assert body["errors"][0]["code"] == "SELECTOR_EMPTY"


def test_empty_monthly_nth_weekdays_is_rejected_without_creating_a_rule_set_version(
    head: Api, world: World
) -> None:
    ward = small_ward(head, world)
    before = head.get(f"{ward.base}/rule-set").json()
    bad = [
        entry(
            "empty-monthly",
            "T02",
            {
                "shifts": {"codes": ["A"]},
                "dates": {"monthly_nth_weekdays": []},
                "min": 1,
            },
        )
    ]

    dry = head.post(f"{ward.base}/rule-set/validate", {"rules": bad}).json()

    assert dry["valid"] is False
    assert [(error["code"], error["path"]) for error in dry["errors"]] == [
        (
            "SELECTOR_EMPTY",
            "rules[0].rule.params.dates.monthly_nth_weekdays",
        )
    ]
    assert_problem(
        head.put(
            f"{ward.base}/rule-set",
            {"expected_version": before["version"], "rules": bad},
        ),
        422,
        "RULE_INVALID",
    )
    after = head.get(f"{ward.base}/rule-set").json()
    assert after["version"] == before["version"]


def test_engine_issues_are_reported_in_chinese(head: Api, world: World) -> None:
    """Engine validation messages are translated; values such as codes are kept."""
    ward = small_ward(head, world)
    rules = [
        entry("typo", "T02", {"shifts": {"codes": ["XX"]}, "min": 1}),
        entry("bounds", "T02", {"shifts": {"codes": ["A"]}}),
        entry(
            "nobody", "T02", {"staff": {"labels_any": ["N9"]}, "shifts": {"codes": ["A"]}, "min": 1}
        ),
    ]
    dry = head.post(f"{ward.base}/rule-set/validate", {"rules": rules}).json()
    issues = dry["errors"] + dry["warnings"]
    by_rule = {i["rule_id"]: i["message"] for i in issues}
    assert by_rule["typo"] == "科室没有这些班种：XX"
    assert by_rule["bounds"] == "请至少填写“至少”或“最多”中的一项"
    assert by_rule["nobody"] == "目前没有人员带有这些层级或技能：N9"
    assert not any("unknown" in i["message"] or "selector" in i["message"] for i in issues)


def test_a_read_rule_set_can_be_sent_back(head: Api, world: World, owner) -> None:
    """Descriptions are read-only: accepted on input, never stored."""
    ward = small_ward(head, world)
    read = head.get(f"{ward.base}/rule-set").json()
    saved = head.put(f"{ward.base}/rule-set", {"expected_version": 1, "rules": read["rules"]})
    assert saved.status_code == 201, saved.text
    stored = owner.execute("SELECT rules::text FROM rule_set_version WHERE version = 2").fetchone()
    assert stored is not None and "description" not in stored[0]


def test_hours_caps_and_fixed_arrangements_read_naturally() -> None:
    """Rule coverage G1 (working-time limits) and G4 (T11 can be a must)."""
    names = {"A": "白班", "N": "大夜班"}
    week = {"basis": "minutes", "window": "week", "max": 40 * 60}
    cases = [
        ({"template": "T06", "params": week}, "所有人 每周工时最多 40 小时"),
        (
            {
                "template": "T06",
                "params": {
                    "basis": "minutes",
                    "window": "month",
                    "shifts": {"codes": ["N"]},
                    "min": 16 * 60,
                    "max": 64 * 60,
                },
            },
            "所有人 每月大夜班的工时至少 16 小时、最多 64 小时",
        ),
        (
            {
                "template": "T06",
                "params": week | {"window": "rolling", "window_days": 7, "max": 44 * 60 + 30},
            },
            "所有人 任意连续 7 天内工时最多 44.5 小时",
        ),
    ]
    wednesday = {
        "staff": {"ids": ["S005"]},
        "dates": {"weekdays": [2]},
        "shifts": {"codes": ["A"]},
        "kind": "avoid",
    }
    cases += [
        ({"template": "T11", "params": wednesday}, "S005 每周三不希望上白班"),
        ({"template": "T11", "priority": "normal", "params": wednesday}, "S005 每周三不希望上白班"),
        ({"template": "T11", "priority": "hard", "params": wednesday}, "S005 每周三不能上白班"),
        (
            {"template": "T11", "priority": "hard", "params": wednesday | {"kind": "prefer"}},
            "S005 每周三必须上白班",
        ),
    ]
    for rule, text in cases:
        assert describe(rule, names) == text
    t11 = CATALOG["T11"]
    assert t11.name == "个人的固定安排或意愿" and "必须遵守" in t11.description
    t06_basis = next(f for f in CATALOG["T06"].fields if f.name == "basis")
    assert ("minutes", "工时（小时）") in t06_basis.options


def test_hours_cap_rules_are_saved_and_validated(head: Api, world: World) -> None:
    ward = small_ward(head, world)
    base = f"{ward.base}/rule-set"
    cap = entry("week-40h", "T06", {"basis": "minutes", "window": "week", "max": 40 * 60})
    saved = head.put(base, {"expected_version": 1, "rules": [*BASE_RULES, cap]})
    assert saved.status_code == 201, saved.text
    stored = {e["rule"]["id"]: e for e in head.get(base).json()["rules"]}["week-40h"]
    assert stored["description"] == "所有人 每周工时最多 40 小时"
    days = entry("too-many", "T06", {"basis": "work_days", "window": "week", "max": 100})
    body = head.post(f"{base}/validate", {"rules": [*BASE_RULES, days]}).json()
    assert not body["valid"]
    assert [e["rule_id"] for e in body["errors"]] == ["too-many"]


def test_pattern_occurrence_catalog_text_and_save(head: Api, world: World) -> None:
    names = {"休": "休息"}
    full_weekend = {
        "steps": [{"tags_any": ["off"]}, {"tags_any": ["off"]}],
        "dates": {"weekdays": [5]},
        "window": "month",
        "min_occurrences": 1,
    }
    fortnight = {
        "steps": [{"tags_any": ["off"]}, {"tags_any": ["off"]}],
        "window": "rolling",
        "window_days": 14,
        "min_occurrences": 1,
    }

    rule_type = CATALOG["T13"]
    assert rule_type.name == "周期内至少出现一次连续模式"
    assert {field.name for field in rule_type.fields} == set(
        params.PatternOccurrenceParams.model_fields
    ) - {"template"}
    assert describe({"template": "T13", "params": full_weekend}, names) == (
        "所有人 每月至少出现 1 次：休息类班次 → 休息类班次（从每周六开始）"
    )
    assert describe({"template": "T13", "params": fortnight}, names) == (
        "所有人 任意连续 14 天内至少出现 1 次：休息类班次 → 休息类班次"
    )

    ward = small_ward(head, world)
    saved = head.put(
        f"{ward.base}/rule-set",
        {
            "expected_version": 1,
            "rules": [*BASE_RULES, entry("full-weekend", "T13", full_weekend)],
        },
    )
    assert saved.status_code == 201, saved.text
    stored = {e["rule"]["id"]: e for e in head.get(f"{ward.base}/rule-set").json()["rules"]}[
        "full-weekend"
    ]
    assert stored["description"] == (
        "所有人 每月至少出现 1 次：休息类班次 → 休息类班次（从每周六开始）"
    )


def test_monthly_nth_weekday_catalog_text_and_save(head: Api, world: World) -> None:
    assert "monthly_nth_weekdays" in SELECTOR_KEYS["dates"]
    names = {"A": "白班"}
    first_monday = {
        "shifts": {"codes": ["A"]},
        "dates": {"monthly_nth_weekdays": [{"ordinal": 1, "weekday": 0}]},
        "min": 1,
    }
    multiple = {
        "staff": {"ids": ["S005"]},
        "shifts": {"codes": ["A"]},
        "dates": {
            "monthly_nth_weekdays": [
                {"ordinal": 4, "weekday": 4},
                {"ordinal": 2, "weekday": 1},
            ]
        },
        "kind": "prefer",
    }

    assert describe({"template": "T02", "params": first_monday}, names) == (
        "每月第一个周一 白班 至少 1 人"
    )
    assert describe({"template": "T11", "priority": "hard", "params": multiple}, names) == (
        "S005 每月第二个周二或第四个周五必须上白班"
    )

    ward = small_ward(head, world)
    base = f"{ward.base}/rule-set"
    saved = head.put(
        base,
        {
            "expected_version": 1,
            "rules": [*BASE_RULES, entry("first-monday-A", "T02", first_monday)],
        },
    )
    assert saved.status_code == 201, saved.text
    stored = {e["rule"]["id"]: e for e in head.get(base).json()["rules"]}["first-monday-A"]
    assert stored["rule"]["params"]["dates"] == {
        "monthly_nth_weekdays": [{"ordinal": 1, "weekday": 0}]
    }
    assert stored["description"] == "每月第一个周一 白班 至少 1 人"
