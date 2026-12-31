#!/usr/bin/env bash
# Load the public STATS-CEB benchmark (real data from stats.stackexchange.com, 146 queries) into $1, an EMPTY database.
# The data is downloaded, not included here: https://github.com/Nathaniel-Han/End-to-End-CardEst-Benchmark
set -euo pipefail
dsn="${1:?usage: bench/stats_setup.sh DSN}"
here="$(cd "$(dirname "$0")" && pwd)"
repo="$here/data/stats"
[ -d "$repo" ] || git clone -q --depth 1 https://github.com/Nathaniel-Han/End-to-End-CardEst-Benchmark.git "$repo"
psql "$dsn" -q -v ON_ERROR_STOP=1 -f "$repo/datasets/stats_simplified/stats.sql"
for t in users posts postLinks postHistory comments votes badges tags; do
  psql "$dsn" -q -v ON_ERROR_STOP=1 -c "\\copy $t from '$repo/datasets/stats_simplified/$t.csv' csv header null ''"
done
psql "$dsn" -q -v ON_ERROR_STOP=1 -f "$repo/scripts/sql/stats_index.sql"
psql "$dsn" -q -c vacuum
mkdir -p "$here/data/queries"
n=0
while IFS= read -r line; do
  [ -n "$line" ] || continue
  n=$((n + 1))
  printf '%s\n' "${line#*||}" > "$here/data/queries/q$(printf %03d $n).sql"
done < "$repo/workloads/stats_CEB/stats_CEB.sql"
echo "loaded, $n queries in bench/data/queries"
