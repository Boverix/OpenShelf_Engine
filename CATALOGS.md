# Catalog adapters

All adapters read **local files** you obtain yourself; none fetches anything.
Update strategy for all: register the new file (same `--name`, new `--version`)
and import it. Unchanged records are skipped, changed ones updated, and the
previous version is marked `outdated`. Records that disappeared upstream are
kept. Validate any file first with `catalog inspect SOURCE FILE`.

The mappings were written against each format's published field names and tested
with synthetic samples, **not against real dataset files**.

| Source | Obtain | Formats | External id | Mapped | Limitations |
|---|---|---|---|---|---|
| arxiv | [bulk metadata](https://info.arxiv.org/help/bulk_data.html) or OAI-PMH | JSONL, OAI XML | arXiv id | title, authors, year, abstract, DOI, journal | versions share one record; OAI deletions are skipped, not removed |
| iacr | OAI-PMH from eprint.iacr.org | OAI XML, JSONL | year/number | Dublin Core fields | year is taken from the ePrint number |
| gutenberg | `pg_catalog.csv` | CSV | Text# | title, authors, language | no publication year in the catalog |
| crossref | public data file or API results | JSONL, JSON (`items`) | DOI | title, authors, ORCID, ISBN, ISSN, journal, abstract | references and licences stay in the original record only; unpack tar releases first |
| openalex | snapshot `works` parts | JSONL(.gz) | work id | title, authors, year, DOI, PMID, abstract | register each part file separately |
| custom, annas-archive, zlibrary, libgen, scimag, scihub-refs | authorized exports | JSONL, JSON, CSV, TSV, XML | id / md5 / DOI | common field names, file format, size, hashes | the exact export layout varies; unmapped fields remain in the original record. SQL dumps are not read. |

Required configuration: none for any adapter.

## Writing an adapter

Add a module in `openshelf/adapters/` with a class decorated `@register` that
subclasses `Adapter`, sets `source_id`, `display_name`, `formats` and implements
`normalize(raw)` using `self.build(...)`. It is discovered automatically; no
database or search change is needed. Run `openshelf init` to add it to the
registry.
