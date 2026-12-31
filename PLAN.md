# Plan

Condensed from the v0.1 specification.

## Principles

Native Ubuntu VM (4 GB RAM, 500 GB disk), no Docker. PostgreSQL; `psycopg` is
the only third-party package. Streaming, resumable imports. Original metadata preserved.
Interfaces share one engine. Long operations show progress. Reliability and
catalog coverage come before speed.

Disk planning: archives 250 GB, database 130 GB, temporary 30 GB, system
reserve 20 GB.

## Roadmap

| Phase | Deliverable | State |
|---|---|---|
| 1 | Foundation: config, schema, logging, CLI, disk monitoring | done |
| 2 | Import engine: JSONL(.gz), JSON, CSV, TSV, XML, checkpoints | done |
| 3 | Inventory, adapters, dataset fetching | done |
| 4 | Authors, identifiers, editions, files, merge history | done |
| 5 | Search | done |
| 6 | Download manager | dropped: OpenShelf must not download documents |
| 7 | REST API (stdlib server, polling, authentication) | done; no `/downloads` |
| 8 | Web UI and Telegram bot | done; Telegram untested against the real service |
| 9 | systemd, automated backups, security review | done; review checklists in [docs/reviews](docs/reviews/cross-check.md) |
| 10 | PostgreSQL instead of SQLite | done |
| 11 | Sharing with trusted friends: signed feeds, reputation, spam control | done; untested over a real network ([P2P](P2P.md)) |
| 12 | Sharing duplicate-merge decisions | later |

OpenShelf never downloads documents. Only catalog metadata is fetched.
