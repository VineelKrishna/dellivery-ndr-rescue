"""Run the same API contracts on a new, disposable loopback PostgreSQL database."""
import uuid
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch
from urllib.parse import urlsplit


@contextmanager
def postgres_operations(api, url):
    import psycopg
    from psycopg import sql

    target = urlsplit(url)
    if target.scheme not in ("postgres", "postgresql") or target.hostname not in ("localhost", "127.0.0.1", "::1") or target.query:
        raise ValueError("TEST_POSTGRES_URL must use loopback without connection options")
    database = "ndr_test_" + uuid.uuid4().hex
    name = sql.Identifier(database)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(name))
        try:
            config = replace(api.settings, database_url=target._replace(path="/" + database).geturl())
            store = api.Store(config.database_path, database_url=config.database_url)
            try:
                with patch.multiple(api, settings=config, store=store,
                                    agent=api.Agent(store, api.client_for, config),
                                    evaluations=api.EvaluationRegistry(config)):
                    yield
            finally:
                store.close()
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(name))
