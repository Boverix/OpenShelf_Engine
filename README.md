# OpenShelf Engine

An offline-first document catalog: it imports large metadata exports from several
catalogs into one SQLite database, keeps every original record, detects
duplicates and searches locally. Python 3.10+ standard library only.

## Quick start

```bash
python3 -m openshelf init
```

```bash
python3 -m openshelf catalog register crossref /path/to/works.jsonl.gz
```

```bash
python3 -m openshelf catalog import crossref
```

```bash
python3 -m openshelf search "distributed systems"
```

## Status

| Area | State |
|---|---|
| Schema, configuration, logging, disk limits | done |
| Streaming import, checkpoints, pause/resume | done |
| Catalog inventory and source adapters | done (local files) |
| Deduplication and unified metadata | done |
| Offline search, CLI | done |
| Fetching datasets over the network (OAI-PMH, snapshots) | not yet |
| Document download manager | not yet |
| REST API, web UI, Telegram | not yet |
| systemd units, scheduled backups | not yet |

OpenShelf currently downloads nothing: you supply the dataset files.

## Documentation

[PLAN](PLAN.md) · [ARCHITECTURE](ARCHITECTURE.md) · [INSTALL](INSTALL.md) ·
[CONFIGURATION](CONFIGURATION.md) · [CATALOGS](CATALOGS.md) ·
[IMPORTING](IMPORTING.md) · [CLI](CLI.md) · [OPERATIONS](OPERATIONS.md) ·
[CONTRIBUTING](CONTRIBUTING.md) · [API](API.md)

## Tests

```bash
python3 -m unittest
```

MIT licensed.
