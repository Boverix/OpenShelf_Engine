# OpenShelf Engine

An offline-first document catalog: it imports large metadata exports from several
catalogs into one PostgreSQL database, keeps every original record, detects
duplicates and searches locally. Python 3.10+ with PostgreSQL (see
[INSTALL](INSTALL.md)).

## Purpose

OpenShelf is a study project. It works with bibliographic metadata only and does
not download books, papers or other documents. The author intends it for study,
as fair use or the local equivalent. That is a statement of intent, not a legal
determination, and it grants no rights over third-party data: check each
source's terms and the law where you are.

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
| "Where to find it" links from legitimate sources | done; see [CATALOGS](CATALOGS.md) |
| Fetching datasets (OAI-PMH, Crossref API, OpenAlex snapshot, Gutenberg) | done; see [CATALOGS](CATALOGS.md) for what has been tried against real servers |
| Downloading books or other documents | never, by design |
| REST API | done; see [API](API.md) |
| Web interface | done; run `api serve` and open it in a browser |
| systemd services, scheduled backups | done; see [OPERATIONS](OPERATIONS.md) |
| Sharing with trusted friends | done; see [P2P](P2P.md) |
| Telegram bot | done; see [TELEGRAM](TELEGRAM.md) |

Fetch a source's catalog metadata and import it in one step:

```bash
python3 -m openshelf catalog fetch gutenberg --import
```

Only bibliographic metadata is fetched, never the documents themselves.

## Documentation

[PLAN](PLAN.md) · [ARCHITECTURE](ARCHITECTURE.md) · [INSTALL](INSTALL.md) ·
[CONFIGURATION](CONFIGURATION.md) · [CATALOGS](CATALOGS.md) ·
[IMPORTING](IMPORTING.md) · [CLI](CLI.md) · [OPERATIONS](OPERATIONS.md) ·
[CONTRIBUTING](CONTRIBUTING.md) · [API](API.md) · [P2P](P2P.md) · [TELEGRAM](TELEGRAM.md)

## Tests

```bash
python3 -m unittest
```

MIT licensed.
