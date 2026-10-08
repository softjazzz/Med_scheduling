"""Connection pool and tenant-scoped transactions.

Every business query runs inside ``Database.tx(tenant_id)``, which sets the
``app.tenant_id`` session variable for that transaction only, so PostgreSQL
row-level security applies on top of the application's own checks (S03 AC-02).
Transactions are explicit context managers inside the endpoint, so they commit
before the response is sent.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, LiteralString, cast

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

Conn = psycopg.Connection[dict[str, Any]]


def trusted(query: str) -> LiteralString:
    """Mark SQL assembled only from code-defined identifiers (column names taken from
    our own models, never from request values) as safe; values always go in params."""
    return cast(LiteralString, query)


def connect_dicts(dsn: str) -> Conn:
    """A standalone autocommit connection returning dict rows (CLI, tests)."""
    conn = psycopg.connect(dsn, autocommit=True)
    conn.row_factory = dict_row  # type: ignore[assignment]  # psycopg's overloads lose the row type
    return cast(Conn, conn)


class Database:
    def __init__(self, dsn: str, min_size: int = 1, max_size: int = 10) -> None:
        self.pool = ConnectionPool(
            dsn,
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
    def tx(self, tenant_id: uuid.UUID | None = None) -> Iterator[Conn]:
        with self.pool.connection() as conn, conn.transaction():
            if tenant_id is not None:
                conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            yield conn  # type: ignore[misc]
