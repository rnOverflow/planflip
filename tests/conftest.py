"""Tests run on a real Postgres: PLANFLIP_TEST_DSN if set, otherwise a throwaway server made with initdb."""
import os
import shutil
import subprocess
import tempfile

import psycopg
import pytest

BINS = [os.environ.get("PG_BIN", ""), "/opt/homebrew/opt/postgresql@16/bin", "/usr/lib/postgresql/16/bin"]


@pytest.fixture(scope="session")
def dsn():
    if os.environ.get("PLANFLIP_TEST_DSN"):
        yield os.environ["PLANFLIP_TEST_DSN"]
        return
    initdb = shutil.which("initdb") or next((f"{b}/initdb" for b in BINS if b and os.path.exists(f"{b}/initdb")), None)
    if not initdb:
        pytest.skip("no Postgres found: set PLANFLIP_TEST_DSN or PG_BIN")
    pg_ctl = os.path.join(os.path.dirname(initdb), "pg_ctl")
    env = {**os.environ, "LC_ALL": "en_US.UTF-8"}
    with tempfile.TemporaryDirectory(prefix="pf", dir="/tmp" if os.access("/tmp", os.W_OK) else None) as tmp:
        subprocess.run([initdb, "-D", f"{tmp}/d", "-U", "postgres", "-A", "trust"], check=True, capture_output=True, env=env)
        subprocess.run([pg_ctl, "-D", f"{tmp}/d", "-w", "-l", f"{tmp}/log", "-o",
                        f"-k {tmp} -c listen_addresses='' -c fsync=off -c shared_preload_libraries=pg_stat_statements", "start"],
                       check=True, stdout=subprocess.DEVNULL, env=env)
        try:
            yield f"host={tmp} user=postgres dbname=postgres"
        finally:
            subprocess.run([pg_ctl, "-D", f"{tmp}/d", "-m", "immediate", "stop"], capture_output=True)


@pytest.fixture(scope="session")
def data(dsn):
    """The shape of the Clerk outage in miniature: `parent` is NULL in all but 1 of 200 rows, and ANALYZE looks
    at 300 rows (statistics target 1), so about e^-1.5 = 22% of samples see no value at all. Those, and only those, lead to the slow plan."""
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("drop schema if exists pf cascade")
        c.execute("create schema pf")
        c.execute("""create table pf.jobs as select i as id, (random() * 2000)::int as owner,
                     case when i % 200 = 0 then i end as parent, repeat('x', 60) as body
                     from generate_series(1, 4000000) i""")
        c.execute("alter table pf.jobs set (autovacuum_enabled = off)")
        for column in ("id", "owner", "parent", "body"):
            c.execute(f"alter table pf.jobs alter {column} set statistics 1")
        c.execute("create index on pf.jobs(owner)")
        c.execute("create index on pf.jobs(parent)")
        c.execute("vacuum pf.jobs")
        c.execute("create table pf.notes as select i as id, 'k' || i as ref from generate_series(1, 200000) i")
        c.execute("create table pf.parted (id int, v int) partition by range (id)")
        c.execute("create table pf.parted_1 partition of pf.parted for values from (0) to (1000)")
        c.execute("insert into pf.parted select i, i from generate_series(0, 999) i")
        c.execute("analyze pf.notes")
        c.execute("analyze pf.jobs")
    return dsn


@pytest.fixture
def conn(data):
    with psycopg.connect(data, autocommit=True) as c:
        yield c
