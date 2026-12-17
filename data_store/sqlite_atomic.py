"""Small SQLite savepoints that also preserve a caller's outer transaction."""
from contextlib import contextmanager
import uuid


@contextmanager
def atomic_savepoint(conn):
    name = "sp_" + uuid.uuid4().hex
    conn.execute(f"SAVEPOINT {name}")
    try:
        yield
    except BaseException:
        conn.execute(f"ROLLBACK TO {name}")
        conn.execute(f"RELEASE {name}")
        raise
    else:
        conn.execute(f"RELEASE {name}")


def execute_statements(conn, script):
    """Execute migration SQL without executescript's implicit commit."""
    import sqlite3

    pending = ""
    for char in script:
        pending += char
        if char == ";" and sqlite3.complete_statement(pending):
            conn.execute(pending)
            pending = ""
    if pending.strip():
        conn.execute(pending)
