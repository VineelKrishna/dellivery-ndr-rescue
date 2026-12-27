"""Pooled operations storage. Imported only when DATABASE_URL is configured."""
from contextlib import contextmanager

from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


def connection_pool(url):
    try:
        params = conninfo_to_dict(url)
    except Exception:
        raise ValueError("Invalid PostgreSQL DATABASE_URL") from None
    host = params.get("host", "")
    if not host or not params.get("dbname"):
        raise ValueError("DATABASE_URL requires a PostgreSQL host and database")
    if host not in {"localhost", "127.0.0.1", "::1"}:
        if params.get("sslmode") not in (None, "require", "verify-ca", "verify-full"):
            raise ValueError("Remote PostgreSQL connections require TLS")
        params.setdefault("sslmode", "require")
    # Avoid connection-specific prepared statements behind transaction poolers.
    params.update(row_factory=dict_row, prepare_threshold=None, connect_timeout=8)
    return ConnectionPool(kwargs=params, min_size=0, max_size=5, max_waiting=32,
                          timeout=15, max_idle=90, open=True, check=ConnectionPool.check_connection)


class PostgresSession:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, params=()):
        # Store SQL uses '?' exclusively as bind markers. Values stay separate.
        sql = query.replace("%", "%%").replace("?", "%s")
        return self.connection.execute(sql, params)

    def lock(self, key):
        self.execute("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", (key,))


@contextmanager
def transaction(pool):
    with pool.connection() as connection:
        # SET LOCAL is reset at commit, including on Neon's pooled endpoints.
        connection.execute("SET LOCAL search_path TO ndr_ops")
        yield PostgresSession(connection)
