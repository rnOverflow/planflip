"""Re-draw Postgres statistics many times and record which plan each query gets."""
from dataclasses import dataclass, field

import psycopg
from psycopg import sql

from .plans import brief, condition_words, has_parameters, interval, shape, split_sql, walk


@dataclass
class Plan:
    text: str
    runs: int = 0
    ms: float = None          # best of a few executions; None = not measured
    timed_out: bool = False   # then ms is the limit, so the real time is at least that


@dataclass
class Result:
    name: str
    sql: str
    plans: list = field(default_factory=list)
    error: str = None
    tables: set = field(default_factory=set)
    words: set = field(default_factory=set)      # identifiers in its conditions, used to look for a fix
    reference_ms: float = None                   # fastest time seen before a fix was tried

    @property
    def runs(self):
        return sum(p.runs for p in self.plans)

    @property
    def measured(self):
        return bool(self.plans) and all(p.ms is not None for p in self.plans)

    @property
    def best_ms(self):
        times = [p.ms for p in self.plans]
        return min(times if self.reference_ms is None else times + [self.reference_ms])

    def slowdown(self):
        """Slowest plan against fastest plan. None if it was not measured."""
        return max(p.ms for p in self.plans) / max(self.best_ms, 0.001) if self.measured else None

    def slow_plans(self, factor, min_ms):
        if not self.measured:
            return []
        return [p for p in self.plans if p.ms >= factor * self.best_ms and p.ms - self.best_ms >= min_ms]

    def slow_share(self, factor, min_ms):
        """(share of samples that got a slow plan, low, high) with a 95% interval."""
        hits = sum(p.runs for p in self.slow_plans(factor, min_ms))
        return (hits / self.runs if self.runs else 0.0, *interval(hits, self.runs))

    def verdict(self, factor, min_ms):
        if self.error:
            return "ERROR"
        if len(self.plans) < 2:
            return "STABLE"
        if not self.measured:
            return "FLIPS"
        if all(p.timed_out for p in self.plans):
            return "UNKNOWN"
        return "RISKY" if self.slow_plans(factor, min_ms) else "HARMLESS"


def explain(conn, query, analyze=False):
    if has_parameters(query):
        # Placeholders need the simple protocol, which would accept several statements, so check first.
        if len(split_sql(query)) != 1:
            raise psycopg.ProgrammingError("more than one statement")
        return conn.execute(f"explain (generic_plan, verbose, format json) {query}").fetchone()[0][0]
    options = "analyze, timing off, " if analyze else "verbose, "
    # binary=True uses the extended protocol, which refuses more than one statement per call.
    row = conn.execute(f"explain ({options}format json) {query}", binary=True).fetchone()
    return row[0][0]


def referenced_tables(conn, plan):
    """Tables in a plan as (schema, name). Partitions become their topmost parent."""
    found = set()
    for node in walk(plan):
        if node.get("Relation Name") and node.get("Schema"):
            found.add((node["Schema"], node["Relation Name"]))
    out = set()
    for schema, name in found:
        row = conn.execute(
            """with recursive up(oid, depth) as (
                   select c.oid, 0 from pg_class c join pg_namespace n on n.oid = c.relnamespace
                   where n.nspname = %s and c.relname = %s and c.relkind in ('r', 'p', 'm')
                   union all select i.inhparent, depth + 1 from pg_inherits i join up on i.inhrelid = up.oid)
               select n.nspname, c.relname from up join pg_class c on c.oid = up.oid
               join pg_namespace n on n.oid = c.relnamespace order by depth desc limit 1""", (schema, name)).fetchone()
        if row and row[0] != "pg_catalog":
            out.add(tuple(row))
    return out


def execution_ms(conn, query, timeout_ms, repeat):
    """Fastest of a few executions, so a cold cache is not mistaken for a slow plan."""
    best = None
    for attempt in range(repeat):
        try:
            with conn.transaction():
                conn.execute(f"set local statement_timeout = {int(timeout_ms)}")
                took = explain(conn, query, analyze=True)["Execution Time"]
        except psycopg.errors.QueryCanceled:
            return (best, False) if best is not None else (float(timeout_ms), True)
        best = took if best is None else min(best, took)
        if best >= 1000 and attempt:      # slow queries: one warm-up run and one real run are enough
            break
    return best, False


def sample(conn, queries, runs=50, measure=True, timeout_ms=10_000, repeat=3, setup=(), progress=None,
           reference_ms=None):
    """Check (name, sql) pairs. `setup` is SQL applied inside every trial, such as ALTER TABLE statements.

    Every trial is one transaction that is rolled back: the statistics it draws are never committed.
    After ANALYZE the transaction becomes read-only, so a query under test cannot write anything.

    A query is only executed once it has shown two different plans; `measure="all"` times every plan. A plan can
    only be timed in a trial that produces it, so there are up to `runs` extra trials, not counted in the
    shares, for plans still without a time.
    """
    results = [Result(name, text, reference_ms=reference_ms) for name, text in queries]
    for r in results:
        try:
            with conn.transaction(force_rollback=True):
                conn.execute("set transaction read only")
                r.tables = referenced_tables(conn, explain(conn, r.sql)["Plan"])
        except psycopg.Error as e:
            r.error = str(e).strip().splitlines()[0]
    live = [r for r in results if not r.error]
    tables = sorted(set().union(*(r.tables for r in live))) if live else []
    seen = {id(r): {} for r in live}

    def untimed(r):
        plans = seen[id(r)].values()
        return (measure and not r.error and not has_parameters(r.sql) and (measure == "all" or len(plans) > 1)
                and any(p.ms is None for p in plans))

    for trial in range(2 * runs if live else 0):
        counting = trial < runs
        active = [r for r in live if not r.error and (counting or untimed(r))]
        if not active:
            break
        with conn.transaction(force_rollback=True):
            conn.execute("set local lock_timeout = '10s'")
            for statement in setup:
                conn.execute(statement)
            for schema, name in tables:
                conn.execute(sql.SQL("analyze {}").format(sql.Identifier(schema, name)))
            conn.execute("set transaction read only")
            for r in active:
                try:
                    with conn.transaction():
                        tree = explain(conn, r.sql)["Plan"]
                        key = shape(tree)
                        if counting:
                            r.words |= condition_words(tree)
                            seen[id(r)].setdefault(key, Plan(brief(tree))).runs += 1
                        plan = seen[id(r)].get(key)
                        if plan and plan.ms is None and untimed(r):
                            plan.ms, plan.timed_out = execution_ms(conn, r.sql, timeout_ms, repeat)
                except psycopg.Error as e:
                    r.error = str(e).strip().splitlines()[0]
        if progress and counting:
            progress(trial + 1, runs)
    for r in live:
        r.plans = sorted(seen[id(r)].values(), key=lambda p: -p.runs)
    return results
