# Catalog adapters

Every adapter reads local files. Some can also fetch them:

| Source | `catalog fetch` gets | Options | Incremental update |
|---|---|---|---|
| arxiv, iacr | OAI-PMH harvest | `--since --until --set` | `--since last` |
| crossref | REST API pages | `--since` or `--filter` required, `--until` | `--since last` |
| openalex | snapshot `works` parts | `--since` or `--max-files` required | `--since last` |
| gutenberg | `pg_catalog.csv.gz` | none | fetch again |
| custom | a file at `--url` (HTTPS) | `--url` | fetch again |

`annas-archive`, `zlibrary`, `libgen`, `scimag` and `scihub-refs` have no fetching:
register exports you are authorized to use.

The OpenAlex fetch and import were run against the real snapshot. The arXiv,
IACR, Crossref and Gutenberg fetchers have only been run against a local test
server.

For files you register by hand, use the same `--name` with a new `--version`. Unchanged records are skipped, changed ones updated, and the
previous version is marked `outdated`. Records that disappeared upstream are
kept. Validate any file first with `catalog inspect SOURCE FILE`.

Except for OpenAlex, the mappings were written against published field names and
tested with synthetic samples, **not against real dataset files**.

| Source | Obtain | Formats | External id | Mapped | Limitations |
|---|---|---|---|---|---|
| arxiv | [bulk metadata](https://info.arxiv.org/help/bulk_data.html) or OAI-PMH | JSONL, OAI XML | arXiv id | title, authors, year, abstract, DOI, journal | versions share one record; OAI deletions are skipped, not removed |
| iacr | OAI-PMH from eprint.iacr.org | OAI XML, JSONL | year/number | Dublin Core fields | year is taken from the ePrint number |
| gutenberg | `pg_catalog.csv` | CSV | Text# | title, authors, language | no publication year in the catalog |
| crossref | public data file or API results | JSONL, JSON (`items`) | DOI | title, authors, ORCID, ISBN, ISSN, journal, abstract | references and licences stay in the original record only; unpack tar releases first |
| openalex | snapshot `data/jsonl/works` parts | JSONL(.gz) | work id | title, authors, year, DOI, PMID, abstract | each part is its own dataset; `deleted_ids.csv.gz` is not applied |
| custom, annas-archive, zlibrary, libgen, scimag, scihub-refs | authorized exports | JSONL, JSON, CSV, TSV, XML | id / md5 / DOI | common field names, file format, size, hashes | the exact export layout varies; unmapped fields remain in the original record. SQL dumps are not read. |

Required configuration: none. `fetch.contact` is optional.

## Writing an adapter

Add a module in `openshelf/adapters/` with a class decorated `@register` that
subclasses `Adapter`, sets `source_id`, `display_name`, `formats` and implements
`normalize(raw)` using `self.build(...)`. It is discovered automatically; no
database or search change is needed. Run `openshelf init` to add it to the
registry.
