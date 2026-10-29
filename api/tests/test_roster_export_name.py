"""S21D AC-D3: only a draft export is named as a draft."""

from __future__ import annotations

from urllib.parse import unquote

from conftest import Api, World
from wardkit import make_period, small_ward


def _filename(head: Api, path: str) -> str:
    resp = head.get(path)
    assert resp.status_code == 200, resp.text
    disposition = resp.headers["Content-Disposition"]
    assert "filename*=UTF-8''" in disposition, disposition
    return unquote(disposition.split("filename*=UTF-8''", 1)[1])


def test_published_clean_export_is_not_named_draft(head: Api, world: World) -> None:
    ward = small_ward(head, world, n_staff=1, rules=[])
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    cells = {ward.code_of(0): ["休"] * 14}
    saved = head.post(base + "/rosters", {"expected_version": 0, "cells": cells})
    assert saved.status_code == 201 and saved.json()["publishable"] is True, saved.text

    draft_name = _filename(head, base + "/rosters/1/export.xlsx")
    assert draft_name.endswith("-草案.xlsx"), draft_name

    published = head.post(base + "/publish", {"expected_version": 1})
    assert published.status_code == 200, published.text
    name = _filename(head, base + "/rosters/1/export.xlsx")
    assert "草案" not in name and name.endswith(".xlsx"), name
    assert "v1" in name, name


def test_unpublished_version_after_publication_stays_a_draft(head: Api, world: World) -> None:
    ward = small_ward(head, world, n_staff=1, rules=[])
    period = make_period(ward)
    base = f"{ward.base}/periods/{period['id']}"
    cells = {ward.code_of(0): ["休"] * 14}
    assert head.post(base + "/rosters", {"expected_version": 0, "cells": cells}).status_code == 201
    assert head.post(base + "/publish", {"expected_version": 1}).status_code == 200
    second = head.post(
        base + "/rosters",
        {"expected_version": 1, "cells": cells, "unlock_reason": "合成草案"},
    )
    assert second.status_code == 201, second.text

    assert "草案" not in _filename(head, base + "/rosters/1/export.xlsx")
    assert _filename(head, base + "/rosters/2/export.xlsx").endswith("-草案.xlsx")
