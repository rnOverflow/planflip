-- The shape of Clerk's outage of 19 February 2026, with default Postgres settings and 150 million rows.
-- `parent` is NULL in all but 1 of 10,000 rows. ANALYZE looks at 30,000 rows, so about e^-3 = 5% of samples
-- contain no value at all, and Postgres then believes the column is always NULL. Needs about 15 GB of free disk.
create table jobs as
  select i as id, (random() * 3000000)::int as owner, case when i % 10000 = 0 then i end as parent, now() as created
  from generate_series(1, 150000000) i;
create index on jobs(owner);
create index on jobs(parent);
vacuum analyze jobs;
