# Architecture

```
cli.py, api/  ->  service.py, engine.py (imports)   search/   catalog/
               |                    |               |
          adapters/  importers/  metadata/ (normalize, store, deduplicate)
               \_______________ database.py (PostgreSQL) __________________/
```

Interfaces call the engine and never the reverse.

## Data model

* `sources`, `datasets` - the inventory.
* `source_records` - one per (source, external id), with the original record
  (zlib-compressed JSON) and the adapter's normalized form.
* `documents` - derived from its source records: per field, the first non-empty
  value in import order. Rebuilt whenever a record changes or documents merge.
* `identifiers`, `files` - owned by source records, pointing at documents.
* `authors`, `document_authors`, `duplicate_candidates`, `merge_history`.
* `jobs`, `checkpoints`, `import_errors`.
* `peers`, `quarantine`, `flags`, `tombstones`. `source_records.origin` names the
  friend who supplied a record.
* `documents.search` is a weighted `tsvector` (title, author, publisher, rest).

Each edition or translation is its own document. Documents sharing a title and
first author are listed as related editions.

## Duplicate rules

Attached automatically: same DOI; same ISBN when title, language, edition, type
and DOI do not conflict; same arXiv, IACR, OpenAlex, PMID, Gutenberg id or file
hash when DOIs do not conflict. Recorded for review only: conflicting identifier
matches, and same title + first author surname + year.

`p2p/` (sharing with friends, see [P2P](P2P.md)) sits beside the engine and
writes records through the same `metadata/store.py`.

## Ranking

All query words must match. The 1,000 best matches by word weight relative to
document length (an exact title first) are then reordered, rewarding whole
words, every word in the title, and the words as a phrase. Word rarity weighting
was tried on 22,199 real records and did not help.

## Writing

`store.upsert_many` writes a batch's unmatched records with a few statements;
anything that could be a duplicate or an update goes one record at a time.
Record writers (imports, merges, syncs) hold one advisory lock; searches and job
control do not wait for it.

## Guarantees

A batch commits records, errors, counters and checkpoint in one transaction.
One fetch and one import run at a time (a file lock the kernel releases if the process dies).
A dataset is marked `imported` only after the whole stream was read.
