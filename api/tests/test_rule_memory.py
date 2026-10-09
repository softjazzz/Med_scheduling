"""S05 rule memory: provenance, confirmation, validity windows (AC-01 .. AC-03)."""

from __future__ import annotations

from datetime import date

from conftest import Api, World, assert_problem
from wardkit import BASE_RULES, entry, make_period, small_ward

from nsched_api.domain.patterns import _entry
from nsched_api.domain.rule_memory import attention, for_period
from nsched_api.domain.rules import RuleEntry
from nsched_api.domain.templates import TEMPLATES


def rules_of(head: Api, ward_id: str) -> dict[str, dict]:
    body = head.get(f"/wards/{ward_id}/rule-set").json()
    return {e["rule"]["id"]: e for e in body["rules"]}


def put(head: Api, ward_id: str, version: int, rules: list[dict]):
    return head.put(f"/wards/{ward_id}/rule-set", {"expected_version": version, "rules": rules})


def no_nights(code: str, **meta) -> dict:
    return entry(
        "no-nights",
        "T03",
        {"staff": {"ids": [code]}, "shifts": {"codes": ["N"]}},
        label="不上夜班",
        meta={"reason": "个人原因"} | meta,
    )


def test_new_and_changed_rules_are_confirmed_by_the_saver(head: Api, world: World) -> None:
    """AC-01: the server stamps confirmation; untouched rules keep theirs."""
    ward = small_ward(head, world)
    first = rules_of(head, ward.ward_id)
    stamp = first["cov-A"]["meta"]
    assert stamp["confirmed_at"] and stamp["confirmed_by"] == str(world.head_nurse)
    assert first["cov-A"]["confirmed_by_name"] == "护士长甲"
    assert stamp["origin"] == "manual" and stamp["reason_sensitive"] is False

    rules = [e | {} for e in BASE_RULES]
    rules[0] = entry("cov-A", "T02", {"shifts": {"codes": ["A"]}, "min": 3}, label="白班至少 3 人")
    # Client-supplied confirmation is ignored.
    rules[1] = rules[1] | {
        "meta": {"confirmed_by": "someone-else", "confirmed_at": "2020-01-01T00:00:00+00:00"}
    }
    rules.append(
        no_nights(
            ward.code_of(0),
            origin="interview",
            quote="小刘下个月起不上夜班",
            valid_from="2027-01-01",
            valid_until="2027-03-31",
            reason_sensitive=True,
        )
    )
    assert put(head, ward.ward_id, 1, rules).status_code == 201
    second = rules_of(head, ward.ward_id)
    assert second["cov-A"]["meta"]["confirmed_at"] > stamp["confirmed_at"]
    assert second["cov-N"]["meta"]["confirmed_at"] == first["cov-N"]["meta"]["confirmed_at"]
    assert second["cov-N"]["meta"]["confirmed_by"] == str(world.head_nurse)
    memo = second["no-nights"]["meta"]
    assert memo["origin"] == "interview" and memo["quote"] == "小刘下个月起不上夜班"
    assert memo["valid_from"] == "2027-01-01" and memo["valid_until"] == "2027-03-31"
    assert memo["reason_sensitive"] is True and memo["confirmed_at"]

    # A read sent back unchanged is accepted and changes nothing.
    head_rs = head.get(f"/wards/{ward.ward_id}/rule-set").json()
    assert put(head, ward.ward_id, 2, head_rs["rules"]).status_code == 201
    third = rules_of(head, ward.ward_id)
    assert {k: v["meta"] for k, v in third.items()} == {k: v["meta"] for k, v in second.items()}


def test_validity_must_not_end_before_it_starts(head: Api, world: World) -> None:
    """AC-01."""
    ward = small_ward(head, world)
    bad = [
        *BASE_RULES,
        no_nights(ward.code_of(0), valid_from="2027-03-01", valid_until="2027-02-28"),
    ]
    body = assert_problem(put(head, ward.ward_id, 1, bad), 422, "RULE_INVALID")
    assert [(e["code"], e["path"]) for e in body["errors"]] == [
        ("RULE_VALIDITY_INVALID", f"rules[{len(BASE_RULES)}].meta.valid_until")
    ]
    long = no_nights(ward.code_of(0), quote="长" * 501)
    assert_problem(put(head, ward.ward_id, 1, [*BASE_RULES, long]), 422, "VALIDATION_FAILED")
    bad_origin = no_nights(ward.code_of(0), origin="model")
    assert_problem(put(head, ward.ward_id, 1, [*BASE_RULES, bad_origin]), 422, "VALIDATION_FAILED")


def model(raw: dict) -> RuleEntry:
    return RuleEntry.model_validate(raw)


def test_rules_are_filtered_and_clipped_to_the_period() -> None:
    """AC-02 (S05-Q11)."""
    start, end = date(2027, 1, 1), date(2027, 1, 31)
    cov = {"shifts": {"codes": ["A"]}, "min": 2}
    entries = [
        model(entry("always", "T02", cov)),
        model(entry("past", "T02", cov, meta={"valid_until": "2026-12-31"})),
        model(entry("future", "T02", cov, meta={"valid_from": "2027-02-01"})),
        model(entry("whole", "T02", cov, meta={"valid_from": "2026-12-01"})),
        model(entry("clip", "T02", cov, meta={"valid_until": "2027-01-15"})),
        model(
            entry(
                "clip-range",
                "T02",
                cov | {"dates": {"range": {"start": "2027-01-10", "end": "2027-02-20"}}},
                meta={"valid_from": "2027-01-05", "valid_until": "2027-01-20"},
            )
        ),
        model(
            entry(
                "disjoint-range",
                "T02",
                cov | {"dates": {"range": {"start": "2027-01-25", "end": "2027-01-31"}}},
                meta={"valid_until": "2027-01-15"},
            )
        ),
        model(
            entry(
                "no-nights",
                "T03",
                {"staff": {"ids": ["S001"]}, "shifts": {"codes": ["N"]}},
                meta={"reason": "个人原因", "valid_until": "2027-01-20"},
            )
        ),
    ]
    rules, notices = for_period(entries, start, end)
    by_id = {r["id"]: r for r in rules}
    assert set(by_id) == {"always", "whole", "clip", "clip-range", "no-nights"}
    assert "dates" not in by_id["always"]["params"] and "dates" not in by_id["whole"]["params"]
    assert by_id["clip"]["params"]["dates"] == {
        "range": {"start": "2027-01-01", "end": "2027-01-15"}
    }
    assert by_id["clip-range"]["params"]["dates"] == {
        "range": {"start": "2027-01-10", "end": "2027-01-20"}
    }
    assert by_id["no-nights"] == entries[-1].rule  # not clippable: whole period
    assert [(n["rule_id"], n["code"]) for n in notices] == [("no-nights", "RULE_PARTIAL_PERIOD")]
    assert "2027-01-20" in notices[0]["message"]
    # The stored entries are not modified.
    assert "dates" not in entries[4].rule["params"]


def test_ledger_rules_are_never_clipped() -> None:
    """A fairness ledger's dates define what it counts; clipping would redefine it."""
    fair = model(
        entry(
            "fair",
            "T10",
            {"shifts": {"codes": ["N"]}, "dates": {"weekdays": [5, 6]}, "ledger_key": "weekend"},
            meta={"valid_until": "2027-01-10"},
        )
    )
    rules, notices = for_period([fair], date(2027, 1, 1), date(2027, 1, 31))
    assert rules == [fair.rule]
    assert [n["rule_id"] for n in notices] == ["fair"]


def test_attention_lists_expiring_and_review_due_rules() -> None:
    """AC-03 (14 days)."""
    cov = {"shifts": {"codes": ["A"]}, "min": 2}
    entries = [
        model(entry("plain", "T02", cov)),
        model(entry("soon", "T02", cov, meta={"valid_until": "2027-01-15"})),
        model(entry("later", "T02", cov, meta={"valid_until": "2027-01-16"})),
        model(entry("gone", "T02", cov, meta={"valid_until": "2027-01-01"})),
        model(entry("review", "T02", cov, meta={"review_on": "2027-01-02"})),
        model(entry("review-later", "T02", cov, meta={"review_on": "2027-01-03"})),
    ]
    found = attention(entries, date(2027, 1, 2))
    assert [(a["rule_id"], a["kind"], a["date"]) for a in found] == [
        ("gone", "expired", "2027-01-01"),
        ("review", "review_due", "2027-01-02"),
        ("soon", "expiring", "2027-01-15"),
    ]


def test_attention_and_period_notes_endpoints(head: Api, nurse: Api, world: World) -> None:
    """AC-02, AC-03 through the API."""
    ward = small_ward(head, world)
    rules = [
        *BASE_RULES,
        no_nights(ward.code_of(0), valid_until="2026-12-10", review_on="2026-12-01"),
    ]
    assert put(head, ward.ward_id, 1, rules).status_code == 201
    base = f"/wards/{ward.ward_id}/rule-set/attention"
    found = nurse.get(base, params={"on": "2026-12-01"})
    assert found.status_code == 200, found.text
    items = found.json()["items"]
    assert [(i["rule_id"], i["kind"]) for i in items] == [
        ("no-nights", "review_due"),
        ("no-nights", "expiring"),
    ]
    assert items[0]["description"] and items[0]["business_label"] == "不上夜班"
    assert head.get(base).status_code == 200  # defaults to today on the ward's clock

    period = make_period(ward)  # 2026-12-07 .. 2026-12-20
    notes = nurse.get(f"/wards/{ward.ward_id}/periods/{period['id']}/rule-notes")
    assert notes.status_code == 200, notes.text
    assert [n["rule_id"] for n in notes.json()["notices"]] == ["no-nights"]
    assert_problem(
        head.get(f"/wards/{world.foreign_ward}/rule-set/attention"), 403, "WARD_FORBIDDEN"
    )


def test_template_and_pattern_rules_record_their_origin() -> None:
    """S05-Q10: rules from a ward template or a history pattern say so."""
    for template in TEMPLATES.values():
        assert {e["meta"]["origin"] for e in template["rules"]} == {"template"}
    found = _entry("k", "T03", "不上夜班", {"staff": {"ids": ["S001"]}}, reason="历史规律")
    assert model(found).meta.origin == "history_pattern"


def test_sensitive_reasons_are_hidden_from_read_only_roles(
    head: Api, nurse: Api, world: World
) -> None:
    """PRD F14: sensitive reasons are for head nurses; others see "个人原因"."""
    ward = small_ward(head, world)
    rule = no_nights(ward.code_of(0), reason="家属住院需陪护", reason_sensitive=True, quote="原话")
    assert put(head, ward.ward_id, 1, [*BASE_RULES, rule]).status_code == 201
    mine = rules_of(head, ward.ward_id)["no-nights"]["meta"]
    assert mine["reason"] == "家属住院需陪护" and mine["quote"] == "原话"
    for path in ("/rule-set", "/rule-set/versions/2"):
        seen = nurse.get(f"/wards/{ward.ward_id}{path}").json()
        meta = {e["rule"]["id"]: e["meta"] for e in seen["rules"]}["no-nights"]
        assert meta["reason"] == "个人原因" and meta["quote"] is None
        assert "家属" not in str(seen)
