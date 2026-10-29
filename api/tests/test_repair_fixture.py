"""AC-09 requires a constructed repairable case, not a lucky random roster."""

import test_changes
from conftest import Api, World
from wardkit import small_ward


def test_repair_fixture_has_a_verified_necessary_two_cell_replacement(head: Api, world: World):
    ward = small_ward(head, world)
    base, roster = test_changes.constructed_repair_roster(ward)
    assert roster["version"] == 1
    assert test_changes.violations_of(head, base, roster["cells"]) == set()

    absent, replacement, day = ward.code_of(1), ward.code_of(7), 6
    assert roster["cells"][absent][day] == "A"
    assert roster["cells"][replacement][day] == "休"
    gap = {code: list(row) for code, row in roster["cells"].items()}
    gap[absent][day] = "休"
    assert {item[0] for item in test_changes.violations_of(head, base, gap)} == {"cov-A"}
    repaired = {code: list(row) for code, row in gap.items()}
    repaired[replacement][day] = "A"
    assert test_changes.violations_of(head, base, repaired) == set()
    changes = {
        (code, index)
        for code, row in repaired.items()
        for index, shift in enumerate(row)
        if shift != roster["cells"][code][index]
    }
    assert changes == {(absent, day), (replacement, day)}
