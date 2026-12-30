---
name: practices-check
description: Check OpenShelf code, tests and packaging against Python, PostgreSQL, web and systemd best practices.
---

# Best practices check

* **Python**: swallowed or over-broad exceptions, unclosed resources, mutable shared
  state across threads, dead code and unused settings, very long functions.
* **PostgreSQL**: parameterized queries, transaction scope, indexes used (check with
  `EXPLAIN`), vacuum and growth of churned tables.
* **Tests**: run them; list important behaviour with no test, and tests that cannot fail.
* **Packaging**: `pip install .` in a fresh venv includes every package and `web/` file.
* **systemd**: `systemd-analyze verify`; restart and ordering behaviour.
* **Web**: keyboard use, labels, narrow screens.

Report only what would matter to someone running or changing the software, not style
preferences. Follow `CLAUDE.md`.
