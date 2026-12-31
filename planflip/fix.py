"""Look for a statistics target that stops a risky query from flipping, and prove it by sampling again."""
import math
from dataclasses import dataclass

from psycopg import sql

from .sampler import sample

MAX_COLUMNS = 8


@dataclass
class Fix:
    statements: list
    before: float
    after: float
    after_high: float      # top of the 95% interval
    worst_before: float    # slowest plan seen, in ms
    worst_after: float


def candidate_columns(conn, result):
    """Columns the query filters or joins on, with a higher target to try: (schema, table, column, target)."""
    default = int(conn.execute("show default_statistics_target").fetchone()[0])
    out = []
    for schema, table in sorted(result.tables):
        rows = conn.execute(
            """select a.attname, coalesce(nullif(a.attstattarget, -1), %s) from pg_attribute a
               join pg_class c on c.oid = a.attrelid join pg_namespace n on n.oid = c.relnamespace
               where n.nspname = %s and c.relname = %s and a.attnum > 0 and not a.attisdropped
               order by a.attnum""", (default, schema, table)).fetchall()
        for column, target in rows:
            if column in result.words and target < 10_000:
                out.append((schema, table, column, min(10_000, max(1000, target * 10))))
    return out


def find_fix(conn, result, factor, min_ms, runs, timeout_ms=10_000):
    """Try each column alone, then all together. Returns the simplest change shown to help, or None."""
    columns = candidate_columns(conn, result)[:MAX_COLUMNS]
    worst = max(p.ms for p in result.plans)
    # Judge a fix by the dangerous plans, those within 4x of the slowest one. Otherwise a harmless 1 ms
    # plan that remains would hide that a 40 ms plan is gone.
    factor = max(factor, worst / 4 / max(result.best_ms, 0.001))
    before, before_low, _ = result.slow_share(factor, min_ms)
    alter = [sql.SQL("alter table {} alter column {} set statistics {}").format(
        sql.Identifier(s, t), sql.Identifier(c), sql.Literal(n)).as_string(conn) for s, t, c, n in columns]
    attempts = [[a] for a in alter] + ([alter] if len(alter) > 1 else [])
    best = None
    for statements in attempts:
        # reference_ms: a change that makes the slow plan permanent must not look like a stable, good result.
        again = sample(conn, [(result.name, result.sql)], runs, measure="all", timeout_ms=timeout_ms, setup=statements,
                       reference_ms=result.best_ms)[0]
        if again.error or not again.measured:
            continue
        after, _, high = again.slow_share(factor, min_ms)
        if best is None or after < best.after:
            best = Fix(statements, before, after, high, worst, max(p.ms for p in again.plans))
        if after == 0:
            break
    # Newcombe's 95% interval for the difference of two shares: 0 of 50 after 1 of 50 proves nothing.
    if best and best.before - best.after > math.hypot(before - before_low, best.after_high - best.after):
        return best
    return None
