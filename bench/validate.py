"""Does planflip predict what really happens? Compare its shares with fresh, ordinary, committed ANALYZE runs.

    python bench/validate.py DSN bench/data/queries --runs 100 --fresh 200
"""
import argparse

import psycopg

from planflip.cli import load_queries
from planflip.plans import interval, shape
from planflip.sampler import explain, sample

ap = argparse.ArgumentParser()
ap.add_argument("dsn")
ap.add_argument("paths", nargs="+")
ap.add_argument("--runs", type=int, default=100)
ap.add_argument("--fresh", type=int, default=200)
args = ap.parse_args()

queries = load_queries(args.paths)
with psycopg.connect(args.dsn, autocommit=True) as conn:
    predicted = sample(conn, queries, args.runs, measure=False)
    seen = [{} for _ in queries]
    for _ in range(args.fresh):
        conn.execute("analyze")
        for counts, (_, text) in zip(seen, queries):
            key = shape(explain(conn, text)["Plan"])
            counts[key] = counts.get(key, 0) + 1

flips = [(r, c) for r, c in zip(predicted, seen) if len(r.plans) > 1]
steady = [(r, c) for r, c in zip(predicted, seen) if len(r.plans) == 1]
agree = 0
errors = []
print("query      predicted  observed   (share of the most common plan)")
for r, counts in flips:
    said, saw = r.plans[0].runs / r.runs, max(counts.values()) / args.fresh
    low, high = interval(r.plans[0].runs, r.runs)
    low2, high2 = interval(max(counts.values()), args.fresh)
    ok = low <= high2 and low2 <= high
    agree += ok
    errors.append(abs(said - saw))
    print(f"{r.name:10} {said:8.0%} {saw:9.0%}   {'' if ok else 'DISAGREES'}")
missed = [(r.name, args.fresh - max(c.values())) for r, c in steady if len(c) > 1]
if flips:
    print(f"\n{len(flips)} of {len(queries)} queries flip. {agree} of {len(flips)} predictions agree within 95% intervals; "
          f"average difference {sum(errors) / len(errors):.1%}.")
print(f"{len(steady)} called stable, of which {len(missed)} flipped at least once in {args.fresh} fresh runs: {missed}")
