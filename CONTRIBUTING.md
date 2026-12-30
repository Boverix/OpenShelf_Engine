# Contributing

Python 3.10+; `psycopg` is the only third-party package. Tests need PostgreSQL:

```bash
createdb openshelf_test
```

Run `python3 -m unittest` before
committing and add a test for each behaviour change. Never commit datasets or
databases. Schema changes need a `SCHEMA_VERSION` bump and a migration.
