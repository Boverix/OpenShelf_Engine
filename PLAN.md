# Plan

Condensed from the v0.1 specification.

## Principles

Native Ubuntu VM (4 GB RAM, 500 GB disk), no Docker. SQLite + FTS5. No required
third-party packages. Streaming, resumable imports. Original metadata preserved.
Interfaces share one engine. Long operations show progress. Reliability and
catalog coverage come before speed.

Disk planning: archives 250 GB, database 130 GB, documents 70 GB, temporary
30 GB, system reserve 20 GB.

## Roadmap

| Phase | Deliverable | State |
|---|---|---|
| 1 | Foundation: config, schema, logging, CLI, disk monitoring | done |
| 2 | Import engine: JSONL(.gz), JSON, CSV, TSV, XML, checkpoints | done |
| 3 | Inventory, adapters, dataset fetching | done |
| 4 | Authors, identifiers, editions, files, merge history | done |
| 5 | Search | done |
| 6 | Download manager: resolver, queue, verification, quarantine, quotas | pending |
| 7 | REST API (stdlib server, polling, authentication) | done, except `/downloads` (needs phase 6) |
| 8 | Web UI and Telegram bot | pending |
| 9 | systemd, automated backups, security review | pending |

Downloads are only ever made from sources authorized for retrieval. Metadata
ingestion and document retrieval stay separate operations and permissions.
