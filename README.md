# planflip

Find Postgres queries that could suddenly switch to a slow plan after a routine `ANALYZE`.

Postgres chooses how to run a query from statistics, and builds those from a random sample of rows. An unlucky
sample can turn a fast query into a slow one without a deploy or a data change. planflip re-draws the sample many
times on a copy of your database and reports which queries would sometimes get a much slower plan.

Early version, in progress.

```bash
pip install git+https://github.com/rnOverflow/planflip
planflip queries/ --dsn postgresql://localhost/my_copy
```

## Test

```bash
pip install -e ".[test]" && pytest
```
