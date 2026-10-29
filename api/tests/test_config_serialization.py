"""S19 AC-03: concurrent public writes cannot leave broken rule references."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from typing import Any

import psycopg
import pytest
from conftest import Api, World, assert_problem
from test_config import rule, setup

from nsched_api.domain import snapshot
from nsched_api.routes import rule_sets, shift_types, staff


def observe_transaction(monkeypatch: pytest.MonkeyPatch, key: str) -> tuple[Event, list[int]]:
    """Observe a request at the DB boundary without changing its query or result."""
    ready, pid = Event(), []
    real_execute = psycopg.Connection.execute

    def observed_execute(conn: Any, query: Any, params: Any = None, **kwargs: Any):
        if "INSERT INTO idempotency_record" in str(query) and params and params[2] == key:
            pid.append(conn.info.backend_pid)
            ready.set()
        return real_execute(conn, query, params, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", observed_execute)
    return ready, pid


def wait_for_contender(
    owner: psycopg.Connection,
    holder_pid: int,
    contender: Future[Any],
    observed: tuple[Event, list[int]],
) -> None:
    """Release the first request only after real completion or a proven lock wait.

    Database inspection schedules the race, never decides business correctness.
    A slow/unstarted contender times out as a failure, not as evidence of locking.
    """
    ready, pid = observed
    assert ready.wait(10), "the second request did not start its transaction"
    deadline = monotonic() + 10
    while not contender.done():
        row = owner.execute("SELECT pg_blocking_pids(%s)", (pid[0],)).fetchone()
        if row and holder_pid in row[0]:
            return
        assert monotonic() < deadline, "the second request neither finished nor waited for first"
        sleep(0.01)


@pytest.mark.parametrize("resource", ["staff", "shift-types"])
def test_rule_save_before_archive_preserves_its_reference(
    head: Api,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    owner: psycopg.Connection,
    resource: str,
) -> None:
    """A config write must recheck the rule committed by a concurrent save."""
    configured = setup(head, world)
    person = configured["staff"][0]
    target = person if resource == "staff" else configured["shifts"]["N"]
    archive_action = "staff.archive" if resource == "staff" else "shift_type.archive"
    base = f"/wards/{world.ward}"
    entry = rule(
        "personal-request",
        "T11",
        {"staff": {"ids": [person["code"]]}, "shifts": {"codes": ["N"]}, "kind": "avoid"},
        priority="normal",
        meta={"reason": "合成意愿"},
    )
    validated, release = Event(), Event()
    holder_pid = 0
    real_validate = rule_sets.validate_entries
    observed = observe_transaction(monkeypatch, "archive-second")

    def pause_after_validation(*args: Any, **kwargs: Any):
        nonlocal holder_pid
        result = real_validate(*args, **kwargs)
        holder_pid = args[0].info.backend_pid
        validated.set()
        assert release.wait(30), "test did not release the first request"
        return result

    # This hook only controls scheduling. Real validation and all HTTP writes run.
    monkeypatch.setattr(rule_sets, "validate_entries", pause_after_validation)
    with ThreadPoolExecutor(max_workers=2) as pool:
        saved = pool.submit(head.put, base + "/rule-set", {"expected_version": 0, "rules": [entry]})
        archived = None
        try:
            assert validated.wait(10), "rule save did not reach validation"
            archived = pool.submit(
                head.post,
                f"{base}/{resource}/{target['id']}/archive",
                {"expected_version": 1},
                key="archive-second",
            )
            wait_for_contender(owner, holder_pid, archived, observed)
        finally:
            release.set()
        save_response = saved.result(timeout=10)
        assert archived is not None
        archive_response = archived.result(timeout=10)

    assert save_response.status_code == 201, save_response.text
    assert_problem(archive_response, 409, "RULES_WOULD_BREAK")
    assert any(item["id"] == target["id"] for item in head.get(f"{base}/{resource}").json())
    current = head.get(base + "/rule-set").json()
    assert current["version"] == 1
    assert head.post(base + "/rule-set/validate", {"rules": current["rules"]}).json()["valid"]
    ward = head.get(base).json()
    assert (ward["config_version"], ward["rule_set_version"]) == (6, 1)
    actions = [event["action"] for event in head.get(base + "/audit-events").json()]
    assert actions.count("rule_set.save") == 1 and archive_action not in actions


@pytest.mark.parametrize("resource", ["staff", "shift-types"])
def test_archive_before_rule_save_rejects_the_missing_reference(
    head: Api,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    owner: psycopg.Connection,
    resource: str,
) -> None:
    """The later rule save must observe the completed archive, not its old row."""
    configured = setup(head, world)
    person = configured["staff"][0]
    target = person if resource == "staff" else configured["shifts"]["N"]
    routes = staff if resource == "staff" else shift_types
    archive_action = "staff.archive" if resource == "staff" else "shift_type.archive"
    base = f"/wards/{world.ward}"
    entry = rule(
        "personal-request",
        "T11",
        {"staff": {"ids": [person["code"]]}, "shifts": {"codes": ["N"]}, "kind": "avoid"},
        priority="normal",
        meta={"reason": "合成意愿"},
    )
    validated, release = Event(), Event()
    holder_pid = 0
    real_validate = routes.ensure_rules_still_valid
    observed = observe_transaction(monkeypatch, "rule-second")

    def pause_after_validation(*args: Any, **kwargs: Any):
        nonlocal holder_pid
        result = real_validate(*args, **kwargs)
        holder_pid = args[0].info.backend_pid
        validated.set()
        assert release.wait(30), "test did not release the first request"
        return result

    monkeypatch.setattr(routes, "ensure_rules_still_valid", pause_after_validation)
    archive_path = f"{base}/{resource}/{target['id']}/archive"
    with ThreadPoolExecutor(max_workers=2) as pool:
        archived = pool.submit(
            head.post, archive_path, {"expected_version": 1}, key="archive-first"
        )
        saved = None
        try:
            assert validated.wait(10), "archive did not reach validation"
            saved = pool.submit(
                head.put,
                base + "/rule-set",
                {"expected_version": 0, "rules": [entry]},
                key="rule-second",
            )
            wait_for_contender(owner, holder_pid, saved, observed)
        finally:
            release.set()
        archive_response = archived.result(timeout=10)
        assert saved is not None
        save_response = saved.result(timeout=10)

    assert archive_response.status_code == 200, archive_response.text
    assert_problem(save_response, 422, "RULE_INVALID")
    assert all(item["id"] != target["id"] for item in head.get(f"{base}/{resource}").json())
    assert head.get(base + "/rule-set").json()["version"] == 0
    ward = head.get(base).json()
    assert (ward["config_version"], ward["rule_set_version"]) == (7, 0)
    replay = head.post(archive_path, {"expected_version": 1}, key="archive-first")
    assert replay.status_code == 200 and replay.json() == archive_response.json()
    assert replay.headers["Idempotent-Replayed"] == "true"
    actions = [event["action"] for event in head.get(base + "/audit-events").json()]
    assert actions.count(archive_action) == 1 and "rule_set.save" not in actions


def test_job_snapshot_uses_one_configuration_version(
    head: Api, world: World, monkeypatch: pytest.MonkeyPatch, owner: psycopg.Connection
) -> None:
    """A saved input may not combine an old version with newly committed staff."""
    configured = setup(head, world)
    person = configured["staff"][0]
    base = f"/wards/{world.ward}"
    period = head.post(
        base + "/periods", {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ).json()
    reached_staff, release = Event(), Event()
    holder_pid = 0
    real_load_staff = snapshot.load_staff
    observed = observe_transaction(monkeypatch, "config-second")

    def pause_before_staff(*args: Any, **kwargs: Any):
        nonlocal holder_pid
        holder_pid = args[0].info.backend_pid
        reached_staff.set()
        assert release.wait(30), "test did not release snapshot assembly"
        return real_load_staff(*args, **kwargs)

    monkeypatch.setattr(snapshot, "load_staff", pause_before_staff)
    with ThreadPoolExecutor(max_workers=2) as pool:
        started = pool.submit(head.post, f"{base}/periods/{period['id']}/solve-jobs", {})
        updated = None
        try:
            assert reached_staff.wait(10), "snapshot did not reach the staff read"
            updated = pool.submit(
                head.patch,
                f"{base}/staff/{person['id']}",
                {"expected_version": 1, "target_minutes": 480},
                key="config-second",
            )
            wait_for_contender(owner, holder_pid, updated, observed)
        finally:
            release.set()
        job_response = started.result(timeout=10)
        assert updated is not None
        update_response = updated.result(timeout=10)

    assert job_response.status_code == 202, job_response.text
    assert update_response.status_code == 200, update_response.text
    saved = head.get(f"{base}/solve-jobs/{job_response.json()['id']}/input").json()
    assert saved["config_version"] == 6
    member = next(s for s in saved["problem"]["staff"] if s["id"] == person["code"])
    assert "target_minutes" not in member.get("params", {})
    assert head.get(base).json()["config_version"] == 7
    assert head.get(f"{base}/staff/{person['id']}").json()["target_minutes"] == 480
