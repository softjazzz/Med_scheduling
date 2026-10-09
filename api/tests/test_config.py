"""S03 AC-14 .. AC-20, AC-25, AC-27: shift types, rule sets, templates, audit."""

from __future__ import annotations

from typing import Any

import psycopg
from conftest import Api, World, assert_problem

A = {
    "code": "A",
    "display_name": "白班",
    "color": "#4096ff",
    "state": "work",
    "segments": [{"start": "08:00", "end": "16:00"}],
    "paid_minutes": 480,
    "tags": ["day"],
}
N = A | {
    "code": "N",
    "display_name": "大夜班",
    "segments": [{"start": "00:00", "end": "08:00"}],
    "tags": ["night"],
}
OFF = {"code": "休", "display_name": "休息", "state": "rest", "tags": ["off"]}


def rule(rule_id: str, template: str, params: dict[str, Any], **extra: Any) -> dict[str, Any]:
    meta = extra.pop("meta", {})
    return {
        "rule": {"id": rule_id, "template": template, "business_label": rule_id, "params": params}
        | extra,
        "meta": meta,
    }


def setup(head: Api, world: World, staff: int = 3) -> dict[str, Any]:
    base = f"/wards/{world.ward}"
    shifts = {s["code"]: head.post(base + "/shift-types", s).json() for s in (A, N, OFF)}
    people = [
        head.post(
            base + "/staff",
            {"employee_no": f"E{i}", "name": f"合成{i}", "labels": ["N3" if i == 0 else "N1"]},
        ).json()
        for i in range(staff)
    ]
    return {"shifts": shifts, "staff": people}


def test_shift_type_crud_and_engine_validation(head: Api, world: World) -> None:
    """AC-14, AC-16."""
    base = f"/wards/{world.ward}/shift-types"
    created = head.post(base, A).json()
    assert created["code"] == "A" and created["version"] == 1
    assert created["segments"] == [{"start": "08:00", "end": "16:00", "day_offset": 0}]
    two_part = head.post(
        base,
        A
        | {
            "code": "两头",
            "segments": [{"start": "08:00", "end": "12:00"}, {"start": "16:00", "end": "20:00"}],
        },
    )
    assert two_part.status_code == 201

    cases = [
        (A | {"code": "X", "segments": []}, "SHIFT_STATE_MISMATCH"),
        (OFF | {"code": "Y", "paid_minutes": 60}, "SHIFT_STATE_MISMATCH"),
        (
            A | {"code": "Z", "segments": [{"start": "08:00", "end": "08:00"}]},
            "SEGMENT_ZERO_LENGTH",
        ),
        (
            A
            | {
                "code": "W",
                "segments": [
                    {"start": "08:00", "end": "12:00"},
                    {"start": "11:00", "end": "13:00"},
                ],
            },
            "SEGMENT_OVERLAP",
        ),
    ]
    for payload, code in cases:
        body = assert_problem(head.post(base, payload), 422, "VALIDATION_FAILED")
        assert any(e.get("code") == code for e in body["errors"]), body
    assert_problem(head.post(base, A | {"site": "nowhere"}), 422, "VALIDATION_FAILED")
    assert_problem(head.post(base, A | {"color": "red"}), 422, "VALIDATION_FAILED")
    assert_problem(head.post(base, A), 409, "SHIFT_CODE_TAKEN")

    patched = head.patch(f"{base}/{created['id']}", {"expected_version": 1, "site": "branch"})
    assert patched.status_code == 200 and patched.json()["site"] == "branch"
    assert_problem(
        head.patch(f"{base}/{created['id']}", {"expected_version": 1, "color": "#000000"}),
        409,
        "VERSION_CONFLICT",
    )
    assert_problem(
        head.patch(f"{base}/{created['id']}", {"expected_version": 2, "code": "B"}),
        422,
        "VALIDATION_FAILED",
    )
    versions = head.get(f"/wards/{world.ward}").json()
    assert versions["config_version"] == 3


def test_rule_set_versions_are_immutable_and_need_the_current_version(
    head: Api, world: World
) -> None:
    """AC-17."""
    setup(head, world)
    base = f"/wards/{world.ward}/rule-set"
    assert head.get(base).json()["version"] == 0
    v1 = [rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1})]
    first = head.put(base, {"expected_version": 0, "rules": v1, "note": "初版"})
    assert first.status_code == 201 and first.json()["version"] == 1
    assert_problem(head.put(base, {"expected_version": 0, "rules": v1}), 409, "VERSION_CONFLICT")
    v2 = v1 + [rule("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1})]
    assert head.put(base, {"expected_version": 1, "rules": v2}).json()["version"] == 2

    head_rs = head.get(base).json()
    assert head_rs["version"] == 2 and len(head_rs["rules"]) == 2
    old = head.get(f"{base}/versions/1").json()
    meta = old["rules"][0]["meta"]
    assert meta.pop("confirmed_at") and meta.pop("confirmed_by") == str(world.head_nurse)
    assert old["rules"] == [
        {
            "rule": v1[0]["rule"],
            "meta": {
                "source_level": "ward",
                "reason": None,
                "origin": "manual",
                "quote": None,
                "valid_from": None,
                "valid_until": None,
                "review_on": None,
                "reason_sensitive": False,
            },
            "description": "每天 白班 至少 1 人",
            "confirmed_by_name": "护士长甲",
        }
    ]
    assert old["note"] == "初版" and old["created_by"] == "护士长甲"
    assert [v["version"] for v in head.get(f"{base}/versions").json()] == [2, 1]
    assert_problem(head.get(f"{base}/versions/9"), 404, "RULE_SET_VERSION_NOT_FOUND")


def test_rule_errors_block_and_period_issues_warn(head: Api, world: World) -> None:
    """AC-18, AC-20."""
    setup(head, world)
    base = f"/wards/{world.ward}/rule-set"
    bad = [
        rule("ok", "T02", {"shifts": {"codes": ["A"]}, "min": 1}),
        rule("typo", "T02", {"shifts": {"codes": ["AA"]}, "min": 1}),
        rule(
            "range", "T06", {"basis": "work_days", "window": "rolling", "window_days": 1, "max": 5}
        ),
        rule("nope", "T99", {}),
    ]
    body = assert_problem(
        head.put(base, {"expected_version": 0, "rules": bad}), 422, "RULE_INVALID"
    )
    by_rule = {e["rule_id"]: e for e in body["errors"]}
    assert set(by_rule) == {"typo", "range", "nope"}
    assert by_rule["typo"]["code"] == "UNKNOWN_SHIFT"
    assert by_rule["typo"]["path"] == "rules[1].rule.params.shifts.codes"
    assert head.get(base).json()["version"] == 0

    warn = [
        rule(
            "n4-on-nights",
            "T02",
            {"staff": {"labels_any": ["N4"]}, "shifts": {"codes": ["N"]}, "min": 1},
        ),
        rule(
            "holiday",
            "T02",
            {"shifts": {"codes": ["A"]}, "dates": {"dates": ["2031-01-01"]}, "min": 1},
        ),
    ]
    dry = head.post(f"{base}/validate", {"rules": warn}).json()
    assert dry["valid"] is True and dry["errors"] == []
    assert {w["code"] for w in dry["warnings"]} == {"UNKNOWN_LABEL", "DATE_OUT_OF_HORIZON"}
    saved = head.put(base, {"expected_version": 0, "rules": warn})
    assert saved.status_code == 201
    assert saved.json()["warnings"] == dry["warnings"]

    dry_bad = head.post(f"{base}/validate", {"rules": bad}).json()
    assert dry_bad["valid"] is False
    assert {e["rule_id"] for e in dry_bad["errors"]} == {"typo", "range", "nope"}


def test_pairing_and_individual_rules_need_a_reason(head: Api, world: World) -> None:
    """AC-19."""
    s = setup(head, world)["staff"]
    base = f"/wards/{world.ward}/rule-set"
    apart = rule(
        "apart",
        "T08",
        {
            "staff_a": {"ids": [s[0]["code"]]},
            "staff_b": {"ids": [s[1]["code"]]},
            "shifts": {"states": ["work"]},
            "mode": "apart",
        },
    )
    personal = rule(
        "no-nights-S001",
        "T03",
        {"staff": {"ids": [s[0]["code"]]}, "shifts": {"codes": ["N"]}},
    )
    general = rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1})
    body = assert_problem(
        head.put(base, {"expected_version": 0, "rules": [general, apart, personal]}),
        422,
        "RULE_REASON_REQUIRED",
    )
    assert [e["path"] for e in body["errors"]] == ["rules[1].meta.reason", "rules[2].meta.reason"]
    apart["meta"] = {"reason": "两人是夫妻，科室约定不同班", "source_level": "ward"}
    personal["meta"] = {"reason": "本人申请，护士长同意", "source_level": "personal"}
    assert (
        head.put(base, {"expected_version": 0, "rules": [general, apart, personal]}).status_code
        == 201
    )


def test_config_changes_cannot_break_the_rule_set(head: Api, world: World) -> None:
    """AC-15."""
    s = setup(head, world)
    rules = [
        rule("cov-N", "T02", {"shifts": {"codes": ["N"]}, "min": 1}),
        rule(
            "wish",
            "T11",
            {
                "staff": {"ids": [s["staff"][1]["code"]]},
                "shifts": {"codes": ["A"]},
                "kind": "avoid",
            },
            priority="normal",
            meta={"reason": "本人意愿"},
        ),
    ]
    assert (
        head.put(
            f"/wards/{world.ward}/rule-set", {"expected_version": 0, "rules": rules}
        ).status_code
        == 201
    )
    night = s["shifts"]["N"]
    resp = head.post(
        f"/wards/{world.ward}/shift-types/{night['id']}/archive", {"expected_version": 1}
    )
    body = assert_problem(resp, 409, "RULES_WOULD_BREAK")
    assert {e["rule_id"] for e in body["errors"]} == {"cov-N"}
    person = s["staff"][1]
    resp = head.post(f"/wards/{world.ward}/staff/{person['id']}/archive", {"expected_version": 1})
    assert {e["rule_id"] for e in assert_problem(resp, 409, "RULES_WOULD_BREAK")["errors"]} == {
        "wish"
    }
    # nothing changed
    assert len(head.get(f"/wards/{world.ward}/staff").json()) == 3
    assert len(head.get(f"/wards/{world.ward}/shift-types").json()) == 3
    # an unrelated change is fine
    other = s["staff"][2]
    ok = head.post(f"/wards/{world.ward}/staff/{other['id']}/archive", {"expected_version": 1})
    assert ok.status_code == 200


def test_templates(head: Api, world: World) -> None:
    """AC-25."""
    listed = head.get("/ward-templates").json()
    assert [t["id"] for t in listed] == ["apn", "long_day_night", "apcn", "icu"]
    resp = head.post(
        f"/wards/{world.ward}/apply-template", {"template": "apn", "expected_version": 0}
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["rule_set_version"] == 1
    # no staff yet: label, pool and empty-selection issues are warnings, not errors
    assert {w["code"] for w in resp.json()["warnings"]} <= {
        "UNKNOWN_LABEL",
        "UNKNOWN_POOL",
        "EMPTY_SELECTION",
    }
    codes = [s["code"] for s in head.get(f"/wards/{world.ward}/shift-types").json()]
    assert codes == ["A", "P", "N", "夜下", "休"]
    rule_set = head.get(f"/wards/{world.ward}/rule-set").json()
    assert rule_set["note"] == "套用模板：APN 三班"
    again = head.post(
        f"/wards/{world.ward}/apply-template", {"template": "icu", "expected_version": 1}
    )
    assert_problem(again, 409, "WARD_NOT_EMPTY")


def test_audit_trail(head: Api, world: World, owner: psycopg.Connection) -> None:
    """AC-27."""
    s = setup(head, world, staff=1)
    head.put(
        f"/wards/{world.ward}/rule-set",
        {
            "expected_version": 0,
            "rules": [rule("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 1})],
        },
    )
    person = s["staff"][0]
    head.patch(
        f"/wards/{world.ward}/staff/{person['id']}", {"expected_version": 1, "name": "新名字"}
    )
    events = head.get(f"/wards/{world.ward}/audit-events").json()
    actions = [e["action"] for e in events]
    assert actions[:3] == ["staff.update", "rule_set.save", "staff.create"]
    assert actions.count("shift_type.create") == 3
    assert all(e["actor"] == "护士长甲" and len(e["trace_id"]) >= 16 for e in events)
    stored = owner.execute("SELECT detail::text FROM audit_event").fetchall()
    assert not any("合成" in d[0] or "新名字" in d[0] for d in stored)
