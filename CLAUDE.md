# OpenShelf

* OpenShelf MUST NOT download books, papers or other documents. It handles
  bibliographic metadata only. Do not add a document download manager.
* Python 3.10+. PostgreSQL is the database; `psycopg` (Ubuntu `python3-psycopg`)
  is the only third-party package. Keep it that way.
* Run `python3 -m unittest` before committing (needs a PostgreSQL database
  `openshelf_test`, or set `OPENSHELF_TEST_DATABASE_URL`).
