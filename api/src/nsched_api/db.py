"""Connection pool and tenant-scoped transactions.

Every business query runs inside ``Database.tx(tenant_id)``, which sets the
``app.tenant_id`` session variable for that transaction only, so PostgreSQL
row-level security applies on top of the application's own checks (S03 AC-02).
Transactions are explicit context managers inside the endpoint, so they commit
before the response is sent.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any, LiteralString, cast

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from nsched_api.privacy_crypto import PrivacyCipher


class Conn(psycopg.Connection[dict[str, Any]]):
    """A dictionary connection with its Database instance's explicit keyring."""

    privacy: PrivacyCipher


def trusted(query: str) -> LiteralString:
    """Mark SQL assembled only from code-defined identifiers (column names taken from
    our own models, never from request values) as safe; values always go in params."""
    return cast(LiteralString, query)


def connect_dicts(dsn: str, *, privacy: PrivacyCipher | None = None) -> Conn:
    """A standalone autocommit connection returning dict rows (CLI, tests)."""
    conn = Conn.connect(dsn, autocommit=True)
    conn.row_factory = dict_row  # type: ignore[assignment]  # psycopg's overloads lose the row type
    result = cast(Conn, conn)
    result.privacy = privacy if privacy is not None else PrivacyCipher()
    return result


class Database:
    def __init__(
        self,
        dsn: str,
        min_size: int = 1,
        max_size: int = 10,
        *,
        privacy: PrivacyCipher | None = None,
    ) -> None:
        self.privacy = privacy if privacy is not None else PrivacyCipher()
        self.pool = ConnectionPool(
            dsn,
            connection_class=Conn,
            min_size=min_size,
            max_size=max_size,
            kwargs={"autocommit": True, "row_factory": dict_row},
            open=False,
        )

    def open(self) -> None:
        self.pool.open(wait=True)

    def close(self) -> None:
        self.pool.close()

    @contextmanager
    def tx(
        self,
        tenant_id: uuid.UUID | None = None,
        *,
        read_ward_ids: Collection[uuid.UUID] = (),
        write_ward_ids: Collection[uuid.UUID] = (),
        read_department_ids: Collection[uuid.UUID] = (),
        write_department_ids: Collection[uuid.UUID] = (),
        read_campus_ids: Collection[uuid.UUID] = (),
        write_campus_ids: Collection[uuid.UUID] = (),
        pregnancy_read_ward_ids: Collection[uuid.UUID] = (),
        pregnancy_write_ward_ids: Collection[uuid.UUID] = (),
        has_tenant_read_scope: bool = False,
        has_tenant_write_scope: bool = False,
        campus_data_read_ids: Collection[uuid.UUID] = (),
        campus_data_write_ids: Collection[uuid.UUID] = (),
        department_data_read_ids: Collection[uuid.UUID] = (),
        department_data_write_ids: Collection[uuid.UUID] = (),
        actor_role: str | None = None,
        actor_user_id: uuid.UUID | None = None,
        actor_staff_id: uuid.UUID | None = None,
    ) -> Iterator[Conn]:
        with self.pool.connection() as conn, conn.transaction():
            conn.privacy = self.privacy
            conn.execute(
                "SELECT "
                "set_config('app.tenant_id', %s, true), "
                "set_config('app.read_ward_ids', %s, true), "
                "set_config('app.write_ward_ids', %s, true), "
                "set_config('app.read_department_ids', %s, true), "
                "set_config('app.write_department_ids', %s, true), "
                "set_config('app.read_campus_ids', %s, true), "
                "set_config('app.write_campus_ids', %s, true), "
                "set_config('app.pregnancy_read_ward_ids', %s, true), "
                "set_config('app.pregnancy_write_ward_ids', %s, true), "
                "set_config('app.has_tenant_read_scope', %s, true), "
                "set_config('app.has_tenant_write_scope', %s, true), "
                "set_config('app.campus_data_read_ids', %s, true), "
                "set_config('app.campus_data_write_ids', %s, true), "
                "set_config('app.department_data_read_ids', %s, true), "
                "set_config('app.department_data_write_ids', %s, true), "
                "set_config('app.actor_role', %s, true), "
                "set_config('app.actor_user_id', %s, true), "
                "set_config('app.actor_staff_id', %s, true)",
                (
                    "" if tenant_id is None else str(tenant_id),
                    ",".join(str(x) for x in read_ward_ids),
                    ",".join(str(x) for x in write_ward_ids),
                    ",".join(str(x) for x in read_department_ids),
                    ",".join(str(x) for x in write_department_ids),
                    ",".join(str(x) for x in read_campus_ids),
                    ",".join(str(x) for x in write_campus_ids),
                    ",".join(str(x) for x in pregnancy_read_ward_ids),
                    ",".join(str(x) for x in pregnancy_write_ward_ids),
                    "true" if has_tenant_read_scope else "false",
                    "true" if has_tenant_write_scope else "false",
                    ",".join(str(x) for x in campus_data_read_ids),
                    ",".join(str(x) for x in campus_data_write_ids),
                    ",".join(str(x) for x in department_data_read_ids),
                    ",".join(str(x) for x in department_data_write_ids),
                    "" if actor_role is None else actor_role,
                    "" if actor_user_id is None else str(actor_user_id),
                    "" if actor_staff_id is None else str(actor_staff_id),
                ),
            )
            yield conn  # type: ignore[misc]

    def tx_for_principal(self, principal: Any) -> AbstractContextManager[Conn]:
        read_wards: Collection[uuid.UUID] = getattr(principal, "read_ward_ids", principal.ward_ids)
        write_wards: Collection[uuid.UUID] = getattr(
            principal,
            "write_ward_ids",
            principal.ward_ids if getattr(principal, "can_write", False) else (),
        )
        read_depts: Collection[uuid.UUID] = getattr(principal, "read_department_ids", ())
        write_depts: Collection[uuid.UUID] = getattr(principal, "write_department_ids", ())
        read_campuses: Collection[uuid.UUID] = getattr(principal, "read_campus_ids", ())
        write_campuses: Collection[uuid.UUID] = getattr(principal, "write_campus_ids", ())
        preg_read_wards: Collection[uuid.UUID] = getattr(principal, "pregnancy_read_ward_ids", ())
        preg_write_wards: Collection[uuid.UUID] = getattr(principal, "pregnancy_write_ward_ids", ())
        has_tenant_read: bool = bool(getattr(principal, "has_tenant_read_scope", False))
        has_tenant_write: bool = bool(getattr(principal, "has_tenant_write_scope", False))
        campus_data_read: Collection[uuid.UUID] = getattr(principal, "campus_data_read_ids", ())
        campus_data_write: Collection[uuid.UUID] = getattr(principal, "campus_data_write_ids", ())
        dept_data_read: Collection[uuid.UUID] = getattr(principal, "department_data_read_ids", ())
        dept_data_write: Collection[uuid.UUID] = getattr(principal, "department_data_write_ids", ())
        staff_id: uuid.UUID | None = getattr(principal, "staff_id", None)
        return self.tx(
            principal.tenant_id,
            read_ward_ids=read_wards,
            write_ward_ids=write_wards,
            read_department_ids=read_depts,
            write_department_ids=write_depts,
            read_campus_ids=read_campuses,
            write_campus_ids=write_campuses,
            pregnancy_read_ward_ids=preg_read_wards,
            pregnancy_write_ward_ids=preg_write_wards,
            has_tenant_read_scope=has_tenant_read,
            has_tenant_write_scope=has_tenant_write,
            campus_data_read_ids=campus_data_read,
            campus_data_write_ids=campus_data_write,
            department_data_read_ids=dept_data_read,
            department_data_write_ids=dept_data_write,
            actor_role=principal.role,
            actor_user_id=principal.user_id,
            actor_staff_id=staff_id,
        )

    def tx_for_scope(self, scope: Any) -> AbstractContextManager[Conn]:
        return self.tx_for_principal(scope.principal)

    def tx_for_worker(
        self, tenant_id: uuid.UUID, ward_id: uuid.UUID
    ) -> AbstractContextManager[Conn]:
        return self.tx(
            tenant_id,
            read_ward_ids=(ward_id,),
            write_ward_ids=(ward_id,),
            actor_role="worker",
        )

    def tx_for_worker_multi(
        self,
        tenant_id: uuid.UUID,
        ward_ids: Collection[uuid.UUID],
        *,
        department_ids: Collection[uuid.UUID] = (),
    ) -> AbstractContextManager[Conn]:
        wards = tuple(ward_ids)
        depts = tuple(department_ids)
        return self.tx(
            tenant_id,
            read_ward_ids=wards,
            write_ward_ids=wards,
            read_department_ids=depts,
            write_department_ids=depts,
            department_data_read_ids=depts,
            department_data_write_ids=depts,
            actor_role="worker",
        )
