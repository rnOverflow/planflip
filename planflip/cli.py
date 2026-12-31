import argparse
import json
import os
import sys
from pathlib import Path

import psycopg

from . import __version__
from .fix import find_fix
from .plans import split_sql
from .sampler import sample

ORDER = {"RISKY": 0, "UNKNOWN": 1, "FLIPS": 2, "HARMLESS": 3, "ERROR": 4, "STABLE": 5}


def load_queries(paths):
    out = []
    for raw in paths:
        path = Path(raw)
        files = sorted(path.rglob("*.sql")) if path.is_dir() else [path]
        for file in files:
            statements = split_sql(file.read_text(encoding="utf-8"))
            for i, text in enumerate(statements, 1):
                out.append((f"{file.name}:{i}" if len(statements) > 1 else file.name, text))
    return out


def top_queries(dsn, count):
    """The statements that use the most time, from pg_stat_statements. Only reads."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = conn.execute(
            """select queryid, query from pg_stat_statements
               where dbid = (select oid from pg_database where datname = current_database())
                 and query ~* '^\\s*(select|with)\\M' and query !~* '\\mpg_(stat|catalog)'
               order by total_exec_time desc limit %s""", (count,)).fetchall()
    return [(f"queryid {queryid}", " ".join(split_sql(text)[:1])) for queryid, text in rows]


def duration(value):
    return f"{value / 1000:.1f} s" if value >= 1000 else f"{value:.3g} ms"


def ms(plan):
    if plan.ms is None:
        return "not timed"
    value = duration(plan.ms)
    return f"over {value}" if plan.timed_out else value


def plain(text):
    return "".join(c if c.isprintable() else " " for c in text)


def as_json(results, fixes, factor, min_ms):
    out = []
    for r in results:
        verdict = r.verdict(factor, min_ms)
        item = {"name": r.name, "sql": r.sql, "verdict": verdict, "error": r.error,
                "plans": [{"share": p.runs / r.runs, "ms": p.ms, "timed_out": p.timed_out, "plan": p.text} for p in r.plans]}
        if verdict == "RISKY":
            share, low, high = r.slow_share(factor, min_ms)
            item.update(slow_share=share, slow_share_95=[low, high], slowdown=r.slowdown())
            fix = fixes.get(r.name)
            item["fix"] = fix and {"statements": fix.statements, "worst_share_before": fix.before,
                                   "worst_share_after": fix.after, "worst_ms_before": fix.worst_before,
                                   "worst_ms_after": fix.worst_after}
        out.append(item)
    return json.dumps(out, indent=2)


def show(results, fixes, factor, min_ms):
    for r in sorted(results, key=lambda r: ORDER[r.verdict(factor, min_ms)]):
        verdict = r.verdict(factor, min_ms)
        if verdict == "STABLE":
            continue
        line = f"{verdict:8}  {r.name}"
        if verdict == "RISKY":
            share, low, high = r.slow_share(factor, min_ms)
            at_least = "at least " if any(p.timed_out for p in r.plans) else ""
            line += (f"   {share:.0%} of samples get a plan {at_least}{r.slowdown():.0f}x slower than the best one"
                     f"   (95% interval {low:.0%} to {high:.0%})")
        print(plain(line + (f"   {r.error}" if r.error else "")))
        for p in r.plans:
            print(plain(f"          {p.runs / r.runs:4.0%}  {ms(p):>12}  {p.text}"))
        if r.name in fixes:
            fix = fixes[r.name]
            if fix:
                print(plain(f"          {'helps' if fix.after else 'fix'}: {'; '.join(fix.statements)}; then ANALYZE"))
                print(f"               tried it: worst plans {fix.before:.0%} -> {fix.after:.0%} of samples (95% interval up to "
                      f"{fix.after_high:.0%}), slowest plan seen {duration(fix.worst_before)} -> {duration(fix.worst_after)}")
            else:
                print("          fix: none proven. Raise --runs if the slow plan is rare, or look at the query and its indexes")
    count = {}
    for r in results:
        verdict = r.verdict(factor, min_ms)
        count[verdict] = count.get(verdict, 0) + 1
    print(f"\n{len(results)} queries: " + ", ".join(f"{count[v]} {v.lower()}" for v in ORDER if v in count))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="planflip", description="Find Postgres queries that could suddenly switch to a "
                                 "slow plan after a routine ANALYZE. Run it on a copy of your database.")
    ap.add_argument("paths", nargs="*", help=".sql files, or folders of them")
    ap.add_argument("--dsn", default=os.environ.get("DATABASE_URL", ""), help="connection string (default: DATABASE_URL, then PG* variables)")
    ap.add_argument("--top", type=int, metavar="N", help="also check the N queries that use the most time, from pg_stat_statements")
    ap.add_argument("--top-dsn", help="where to read pg_stat_statements, for example production (default: --dsn)")
    ap.add_argument("--fix", action="store_true", help="for each risky query, search for a statistics target that helps, and test it")
    ap.add_argument("--json", action="store_true", help="print JSON")
    ap.add_argument("--runs", type=int, default=50, help="how many times to re-draw statistics (default 50)")
    ap.add_argument("--no-measure", action="store_true", help="only look at plans, never execute the queries")
    ap.add_argument("--timeout", type=float, default=10, help="seconds before a slow plan is cut off (default 10)")
    ap.add_argument("--factor", type=float, default=2, help="a plan is slow if it takes this many times the best one (default 2)")
    ap.add_argument("--min-ms", type=float, default=1, help="and is at least this many ms slower (default 1)")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args(argv)
    if args.runs < 1:
        ap.error("--runs must be at least 1")
    try:
        queries = load_queries(args.paths)
        if args.top:
            queries += top_queries(args.top_dsn or args.dsn, args.top)
    except OSError as e:
        ap.error(str(e))
    except psycopg.Error as e:
        print(f"planflip: cannot read pg_stat_statements: {str(e).strip()}", file=sys.stderr)
        return 2
    if not queries:
        ap.error("no SQL statements found: give .sql files or --top N")

    def progress(done, total):
        if sys.stderr.isatty():
            print(f"\r{done}/{total} samples", end="\n" if done == total else "", file=sys.stderr, flush=True)

    try:
        with psycopg.connect(args.dsn, autocommit=True) as conn:
            results = sample(conn, queries, args.runs, not args.no_measure, args.timeout * 1000, progress=progress)
            fixes = {r.name: find_fix(conn, r, args.factor, args.min_ms, args.runs, args.timeout * 1000)
                     for r in results if args.fix and r.verdict(args.factor, args.min_ms) == "RISKY"}
    except psycopg.Error as e:
        print(f"planflip: {str(e).strip()}", file=sys.stderr)
        return 2
    if args.json:
        print(as_json(results, fixes, args.factor, args.min_ms))
    else:
        show(results, fixes, args.factor, args.min_ms)
    verdicts = {r.verdict(args.factor, args.min_ms) for r in results}
    return 1 if "RISKY" in verdicts else 2 if "ERROR" in verdicts else 0
