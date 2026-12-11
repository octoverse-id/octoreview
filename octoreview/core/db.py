"""Database helpers shared by every domain module."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import IntegrityError, OperationalError, connection, transaction

_SQLITE_UNIQUE = re.compile(r"UNIQUE constraint failed: (?P<columns>.+)$")
# PostgreSQL SQLSTATE query_canceled: the statement timeout (or a cancel request) stopped it.
_QUERY_CANCELED = "57014"

# Set while a transaction holds row locks taken through a lock-order helper. Storage calls assert
# it is unset: no network call may run under a row lock (docs/spec.md section 12).
_LOCKS_HELD: ContextVar[bool] = ContextVar("octoreview_locks_held", default=False)


@contextmanager
def holding_locks() -> Iterator[None]:
    token = _LOCKS_HELD.set(True)
    try:
        yield
    finally:
        _LOCKS_HELD.reset(token)


def locks_held() -> bool:
    return _LOCKS_HELD.get()


def unique_violation(exc: IntegrityError) -> str | None:
    """Identify which unique constraint an IntegrityError broke, on PostgreSQL and SQLite.

    PostgreSQL reports the constraint name (`diag.constraint_name`). SQLite reports only the
    column list (`UNIQUE constraint failed: reviews.entity_id, reviews.author_id`), returned as
    `columns:<list>`. Anything else (FK, CHECK) returns None, so callers never mistake it for a
    duplicate (docs/spec.md section 3.3).
    """

    cause = exc.__cause__
    diag = getattr(cause, "diag", None)
    sqlstate = getattr(cause, "sqlstate", None)
    if diag is not None and getattr(diag, "constraint_name", None):
        return diag.constraint_name if sqlstate in (None, "23505") else None
    match = _SQLITE_UNIQUE.search(str(cause or exc))
    if match:
        return "columns:" + match.group("columns").replace(" ", "")
    return None


@contextmanager
def statement_timeout(milliseconds: int) -> Iterator[None]:
    """Run the block in its own transaction (or savepoint) whose statements PostgreSQL cancels
    after `milliseconds`; a cancelled statement raises `OperationalError` (`query_canceled`).

    The limit is `set_config(..., is_local => true)`, the function form of `SET LOCAL`: it ends
    with the transaction, so it can never stay on a pooled connection. The helper opens the
    transaction itself, because `SET LOCAL` outside one would warn and do nothing, and a plain
    `SET` would outlive the request. Inside a caller's transaction the block is a savepoint,
    whose release would keep the limit until the caller commits, so the previous value is put
    back after the block; a cancelled block rolls back to the savepoint, which restores it.
    Other databases (SQLite, development and CI only) run the block without a limit.
    """

    if connection.vendor != "postgresql":
        yield
        return
    nested = connection.in_atomic_block
    with transaction.atomic():
        with connection.cursor() as cursor:
            if nested:
                cursor.execute("SELECT current_setting('statement_timeout')")
                previous = cursor.fetchone()[0]
            cursor.execute(
                "SELECT set_config('statement_timeout', %s, true)", [str(int(milliseconds))]
            )
        yield
        if nested:
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('statement_timeout', %s, true)", [previous])


def query_canceled(exc: OperationalError) -> bool:
    """True when PostgreSQL cancelled the statement (`statement_timeout`)."""

    return getattr(exc.__cause__, "sqlstate", None) == _QUERY_CANCELED
