import psycopg
import pytest

from planflip.cli import main
from planflip.sampler import sample

RISKY = "select * from pf.jobs where owner = 7 and parent is not null"
STABLE = "select * from pf.notes where id = 5"


def stats(conn):
    return conn.execute("select attname, null_frac, n_distinct, correlation, most_common_freqs::text from pg_stats "
                        "where schemaname = 'pf' and tablename = 'jobs' order by 1").fetchall()


def test_finds_the_rare_slow_plan(conn):
    risky, stable = sample(conn, [("risky", RISKY), ("stable", STABLE)], runs=150)
    assert risky.verdict(2, 1) == "RISKY", risky
    share, _, _ = risky.slow_share(2, 1)
    assert abs(share - 0.22) < 0.15          # theory says 22%, see conftest; 0.15 is over 4 standard errors
    assert stable.verdict(2, 1) == "STABLE" and stable.runs == 150


def test_statistics_are_left_as_they_were(conn):
    before = stats(conn)
    assert before
    sample(conn, [("q", RISKY)], runs=3, measure=False)
    assert stats(conn) == before


@pytest.mark.parametrize("text", [
    "delete from pf.notes", "insert into pf.notes values (0, 'x')",
    "with d as (delete from pf.notes returning 1) select count(*) from d",
])
def test_writes_are_never_executed(conn, text):
    before = conn.execute("select count(*) from pf.notes").fetchone()
    result = sample(conn, [("w", text)], runs=2, measure="all")[0]
    assert "read-only" in result.error
    assert conn.execute("select count(*) from pf.notes").fetchone() == before


def test_two_statements_in_one_query_are_refused(conn):
    result = sample(conn, [("x", "select 1; drop table pf.notes")], runs=1)[0]
    assert result.error
    assert conn.execute("select to_regclass('pf.notes')").fetchone()[0]


def test_no_measure_never_runs_the_query(conn):
    result = sample(conn, [("s", "select pg_sleep(60) from pf.notes")], runs=2, measure=False)[0]
    assert result.plans[0].ms is None and not result.error


def test_a_stable_query_is_never_executed(conn):
    result = sample(conn, [("s", "select pg_sleep(60)")], runs=3)[0]
    assert result.verdict(2, 1) == "STABLE" and result.plans[0].ms is None


def test_timeout_is_reported_not_raised(conn):
    result = sample(conn, [("s", "select pg_sleep(60)")], runs=1, measure="all", timeout_ms=200)[0]
    assert result.plans[0].timed_out and result.plans[0].ms == 200


def test_one_broken_query_does_not_stop_the_rest(conn):
    bad, good = sample(conn, [("bad", "select nope"), ("good", STABLE)], runs=2)
    assert bad.verdict(2, 10) == "ERROR" and good.runs == 2


def test_a_partition_is_analysed_through_its_parent(conn):
    result = sample(conn, [("p", "select * from pf.parted where id = 5")], runs=1)[0]
    assert result.tables == {("pf", "parted")}


def test_command_line(data, tmp_path, capsys):
    (tmp_path / "ok.sql").write_text(STABLE)
    assert main([str(tmp_path), "--dsn", data, "--runs", "2"]) == 0
    assert "1 stable" in capsys.readouterr().out
    (tmp_path / "bad.sql").write_text("select nope")
    assert main([str(tmp_path), "--dsn", data, "--runs", "2"]) == 2
    assert main([str(tmp_path / "ok.sql"), "--dsn", "host=/nowhere"]) == 2


def test_risky_query_fails_the_command(data, tmp_path, capsys):
    (tmp_path / "risky.sql").write_text(RISKY)
    assert main([str(tmp_path), "--dsn", data, "--runs", "60"]) == 1
    assert "RISKY" in capsys.readouterr().out
