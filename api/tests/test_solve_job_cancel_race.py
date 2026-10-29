"""S21E: cancellation serializes with a real worker, via public HTTP outcomes."""

from __future__ import annotations

import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from typing import Any

import psycopg
import pytest
from conftest import Api, World, assert_problem
from fastapi import FastAPI
from wardkit import make_period, small_ward

from nsched_api.worker import Worker


def observe_transaction(monkeypatch: pytest.MonkeyPatch, key: str) -> tuple[Event, list[int]]:
    """Copy the S19 observer: record a real request's PID, leaving SQL unchanged."""
    ready, pids = Event(), []
    real_execute = psycopg.Connection.execute

    def execute(conn: Any, query: Any, params: Any = None, **kwargs: Any):
        if "INSERT INTO idempotency_record" in str(query) and params and params[2] == key:
            pids.append(conn.info.backend_pid)
            ready.set()
        return real_execute(conn, query, params, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", execute)
    return ready, pids


def wait_for_lock(
    owner: psycopg.Connection,
    holder_pid: int,
    contender: Future[Any],
    observed: tuple[Event, list[int]],
) -> None:
    """Only database-reported blocking proves the interleaving, never elapsed time."""
    ready, pids = observed
    assert ready.wait(10), "cancellation did not start its transaction"
    deadline = monotonic() + 10
    while not contender.done():
        row = owner.execute("SELECT pg_blocking_pids(%s)", (pids[0],)).fetchone()
        if row and holder_pid in row[0]:
            print(f"confirmed lock wait: cancellation PID {pids[0]} blocked by {holder_pid}")
            return
        assert monotonic() < deadline, "cancellation did not block on the worker"
        sleep(0.01)  # polling only; pg_blocking_pids is the scheduling evidence
    pytest.fail("cancellation completed before the worker released its row lock")


def test_claim_before_cancel_keeps_running_until_real_worker_discards_result(
    app: FastAPI,
    head: Api,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    owner: psycopg.Connection,
) -> None:
    """Claim owns the row: cancel must observe running, not overwrite it as queued."""
    ward = small_ward(head, world, n_staff=3, rules=[])
    period = make_period(ward, end="2026-12-13")
    created = head.post(f"{ward.base}/periods/{period['id']}/solve-jobs", {})
    assert created.status_code == 202, created.text
    job_id = created.json()["id"]
    worker = Worker(app.state.db, worker_id="s21e-claim-first", cpu_workers=1)
    claim_ready, release_claim = Event(), Event()
    loading, release_processing = Event(), Event()
    holder: list[int] = []
    observed = observe_transaction(monkeypatch, "cancel-after-claim")
    real_execute = psycopg.Connection.execute

    def execute(conn: Any, query: Any, params: Any = None, **kwargs: Any):
        sql = str(query)
        if "SELECT id, ward_id, period_id, options, base_roster_version, kind, repair" in sql:
            loading.set()
            assert release_processing.wait(30), "test did not release real worker processing"
        cursor = real_execute(conn, query, params, **kwargs)
        if "SELECT * FROM claim_solve_job" in sql:
            holder.append(conn.info.backend_pid)
            claim_ready.set()
            assert release_claim.wait(30), "test did not release real worker claim"
        return cursor

    monkeypatch.setattr(psycopg.Connection, "execute", execute)
    with ThreadPoolExecutor(max_workers=2) as pool:
        processing = pool.submit(worker.run_once)
        cancellation = None
        try:
            assert claim_ready.wait(10), "worker did not claim the queued job"
            cancellation = pool.submit(
                head.post,
                f"{ward.base}/solve-jobs/{job_id}/cancel",
                {},
                key="cancel-after-claim",
            )
            wait_for_lock(owner, holder[0], cancellation, observed)
            release_claim.set()
            assert loading.wait(10), "worker did not reach real input loading"
            response = cancellation.result(timeout=10)
        finally:
            release_claim.set()
            release_processing.set()
        assert processing.result(timeout=20) == uuid.UUID(job_id)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "running", response.text
    assert response.json()["cancel_requested"] is True
    completed = head.get(f"{ward.base}/solve-jobs/{job_id}")
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "cancelled" and completed.json()["result"] is None
    assert head.get(f"{ward.base}/periods/{period['id']}/rosters").json() == []
    actions = [
        event
        for event in head.get(ward.base + "/audit-events").json()
        if event["action"] == "solve_job.cancel" and event["target_id"] == job_id
    ]
    assert len(actions) == 1


def test_finish_before_cancel_preserves_success_and_rejects_cancel_without_audit(
    app: FastAPI,
    head: Api,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    owner: psycopg.Connection,
) -> None:
    """After finish takes the row, cancellation must re-read its committed success."""
    ward = small_ward(head, world, n_staff=3, rules=[])
    period = make_period(ward, end="2026-12-13")
    created = head.post(f"{ward.base}/periods/{period['id']}/solve-jobs", {})
    assert created.status_code == 202, created.text
    job_id = created.json()["id"]
    worker = Worker(app.state.db, worker_id="s21e-finish-first", cpu_workers=1)
    finish_ready, release_finish = Event(), Event()
    holder: list[int] = []
    observed = observe_transaction(monkeypatch, "cancel-after-finish")
    real_execute = psycopg.Connection.execute

    def execute(conn: Any, query: Any, params: Any = None, **kwargs: Any):
        cursor = real_execute(conn, query, params, **kwargs)
        if "SELECT status, worker_id, cancel_requested FROM solve_job" in str(query):
            holder.append(conn.info.backend_pid)
            finish_ready.set()
            assert release_finish.wait(30), "test did not release real worker completion"
        return cursor

    monkeypatch.setattr(psycopg.Connection, "execute", execute)
    with ThreadPoolExecutor(max_workers=2) as pool:
        processing = pool.submit(worker.run_once)
        cancellation = None
        try:
            assert finish_ready.wait(10), "real solve did not reach worker completion"
            cancellation = pool.submit(
                head.post,
                f"{ward.base}/solve-jobs/{job_id}/cancel",
                {},
                key="cancel-after-finish",
            )
            wait_for_lock(owner, holder[0], cancellation, observed)
        finally:
            release_finish.set()
        assert processing.result(timeout=20) == uuid.UUID(job_id)
        assert cancellation is not None
        response = cancellation.result(timeout=10)

    assert_problem(response, 409, "JOB_FINISHED")
    completed = head.get(f"{ward.base}/solve-jobs/{job_id}")
    assert completed.status_code == 200, completed.text
    done = completed.json()
    assert done["status"] == "succeeded" and done["cancel_requested"] is False
    assert done["result"]["publishable"] is True and done["result"]["roster_version"] == 1
    versions = head.get(f"{ward.base}/periods/{period['id']}/rosters").json()
    assert len(versions) == 1 and versions[0]["version"] == 1 and versions[0]["is_head"]
    actions = [
        event
        for event in head.get(ward.base + "/audit-events").json()
        if event["action"] == "solve_job.cancel" and event["target_id"] == job_id
    ]
    assert actions == []


def test_cancel_before_finish_discards_the_real_result(
    app: FastAPI,
    head: Api,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    owner: psycopg.Connection,
) -> None:
    """Cancellation owns the running row first: the real finish must wait, then discard."""
    ward = small_ward(head, world, n_staff=3, rules=[])
    period = make_period(ward, end="2026-12-13")
    created = head.post(f"{ward.base}/periods/{period['id']}/solve-jobs", {})
    assert created.status_code == 202, created.text
    job_id = created.json()["id"]
    worker = Worker(app.state.db, worker_id="s21e-cancel-first", cpu_workers=1)
    loading, release_processing = Event(), Event()
    cancel_locked, release_cancel = Event(), Event()
    finishing: list[int] = []
    cancel_pid: list[int] = []
    real_execute = psycopg.Connection.execute

    def execute(conn: Any, query: Any, params: Any = None, **kwargs: Any):
        sql = str(query)
        if "SELECT id, ward_id, period_id, options, base_roster_version, kind, repair" in sql:
            loading.set()
            assert release_processing.wait(30), "test did not release real worker processing"
        if "SELECT status, worker_id, cancel_requested FROM solve_job" in sql:
            finishing.append(conn.info.backend_pid)
        cursor = real_execute(conn, query, params, **kwargs)
        if "FROM solve_job WHERE id = %s AND ward_id = %s FOR UPDATE" in sql:
            cancel_pid.append(conn.info.backend_pid)
            cancel_locked.set()
            assert release_cancel.wait(30), "test did not release the locked cancellation"
        return cursor

    monkeypatch.setattr(psycopg.Connection, "execute", execute)
    path = f"{ward.base}/solve-jobs/{job_id}/cancel"
    with ThreadPoolExecutor(max_workers=2) as pool:
        processing = pool.submit(worker.run_once)
        cancellation = None
        try:
            assert loading.wait(10), "worker did not claim and start loading the job"
            cancellation = pool.submit(head.post, path, {}, key="cancel-before-finish")
            assert cancel_locked.wait(10), "cancellation did not lock the running job"
            release_processing.set()
            deadline = monotonic() + 20
            while True:
                if finishing:
                    row = owner.execute("SELECT pg_blocking_pids(%s)", (finishing[0],)).fetchone()
                    if row and cancel_pid[0] in row[0]:
                        print(f"confirmed lock wait: finish PID {finishing[0]} blocked by cancel")
                        break
                assert not processing.done(), "worker finished before cancellation released"
                assert monotonic() < deadline, "real finish did not block on the cancellation"
                sleep(0.01)  # polling only; pg_blocking_pids is the scheduling evidence
        finally:
            release_processing.set()
            release_cancel.set()
        assert cancellation is not None
        response = cancellation.result(timeout=10)
        assert processing.result(timeout=20) == uuid.UUID(job_id)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "running" and response.json()["cancel_requested"] is True
    completed = head.get(f"{ward.base}/solve-jobs/{job_id}").json()
    assert completed["status"] == "cancelled" and completed["result"] is None
    assert head.get(f"{ward.base}/periods/{period['id']}/rosters").json() == []
    actions = [
        event
        for event in head.get(ward.base + "/audit-events").json()
        if event["action"] == "solve_job.cancel" and event["target_id"] == job_id
    ]
    assert len(actions) == 1


def test_cancel_before_claim_is_skipped_and_idempotently_cancelled(
    app: FastAPI,
    head: Api,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker must skip a queued row owned by cancellation, then its cancelled row."""
    ward = small_ward(head, world, n_staff=3, rules=[])
    period = make_period(ward, end="2026-12-13")
    created = head.post(f"{ward.base}/periods/{period['id']}/solve-jobs", {})
    assert created.status_code == 202, created.text
    job_id = created.json()["id"]
    worker = Worker(app.state.db, worker_id="s21e-cancel-before-claim", cpu_workers=1)
    cancel_ready, release_cancel = Event(), Event()
    real_execute = psycopg.Connection.execute

    def execute(conn: Any, query: Any, params: Any = None, **kwargs: Any):
        cursor = real_execute(conn, query, params, **kwargs)
        sql = str(query)
        if "FROM solve_job WHERE id = %s AND ward_id = %s FOR UPDATE" in sql:
            cancel_ready.set()
            assert release_cancel.wait(30), "test did not release queued cancellation"
        return cursor

    monkeypatch.setattr(psycopg.Connection, "execute", execute)
    path = f"{ward.base}/solve-jobs/{job_id}/cancel"
    with ThreadPoolExecutor(max_workers=2) as pool:
        cancellation = pool.submit(head.post, path, {}, key="cancel-before-claim")
        try:
            assert cancel_ready.wait(10), "cancellation did not lock the queued job"
            # The real SQL SELECT has executed and owns the row lock. This call
            # reaches real SKIP LOCKED, not an injected claim result.
            processing = pool.submit(worker.run_once)
            assert processing.result(timeout=10) is None
        finally:
            release_cancel.set()
        response = cancellation.result(timeout=10)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled" and response.json()["attempts"] == 0
    replay = head.post(path, {}, key="cancel-before-claim")
    assert replay.status_code == 200 and replay.json() == response.json()
    assert replay.headers["Idempotent-Replayed"] == "true"
    assert worker.run_once() is None
    completed = head.get(f"{ward.base}/solve-jobs/{job_id}").json()
    assert completed["status"] == "cancelled" and completed["result"] is None
    assert head.get(f"{ward.base}/periods/{period['id']}/rosters").json() == []
    actions = [
        event
        for event in head.get(ward.base + "/audit-events").json()
        if event["action"] == "solve_job.cancel" and event["target_id"] == job_id
    ]
    assert len(actions) == 1
