"""Solve worker (S07 AC-08 .. AC-14).

Loop: claim a job through ``claim_solve_job`` (the only step that crosses
tenants), then work under the job's tenant with row-level security. The engine
runs in a thread while the main thread renews the lease and notices
cancellation. Usage:

    NSCHED_DATABASE_DSN=... python -m nsched_api.worker
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import uuid
from collections.abc import Callable
from typing import Any

from nsched_engine.problem.validate import ValidatedProblem, parse_problem
from nsched_engine.solve import SolveOptions, SolveResult, solve

from nsched_api.ai.bridge import BridgeClient, FakeBridge, make_bridge
from nsched_api.ai.gateway import deliver_events
from nsched_api.db import Database
from nsched_api.domain.joint_jobs import JOINT_WARD_COLUMNS, write_joint_result
from nsched_api.jobs import write_result
from nsched_api.privacy_crypto import PrivacyCipher
from nsched_api.settings import Settings

log = logging.getLogger("nsched_api.worker")

SolveFn = Callable[[ValidatedProblem, SolveOptions], SolveResult]

CRASH_MESSAGE = "生成过程出错，没有产生班表。请重新生成；如果反复出现，请联系实施人员"


class Worker:
    def __init__(
        self,
        db: Database,
        worker_id: str | None = None,
        lease_s: int = 60,
        heartbeat_s: float = 5.0,
        solve_fn: SolveFn = solve,
        cpu_workers: int | None = None,
        bridge: BridgeClient | None = None,
    ) -> None:
        self.db = db
        self.bridge = bridge  # delivers AI wake-up events left over by requests (S05)
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.lease_s = lease_s
        self.heartbeat_s = heartbeat_s
        self.solve_fn = solve_fn
        self.cpu_workers = cpu_workers or min(8, os.cpu_count() or 1)

    # -- claiming --------------------------------------------------------------------------

    def claim(self) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID] | None:
        with self.db.tx() as conn:
            row = conn.execute(
                "SELECT * FROM claim_solve_job(%s, %s)", (self.worker_id, max(1, self.lease_s))
            ).fetchone()
        if row is None or row["job_id"] is None:
            return None
        return row["job_id"], row["tenant_id"], row["ward_id"]

    def claim_joint(
        self,
    ) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, tuple[uuid.UUID, ...]] | None:
        with self.db.tx() as conn:
            row = conn.execute(
                "SELECT * FROM claim_joint_solve_job(%s, %s)",
                (self.worker_id, max(1, self.lease_s)),
            ).fetchone()
        if row is None or row["job_id"] is None:
            return None
        return (
            row["job_id"],
            row["tenant_id"],
            row["department_id"],
            tuple(row["ward_ids"] or ()),
        )

    def _renew(self, job_id: uuid.UUID, tenant_id: uuid.UUID, ward_id: uuid.UUID) -> bool:
        """Extend the lease; False when the job is no longer ours."""
        with self.db.tx_for_worker(tenant_id, ward_id) as conn:
            row = conn.execute(
                "UPDATE solve_job SET lease_until = now() + make_interval(secs => %s) "
                "WHERE id = %s AND worker_id = %s AND status = 'running' RETURNING id",
                (self.lease_s, job_id, self.worker_id),
            ).fetchone()
        return row is not None

    def _renew_joint(
        self,
        job_id: uuid.UUID,
        tenant_id: uuid.UUID,
        department_id: uuid.UUID,
        ward_ids: tuple[uuid.UUID, ...],
    ) -> bool:
        with self.db.tx_for_worker_multi(
            tenant_id, ward_ids, department_ids=(department_id,)
        ) as conn:
            row = conn.execute(
                "UPDATE joint_solve_job SET lease_until = now() + make_interval(secs => %s) "
                "WHERE id = %s AND worker_id = %s AND status = 'running' RETURNING id",
                (self.lease_s, job_id, self.worker_id),
            ).fetchone()
        return row is not None

    # -- processing ------------------------------------------------------------------------

    def run_once(self) -> uuid.UUID | None:
        claimed = self.claim()
        if claimed is not None:
            job_id, tenant_id, ward_id = claimed
            try:
                self._process(job_id, tenant_id, ward_id)
            except Exception:
                log.exception("job %s failed", job_id)
                self._fail(job_id, tenant_id, ward_id)
            return job_id

        claimed_joint = self.claim_joint()
        if claimed_joint is not None:
            job_id, tenant_id, department_id, ward_ids = claimed_joint
            try:
                self._process_joint(job_id, tenant_id, department_id, ward_ids)
            except Exception:
                log.exception("joint job %s failed", job_id)
                self._fail_joint(job_id, tenant_id, department_id, ward_ids)
            return job_id
        return None

    def run_forever(self, stop: threading.Event, poll_s: float = 1.0) -> None:
        while not stop.is_set():
            delivered = self.deliver()
            if self.run_once() is None and not delivered:
                stop.wait(poll_s)

    def deliver(self) -> int:
        if self.bridge is None:
            return 0
        try:
            return deliver_events(self.db, self.bridge)
        except Exception:
            log.error("AI event delivery unavailable")
            return 0

    def _load(
        self, job_id: uuid.UUID, tenant_id: uuid.UUID, ward_id: uuid.UUID
    ) -> tuple[dict, dict]:
        with self.db.tx_for_worker(tenant_id, ward_id) as conn:
            job = conn.execute(
                "SELECT id, ward_id, period_id, options, base_roster_version, kind, repair "
                "FROM solve_job "
                "WHERE id = %s",
                (job_id,),
            ).fetchone()
            assert job is not None
            input_row = conn.execute(
                "SELECT i.id, i.problem, i.rule_set_version, i.config_version, "
                "i.requests_version FROM solve_input i JOIN solve_job j ON j.input_id = i.id "
                "WHERE j.id = %s",
                (job_id,),
            ).fetchone()
            assert input_row is not None
        return job, input_row

    def _process(self, job_id: uuid.UUID, tenant_id: uuid.UUID, ward_id: uuid.UUID) -> None:
        job, input_row = self._load(job_id, tenant_id, ward_id)
        parsed = parse_problem(input_row["problem"])
        if parsed.problem is None:
            raise RuntimeError(f"stored input does not validate: {parsed.issues[:3]}")
        problem = parsed.problem
        options = SolveOptions(
            time_limit_s=job["options"]["solve_s"],
            workers=self.cpu_workers,
            diagnose=True,
            diagnose_time_limit_s=job["options"]["diagnose_s"],
        )
        box: dict[str, Any] = {}

        def target() -> None:
            try:
                box["result"] = self.solve_fn(problem, options)
            except BaseException as exc:  # reported by the main thread
                box["error"] = exc

        thread = threading.Thread(target=target, name=f"solve-{job_id}", daemon=True)
        thread.start()
        while thread.is_alive():
            thread.join(self.heartbeat_s)
            if thread.is_alive() and not self._renew(job_id, tenant_id, ward_id):
                log.warning("job %s: lease lost, abandoning", job_id)
                return
        if "error" in box:
            raise box["error"]
        self._finish(job, tenant_id, ward_id, input_row, problem, box["result"])

    def _finish(
        self,
        job: dict[str, Any],
        tenant_id: uuid.UUID,
        ward_id: uuid.UUID,
        input_row: dict[str, Any],
        problem: ValidatedProblem,
        result: SolveResult,
    ) -> None:
        with self.db.tx_for_worker(tenant_id, ward_id) as conn:
            current = conn.execute(
                "SELECT status, worker_id, cancel_requested FROM solve_job WHERE id = %s "
                "FOR UPDATE",
                (job["id"],),
            ).fetchone()
            if current is None or current["status"] != "running":
                return
            if current["worker_id"] != self.worker_id:
                return
            if current["cancel_requested"]:
                conn.execute(
                    "UPDATE solve_job SET status = 'cancelled', finished_at = now(), "
                    "lease_until = NULL WHERE id = %s",
                    (job["id"],),
                )
                conn.execute(
                    "DELETE FROM solve_period_lock "
                    "WHERE owner_kind = 'single' AND owner_job_id = %s",
                    (job["id"],),
                )
                return
            write_result(
                conn,
                job=job,
                tenant_id=tenant_id,
                ward_id=job["ward_id"],
                input_row=input_row,
                problem=problem,
                result=result,
            )

    def _fail(self, job_id: uuid.UUID, tenant_id: uuid.UUID, ward_id: uuid.UUID) -> None:
        with self.db.tx_for_worker(tenant_id, ward_id) as conn:
            updated = conn.execute(
                "UPDATE solve_job SET status = 'failed', finished_at = now(), lease_until = NULL, "
                "error = %s WHERE id = %s AND worker_id = %s AND status = 'running' RETURNING id",
                (CRASH_MESSAGE, job_id, self.worker_id),
            ).fetchone()
            if updated is not None:
                conn.execute(
                    "DELETE FROM solve_period_lock "
                    "WHERE owner_kind = 'single' AND owner_job_id = %s",
                    (job_id,),
                )

    def _load_joint(
        self,
        job_id: uuid.UUID,
        tenant_id: uuid.UUID,
        department_id: uuid.UUID,
        ward_ids: tuple[uuid.UUID, ...],
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        with self.db.tx_for_worker_multi(
            tenant_id, ward_ids, department_ids=(department_id,)
        ) as conn:
            job = conn.execute(
                "SELECT id, department_id, start_date, end_date, split_mode, problem, options "
                "FROM joint_solve_job WHERE id = %s",
                (job_id,),
            ).fetchone()
            assert job is not None
            job_wards = conn.execute(
                f"SELECT {JOINT_WARD_COLUMNS} FROM joint_solve_job_ward "
                "WHERE joint_job_id = %s ORDER BY ward_id, week_index",
                (job_id,),
            ).fetchall()
        return job, job_wards

    def _process_joint(
        self,
        job_id: uuid.UUID,
        tenant_id: uuid.UUID,
        department_id: uuid.UUID,
        ward_ids: tuple[uuid.UUID, ...],
    ) -> None:
        job, job_wards = self._load_joint(job_id, tenant_id, department_id, ward_ids)
        parsed = parse_problem(job["problem"])
        if parsed.problem is None:
            raise RuntimeError(f"stored joint input does not validate: {parsed.issues[:3]}")
        problem = parsed.problem
        options = SolveOptions(
            time_limit_s=job["options"]["solve_s"],
            workers=self.cpu_workers,
            diagnose=True,
            diagnose_time_limit_s=job["options"]["diagnose_s"],
        )
        box: dict[str, Any] = {}

        def target() -> None:
            try:
                box["result"] = self.solve_fn(problem, options)
            except BaseException as exc:
                box["error"] = exc

        thread = threading.Thread(target=target, name=f"joint-solve-{job_id}", daemon=True)
        thread.start()
        while thread.is_alive():
            thread.join(self.heartbeat_s)
            if thread.is_alive() and not self._renew_joint(
                job_id, tenant_id, department_id, ward_ids
            ):
                log.warning("joint job %s: lease lost, abandoning", job_id)
                return
        if "error" in box:
            raise box["error"]
        self._finish_joint(
            job, job_wards, tenant_id, department_id, ward_ids, problem, box["result"]
        )

    def _finish_joint(
        self,
        job: dict[str, Any],
        job_wards: list[dict[str, Any]],
        tenant_id: uuid.UUID,
        department_id: uuid.UUID,
        ward_ids: tuple[uuid.UUID, ...],
        problem: ValidatedProblem,
        result: SolveResult,
    ) -> None:
        with self.db.tx_for_worker_multi(
            tenant_id, ward_ids, department_ids=(department_id,)
        ) as conn:
            current = conn.execute(
                "SELECT status, worker_id, cancel_requested FROM joint_solve_job WHERE id = %s "
                "FOR UPDATE",
                (job["id"],),
            ).fetchone()
            if current is None or current["status"] != "running":
                return
            if current["worker_id"] != self.worker_id:
                return
            if current["cancel_requested"]:
                conn.execute(
                    "UPDATE joint_solve_job SET status = 'cancelled', finished_at = now(), "
                    "lease_until = NULL WHERE id = %s",
                    (job["id"],),
                )
                conn.execute(
                    "DELETE FROM solve_period_lock "
                    "WHERE owner_kind = 'joint' AND owner_job_id = %s",
                    (job["id"],),
                )
                return
            write_joint_result(
                conn,
                job=job,
                job_wards=job_wards,
                tenant_id=tenant_id,
                problem=problem,
                result=result,
            )

    def _fail_joint(
        self,
        job_id: uuid.UUID,
        tenant_id: uuid.UUID,
        department_id: uuid.UUID,
        ward_ids: tuple[uuid.UUID, ...],
    ) -> None:
        with self.db.tx_for_worker_multi(
            tenant_id, ward_ids, department_ids=(department_id,)
        ) as conn:
            updated = conn.execute(
                "UPDATE joint_solve_job SET status = 'failed', finished_at = now(), "
                "lease_until = NULL, error = %s "
                "WHERE id = %s AND worker_id = %s AND status = 'running' RETURNING id",
                (CRASH_MESSAGE, job_id, self.worker_id),
            ).fetchone()
            if updated is not None:
                conn.execute(
                    "DELETE FROM solve_period_lock "
                    "WHERE owner_kind = 'joint' AND owner_job_id = %s",
                    (job_id,),
                )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_env()
    db = Database(
        settings.database_dsn,
        privacy=PrivacyCipher(
            active_key_id=settings.privacy_active_key_id, keys=settings.privacy_keys
        ),
    )
    db.open()
    stop = threading.Event()
    bridge = make_bridge(settings.bridge_url, settings.bridge_token)
    # A fake bridge lives in the API process; requests deliver its events themselves.
    worker = Worker(db, bridge=None if isinstance(bridge, FakeBridge) else bridge)
    log.info("worker %s started", worker.worker_id)
    try:
        worker.run_forever(stop)
    except KeyboardInterrupt:
        stop.set()
    finally:
        db.close()


if __name__ == "__main__":
    main()
