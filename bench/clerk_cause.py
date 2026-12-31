"""Is an all-NULL sample really what causes the bad plan? Count plans by what the sample saw.

    python bench/clerk_cause.py DSN 300
"""
import sys
from collections import Counter

import psycopg

from planflip.plans import brief
from planflip.sampler import explain

counts = Counter()
with psycopg.connect(sys.argv[1], autocommit=True) as conn:
    for _ in range(int(sys.argv[2])):
        with conn.transaction(force_rollback=True):
            conn.execute("analyze jobs")
            nulls = conn.execute("select null_frac from pg_stats where tablename = 'jobs' and attname = 'parent'").fetchone()[0]
            plan = brief(explain(conn, "select * from jobs where owner = 7 and parent is not null")["Plan"])
            counts["all NULL" if nulls == 1 else "saw a value", plan] += 1
for (sample, plan), n in sorted(counts.items()):
    print(f"{n:5}  {sample:12} {plan}")
