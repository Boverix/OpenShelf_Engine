---
name: design-check
description: Check OpenShelf's architecture, data model, job handling and documentation for design problems.
---

# Design check

Read the code, not only the documents, and look for:

* **Boundaries**: interfaces (`cli.py`, `api/`, `telegram.py`, `web/`) call the engine,
  never the reverse; the same operation is not implemented twice.
* **Data model**: constraints and indexes match the queries; what can become
  orphaned or inconsistent after merge, delete, peer removal or restore.
* **Concurrency**: which writers hold the advisory lock and file locks; check-then-act
  races; long transactions; deadlock between locks.
* **Jobs**: every state can be left; a crash at any line resumes without losing or
  duplicating records.
* **Scale** (target 4 GB RAM, millions of records): unbounded memory, unbounded tables,
  per-row queries, `COUNT(*)` and offsets on large sets.
* **Upgrades**: a schema change has a version bump and a migration.
* **Spec and docs**: claims in `*.md` and requirements in `PLAN.md` match behaviour.
