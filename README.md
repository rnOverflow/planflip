# planflip

[![test](https://github.com/rnOverflow/planflip/actions/workflows/test.yml/badge.svg)](https://github.com/rnOverflow/planflip/actions/workflows/test.yml)

Find the Postgres queries that could suddenly become slow, with no deploy and no change in your data.

Postgres decides how to run a query using statistics about your tables. It builds them from a **random sample** of
rows, and re-draws that sample on its own whenever enough rows change. Most samples lead to the same decision. For
some queries an unlucky sample leads to a much slower one.

planflip re-draws the sample many times on a copy of your database, records which plan each query gets, times the
different plans, and tells you which queries depend on luck. With `--fix` it also searches for a setting that
removes the risk, and tests it.

## Example

Real data (stats.stackexchange.com), a published benchmark query, nothing changed between samples:

```
RISKY     q132.sql   67% of samples get a plan 31x slower than the best one   (95% interval 54% to 77%)
           67%        418 ms  Aggregate(Gather(Aggregate(Merge Join(Merge Join(Index Only Scan idx_comments_userid, ...
          ...
          fix: alter table "public"."comments" alter column "id" set statistics 1000; then ANALYZE
               tried it: worst plans 67% -> 0% of samples (95% interval up to 6%), slowest plan seen 418 ms -> 13.9 ms
```

## Use

Needs Python 3.10+ and Postgres 14 to 18.

```bash
pip install git+https://github.com/rnOverflow/planflip
```

```bash
planflip queries/ --dsn postgresql://localhost/my_copy --fix
```

`queries/` is a folder of `.sql` files, or name single files. To start from the queries that use the most time in
production (read from `pg_stat_statements`, where the role needs `pg_read_all_stats`):

```bash
planflip --top 50 --top-dsn postgresql://prod/app --dsn postgresql://localhost/my_copy
```

Those have `$1` in place of values, so planflip can show that a plan flips but not time it (Postgres 16+). Put a
version with real values in a `.sql` file to time it.

| Option | Meaning |
|---|---|
| `--runs 50` | samples to draw. A flip that happens 5% of the time is missed by 50 samples about 1 time in 13 |
| `--factor 2 --min-ms 1` | what counts as slow: this many times, and this many ms, slower than the best plan |
| `--timeout 10` | seconds before a slow plan is cut off |
| `--no-measure` | never execute any query, only look at plans |
| `--json` | output for scripts |

Exit code: 0 nothing risky, 1 at least one risky query, 2 an error. That makes it usable as a CI check.

| Verdict | Meaning |
|---|---|
| `RISKY` | the plan flips, and some plans are much slower |
| `HARMLESS` | the plan flips, but all plans are about as fast |
| `FLIPS` | the plan flips, but was not timed |
| `UNKNOWN` | every plan hit the timeout |
| `STABLE` | one plan in every sample; not listed, and never executed |

## Run it on a copy, not on production

- Each trial is a transaction that is rolled back, so your statistics and settings stay as they were. After drawing
  a sample the transaction turns read-only, so a query under test cannot write.
- It still reads a lot, holds a lock that blocks `VACUUM`, `ANALYZE` and schema changes on those tables during each
  trial, and resets the row-change counters autovacuum uses.
- The role must own the tables, because `ANALYZE` requires it.
- The copy should have production's data and settings. A small or fake dataset has different statistics.

## Does the prediction hold?

planflip's trials are rolled back, so the fair question is whether they match ordinary, committed `ANALYZE` runs.
On the public [STATS-CEB benchmark](https://github.com/Nathaniel-Han/End-to-End-CardEst-Benchmark) (real Stack
Exchange data, about 1 million rows, 146 queries, Postgres 16, one laptop):

| | |
|---|---|
| Queries whose plan depends on the sample | 24 of 146 |
| Of those, predicted share agrees with 200 fresh runs (95% intervals overlap) | 24 of 24, average difference 2.5 points |
| Called stable in 100 samples | 122 |
| Of those, flipped at least once in 200 fresh runs | 3 (one to three times each) |
| Flips that matter (at least 2x slower) | 4, the worst about 31x |
| Fixes found for those 4 | 3 remove the slow plan in all 60 re-tested samples, 1 has no proven fix |

These are analytical queries that join up to 7 tables. Expect fewer flips for simple lookups by key.

**The Clerk case.** [`bench/clerk.sql`](bench/clerk.sql) builds a 150-million-row table with a column that is almost
always `NULL`, using default Postgres settings. By arithmetic, 5% of samples should contain no value at all.
planflip saw a bad plan in 5% of 300 samples: 4.2 ms instead of 0.011 ms, or 384x slower. A separate run
([`bench/clerk_cause.py`](bench/clerk_cause.py)) confirms the cause: all 9 samples without a value gave the bad plan,
and none of the other 291 did. That is small
for one call and serious for a query that runs thousands of times a second. This is my reconstruction from Clerk's
description, not their schema or query.

Output is in [`bench/results`](bench/results). To repeat it, into empty databases:

```bash
bench/stats_setup.sh postgresql://localhost/ceb
python bench/validate.py postgresql://localhost/ceb bench/data/queries
planflip bench/data/queries --dsn postgresql://localhost/ceb --runs 100 --timeout 5
```

## Limits

- It finds flips caused by sampling. Data that grows, different parameter values and changed settings can also flip
  a plan, and it does not test those.
- "Stable" means not seen in the samples drawn. That is why the results carry intervals.
- A fix is only reported if the improvement is statistically clear, so rare flips need a higher `--runs`.
- `--fix` only tries higher statistics targets, on up to 8 columns. They make `ANALYZE` slower. Sometimes the better
  answer is another index, `CREATE STATISTICS`, or a rewritten query.
- Times are the best of up to three runs on a warm cache. On a cold cache the slow plan is usually worse.

## Similar tools

[RegreSQL](https://github.com/boringsql/regresql) compares plans with a saved baseline, and
[pg_hint_plan](https://github.com/ossc-db/pg_hint_plan) forces a plan you choose. I did not find a tool that
estimates how likely a flip is before it happens. If you know one, please open an issue.

## Source of the problem

[Clerk's postmortem of its outage on 19 February 2026](https://clerk.com/blog/2026-02-19-system-outage-postmortem)
(no individual author named). An automatic `ANALYZE` sampled a column that was 99.9996% `NULL`, saw only `NULL`s, and
Postgres switched a frequent query to a bad plan. Over 95% of traffic was rejected for about 90 minutes. Clerk wrote:

> we are auditing all of our queries to determine if others are at risk

planflip is that audit as a command. It is not affiliated with Clerk.

## Test

```bash
pip install -e ".[test]" && pytest
```

The tests start a throwaway Postgres with `initdb`, or use `PLANFLIP_TEST_DSN`.

## Licence

MIT
