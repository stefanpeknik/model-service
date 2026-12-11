# Execution database migrations

Yoyo owns database creation and upgrades. `../rows.py` describes the current
ORM mapping; changing a mapped column alone does not change an existing database.
Application queries remain ORM-based. SQL here describes schema changes only.

## Apply migrations

Scheduler startup applies pending migrations automatically before starting its
worker. To apply them separately, set `DATABASE_URL` through your normal secret
configuration, then run from the repository root:

```sh
UV_CACHE_DIR=.cache/uv uv run --locked --offline python \
  -m model_service.control_plane.scheduler.store.migrate
```

The default schema is `model_service`. `--schema NAME` selects an isolated target
for local tests. PostgreSQL URLs and libpq DSNs are both supported. Credentials
are read from the environment, not passed as command-line arguments.

The initializer creates the target schema and serializes startup with a
PostgreSQL advisory lock, the only lock it takes. Yoyo tracks applied versions in
that schema, independently of other test or application schemas.
Each migration is transactional; the entire sequence is not one transaction.
An initialization failure prevents scheduler startup.

## Change the schema

1. Update the ORM mapping in `../rows.py`.
2. Add the next numbered migration here, for example
   `0002-add-example-column.sql`. Declare its predecessor and write the upgrade:

   ```sql
   -- Add an optional example column.
   -- depends: 0001-create-executions

   ALTER TABLE executions ADD COLUMN example TEXT;
   ```

   Tables are unqualified because the initializer sets the target search path.
   A template can also be created with `uv run yoyo new --sql` and this directory
   as its destination. No `yoyo.ini` or credentials file is required.
3. Try it by hand against a disposable database, both fresh and at the previous
   revision, with `migrate --schema NAME` (above). Preserve records and
   defaults, check repeated startup, and check failure rollback. No automated
   test covers migrations.

Never edit or rename an applied migration. Add a new migration instead. SQL
rollback files are optional; this queue does not perform automatic downgrade or
data-deleting rollback. Coordinate incompatible changes with application
deployment rather than running old and new schedulers against incompatible DDL.

## Baseline and interrupted migrations

`0001-create-executions.sql` is the baseline: the whole schema as of December
2026, when `0002-rename-invocation-parameters` and four indexes no query used
were folded out of it. Yoyo tracks migrations by ID, so a database created
before that keeps working: it has the same tables, plus the unused indexes
and `0002` in its history. An existing execution table without Yoyo history
makes initialization fail; nothing automatically deletes records or marks the
baseline as applied.

The initializer serializes migrations with a session advisory lock and takes no
Yoyo lock row, so a killed migration process leaves no lock behind: Postgres
releases the advisory lock when the session ends. Do not mark failed migrations
as applied. After an interruption, inspect both schema and history before
retrying; migration DDL and its history marker are separate commits in Yoyo.

See the [Yoyo documentation](https://ollycope.com/software/yoyo/latest/) for SQL
dependencies, authoring commands, and operator recovery commands. Use the
initializer above to keep schema creation and startup locking consistent.
