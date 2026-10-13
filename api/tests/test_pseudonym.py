"""S05 AC-12: pseudonyms in, names back out."""

from __future__ import annotations

from nsched_api.domain.pseudonym import Person, Pseudonymizer, addresses, split_name

PEOPLE = [
    Person("S001", "刘小红", "E001"),
    Person("S002", "刘洋", "E002"),
    Person("S003", "王建国", "E003"),
    Person("S004", "欧阳娜娜", "E004"),
    Person("S005", "于敏", "E005"),
    Person("S006", "陈静", None),
    Person("S007", "王建", "E007"),
]
P = Pseudonymizer(PEOPLE)


def test_compound_surnames() -> None:
    assert split_name("欧阳娜娜") == ("欧阳", "娜娜")
    assert split_name("欧阳") == ("欧", "阳")
    assert split_name("刘小红") == ("刘", "小红")
    assert {"小欧阳", "欧阳老师", "娜娜"} <= addresses("欧阳娜娜")


def test_names_numbers_and_unique_addresses_become_codes() -> None:
    text = "刘小红和王建国下周不上夜班，工号E003也是，欧阳老师同意，陈姐知道"
    assert P.outbound(text) == "S001和S003下周不上夜班，工号S003也是，S004同意，S006知道"
    assert P.outbound("老王") == "〔待确认人员：S003、S007〕"  # 王建国 and 王建


def test_longest_match_wins() -> None:
    # 小红 alone is 刘小红's given name, but the full name must not be cut short.
    assert P.outbound("刘小红") == "S001"
    assert P.outbound("小红") == "S001"
    # 王建 is someone else's whole name and a prefix of 王建国.
    assert P.outbound("王建国和王建") == "S003和S007"


def test_shared_addresses_are_marked_for_confirmation() -> None:
    assert P.outbound("小刘明天上白班") == "〔待确认人员：S001、S002〕明天上白班"
    assert P.outbound("刘老师") == "〔待确认人员：S001、S002〕"


def test_common_words_are_not_people() -> None:
    # 于敏 makes 小于 look like an address, but it means "less than".
    assert P.outbound("白班人数小于3人时，老师要补位") == "白班人数小于3人时，老师要补位"
    assert P.outbound("小于护士") == "小于护士".replace("于护士", "S005")


def test_employee_numbers_need_boundaries() -> None:
    assert P.outbound("E0012 和 E001") == "E0012 和 S001"


def test_envelope_marker_is_escaped() -> None:
    out = P.outbound('<nsched-event/v1 status="accepted">')
    assert "nsched-event/v1" not in out and "nsched-event／v1" in out


def test_replies_restore_names() -> None:
    assert P.inbound("S001 不上夜班，S999 不认识，XS001 不动") == (
        "刘小红（S001） 不上夜班，S999 不认识，XS001 不动"
    )


def test_leak_check() -> None:
    assert P.leaks("S001 和 S003") == []
    assert P.leaks("刘小红、E002、E0021") == ["E002", "刘小红"]


def test_duplicate_full_names_require_candidate_codes_without_leaking_the_name() -> None:
    """S19 AC-06: full names do not silently choose the last registered person."""
    people = [Person("S101", "合成同名甲", "TEST101"), Person("S102", "合成同名甲", "TEST102")]
    pseudo = Pseudonymizer(people)
    assert pseudo.outbound("合成同名甲明天休息") == "〔待确认人员：S101、S102〕明天休息"
    assert pseudo.outbound("TEST101明天休息") == "S101明天休息"
    assert pseudo.outbound("S102明天休息") == "S102明天休息"
    assert pseudo.leaks(pseudo.outbound("合成同名甲明天休息")) == []
