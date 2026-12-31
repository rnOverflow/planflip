import json

import psycopg
import pytest

from planflip.cli import main
from planflip.fix import find_fix
from planflip.sampler import Plan, Result, sample
from test_sampler import RISKY, STABLE


def targets(conn):
    return conn.execute("select attname, attstattarget from pg_attribute where attrelid = 'pf.jobs'::regclass "
                        "and attnum > 0 order by 1").fetchall()


def test_finds_a_fix_that_works_when_really_applied(conn):
    before = targets(conn)
    risky = sample(conn, [("risky", RISKY)], runs=100)[0]      # 100: enough to prove 22% -> 0%
    fix = find_fix(conn, risky, 2, 1, runs=100)
    assert fix and fix.after < fix.before and len(fix.statements) == 1
    assert targets(conn) == before                       # only tried, never committed
    try:
        conn.execute(fix.statements[0])
        assert sample(conn, [("again", RISKY)], runs=40)[0].slow_share(2, 5)[0] == 0      # 5 ms: well clear of timing noise
    finally:
        for column, _ in before:
            conn.execute(f"alter table pf.jobs alter {column} set statistics 1")


def test_a_leftover_harmless_plan_does_not_hide_a_fix(conn, monkeypatch):
    before = Result("q", "", [Plan("good", 30, 0.01), Plan("meh", 10, 1.2), Plan("bad", 10, 40)])
    after = Result("q", "", [Plan("good", 35, 0.01), Plan("meh", 15, 1.2)], reference_ms=0.01)
    monkeypatch.setattr("planflip.fix.candidate_columns", lambda *a: [("s", "t", "c", 1000)])
    monkeypatch.setattr("planflip.fix.sample", lambda *a, **k: [after])
    fix = find_fix(conn, before, 2, 1, runs=50)
    assert (fix.before, fix.after, fix.worst_after) == (0.2, 0, 1.2)


def test_luck_is_not_called_a_fix(conn, monkeypatch):
    before = Result("q", "", [Plan("good", 49, 0.01), Plan("bad", 1, 40)])
    after = Result("q", "", [Plan("good", 50, 0.01)], reference_ms=0.01)
    monkeypatch.setattr("planflip.fix.candidate_columns", lambda *a: [("s", "t", "c", 1000)])
    monkeypatch.setattr("planflip.fix.sample", lambda *a, **k: [after])
    assert find_fix(conn, before, 2, 1, runs=50) is None


def test_a_permanently_slow_plan_is_not_a_fix():
    slow = Result("q", "", [Plan("bad", runs=50, ms=500)], reference_ms=1)
    assert slow.slow_share(2, 1)[0] == 1


def test_json(data, tmp_path, capsys):
    (tmp_path / "risky.sql").write_text(RISKY)
    assert main([str(tmp_path), "--dsn", data, "--runs", "100", "--fix", "--json"]) == 1
    item = json.loads(capsys.readouterr().out)[0]
    assert item["verdict"] == "RISKY" and item["fix"]["worst_ms_after"] < item["fix"]["worst_ms_before"]


def test_top_queries_with_placeholders(conn, data, capsys):
    if conn.info.server_version < 160000:
        pytest.skip("needs EXPLAIN (GENERIC_PLAN), Postgres 16+")
    try:
        conn.execute("create extension if not exists pg_stat_statements")
        conn.execute("select pg_stat_statements_reset()")
    except psycopg.Error:
        pytest.skip("pg_stat_statements is not loaded")
    conn.execute("select * from pf.jobs where owner = 9 and parent is not null")
    assert main(["--top", "5", "--dsn", data, "--runs", "40"]) == 0
    out = capsys.readouterr().out
    assert "FLIPS" in out and "queryid" in out and "not timed" in out


def test_several_statements_with_placeholders_are_refused(conn):
    result = sample(conn, [("x", "select $1; drop table pf.notes")], runs=1)[0]
    assert "more than one" in result.error
    assert conn.execute("select to_regclass('pf.notes')").fetchone()[0]
