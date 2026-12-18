"""Explicit transactions on a caller-owned connection."""
from contextlib import contextmanager


@contextmanager
def transaction(connection, *, write=False):
    if connection.in_transaction:
        raise ValueError("Expected an idle connection")
    connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield connection
        connection.commit()
    except BaseException:
        if connection.in_transaction:
            connection.rollback()
        raise
