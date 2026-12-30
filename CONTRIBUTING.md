# Contributing

## Project rules

* OpenShelf MUST NOT download books, papers or other documents. It handles
  bibliographic metadata only. Do not add a document download manager.
* Python 3.10+. PostgreSQL is the database; `psycopg` (Ubuntu `python3-psycopg`)
  is the only third-party package. Keep it that way.

## Development

Tests need a PostgreSQL database `openshelf_test`, or set
`OPENSHELF_TEST_DATABASE_URL`:

```bash
createdb openshelf_test
```

Run `python3 -m unittest` before
committing and add a test for each behaviour change. Never commit datasets or
databases. Schema changes need a `SCHEMA_VERSION` bump and a migration.

Review checklists for design, security and best practices are in
[docs/reviews](docs/reviews/cross-check.md).
