"""Postgres is opt-in and isolated to one fresh schema per fixture."""

import os
from uuid import uuid4

import pytest

PG = os.environ.get("DATATOOLS_TEST_PG")
STORES = ["sqlite", "postgres"] if PG else ["sqlite"]


@pytest.fixture(params=STORES)
def backend(tmp_path, request):
    """Yield kwargs for independent connections. Never touch an existing schema."""
    opts = dict(root=tmp_path)
    if request.param == "sqlite":
        yield opts
        return
    import psycopg

    schema = "test_" + uuid4().hex
    with psycopg.connect(PG, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{schema}"')
        try:
            yield dict(**opts, dsn=PG, schema=schema)
        finally:
            conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
