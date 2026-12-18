"""Every test runs against a fresh schema on a real PostgreSQL.

DATABASE_URL_TEST points at it (docker run -d --name leaddesk-pg -e POSTGRES_PASSWORD=pw -p 55432:5432 postgres:17).
With it unset the tests skip and say so; LEADDESK_REQUIRE_PG=1 (set in CI) turns the skip into a failure.
"""
import os
import pathlib

import psycopg
import pytest

URL = os.environ.get("DATABASE_URL_TEST")
REQUIRE = os.environ.get("LEADDESK_REQUIRE_PG") == "1"
SCHEMA = (pathlib.Path(__file__).parent.parent / "schema.sql").read_text(encoding="utf-8")


@pytest.fixture
def url():
    if not URL:
        if REQUIRE:
            pytest.fail("DATABASE_URL_TEST is not set and LEADDESK_REQUIRE_PG=1")
        pytest.skip("DATABASE_URL_TEST is not set")
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute("drop schema if exists leaddesk cascade")
        admin.execute(SCHEMA)
        admin.execute("insert into leaddesk.agents(name) values ('Ana'), ('Ben'), ('Retired')")
        admin.execute("update leaddesk.agents set active=false where name='Retired'")
    return URL


@pytest.fixture
def conn(url):
    from leaddesk import connect
    c = connect(url)
    yield c
    c.close()


@pytest.fixture
def agents(conn):
    return {name: i for i, name in conn.execute("select id, name from agents").fetchall()}
