# Catalog adapters

Most adapters can import local files; some also fetch source data. Anna's Archive is streamed directly from HTTPS into PostgreSQL:

| Source | `catalog fetch` gets | Options | Incremental update |
|---|---|---|---|
| arxiv, iacr | OAI-PMH harvest | `--since --until --set` | `--since last` |
| crossref | REST API pages | `--since` or `--filter` required, `--until` | `--since last` |
| openalex | snapshot `works` parts | `--since` or `--max-files` required | `--since last` |
| gutenberg | `pg_catalog.csv.gz` | none | fetch again |
| custom | a file at `--url` (HTTPS) | `--url` | fetch again |
| annas-archive | HTTPS JSON array streamed into PostgreSQL torrent tables | `--url` | fetch again; resume from checkpoint |
| openlibrary | search API results, up to 50,000 works | `--filter "QUERY"` required | fetch again |

`zlibrary`, `libgen`, `scimag` and `scihub-refs` are registered metadata adapters for local exports you are authorized to use. They do not scrape live websites or fetch remote catalogs; register an authorized export with `catalog inspect/register`, then import it. Z-Library IDs are retained as source identifiers; LibGen MD5 values are retained as file hashes so they can later be matched to torrent manifest entries. Anna's Archive accepts a user-supplied
HTTPS URL to its torrent metadata JSON feed (including a Wayback snapshot). The feed
is parsed incrementally and written to PostgreSQL in batches; the complete JSON is
not downloaded to the local archive directory. Resume requires a stable ETag or
Last-Modified response header. A resumed run re-reads the feed from the beginning
and skips records already committed; it does not keep a local copy.

Fetch and import in one operation (the feed is imported as it arrives):

```bash
python3 -m openshelf catalog fetch annas-archive --url 'https://web.archive.org/web/<snapshot>/https://annas-archive.gl/dyn/torrents.json'
```

Do not run `catalog import annas-archive` afterwards: this source has no local
JSON dataset file. The fetch command performs the import itself.

All five fetchers were run against the real servers with narrow requests, and
the results imported. Gutenberg returned its whole catalog; the others a small
slice. A full arXiv or IACR harvest has not been run.

For files you register by hand, use the same `--name` with a new `--version`. Unchanged records are skipped, changed ones updated, and the
previous version is marked `outdated`. Records that disappeared upstream are
kept. Validate any file first with `catalog inspect SOURCE FILE`.

The arxiv, iacr, gutenberg, crossref and openalex mappings were spot-checked on
real data. The export adapters (`custom` and below) were tested **only with
synthetic samples**.

| Source | Obtain | Formats | External id | Mapped | Limitations |
|---|---|---|---|---|---|
| arxiv | [bulk metadata](https://info.arxiv.org/help/bulk_data.html) or OAI-PMH | JSONL, OAI XML | arXiv id | title, authors, year, abstract, DOI, journal | year comes from the id (first submission); versions share one record; a record arXiv marks deleted is removed here and withdrawn from friends |
| iacr | OAI-PMH from eprint.iacr.org | OAI XML, JSONL | year/number | Dublin Core fields | year is taken from the ePrint number |
| gutenberg | `pg_catalog.csv` | CSV | Text# | title, authors, language | no publication year in the catalog |
| crossref | public data file or API results | JSONL, JSON (`items`) | DOI | title, authors, ORCID, ISBN, ISSN, journal, abstract | references and licences stay in the original record only; unpack tar releases first |
| openalex | snapshot `data/jsonl/works` parts | JSONL(.gz) | work id | title, authors, year, DOI, PMID, abstract | each part is its own dataset; `deleted_ids.csv.gz` is not applied |
| custom, zlibrary, libgen, scimag, scihub-refs | authorized local exports | JSONL, JSON, CSV, TSV, XML | source ID / MD5 / DOI | common field names, file format, size, hashes | registered adapters; no live scraping or remote fetching. Z-Library IDs and LibGen MD5 hashes are preserved for cross-source linking. SQL dumps are not read. |
| annas-archive | torrent metadata JSON feed supplied with `--url` | streamed JSON array | canonical BTIH (fallback: AAID / URL / content hash) | release name, BTIH, magnet link, metadata URL, groups, sizes and flags | dedicated `torrent_releases` table; compressed original retained. No local feed copy or torrent payload downloads. |

Required configuration: none. `fetch.contact` is optional.

Open Library records are works, not editions: the year is the first publication,
and language and publisher are kept only when there is just one. Its dump files
are not read.

## Where to find a work

Search results and documents carry `links`, marked `free`, `borrow` or `info`.
They are built only from public identifiers (arXiv, IACR, Gutenberg, DOI, ISBN)
and from OpenAlex open-access and Open Library records. Addresses inside
operator-supplied exports are never turned into links: an OpenAlex link is shown
only when OpenShelf fetched that dataset itself.

## Writing an adapter

Add a module in `openshelf/adapters/` with a class decorated `@register` that
subclasses `Adapter`, sets `source_id`, `display_name`, `formats` and implements
`normalize(raw)` using `self.build(...)`. It is discovered automatically; no
database or search change is needed. Run `openshelf init` to add it to the
registry.



Import a locally obtained `.torrent` manifest (metadata only; this does not download the files it describes):

```bash
python3 -m openshelf catalog torrent-manifest import ./release.torrent
python3 -m openshelf catalog torrent search --btih <40-character-hex-BTIH>
python3 -m openshelf catalog torrent search --md5 <32-character-md5>
python3 -m openshelf catalog torrent search --document-id <document-id>
```

The importer parses bencode with size/depth limits, calculates the v1 infohash from the exact raw `info` dictionary, and accepts only a manifest whose BTIH already exists in `torrent_releases`. The compressed manifest is cached in `torrent_manifests`; its file listing is indexed in `torrent_files`. MD5 strings found in filenames are only candidates. Exact matches against MD5 values in bibliographic `files` create `document_torrent_links` with method `md5_filename_candidate` and verification `unverified`; OpenShelf does not claim that the actual payload has been hash-verified. If a LibGen, Z-Library or custom metadata export is imported after the manifest, OpenShelf refreshes candidate links automatically. Stale unverified candidates are reconciled; verified links are retained. No payload is downloaded or extracted.

## Torrent metadata and cross-source matching

Anna's Archive torrent entries are stored in `torrent_releases`, keyed by source identity and indexed by canonical BTIH. The magnet URI is a first-class `magnet_link` column as well as part of the normalized/original payload. Manifest-derived file entries belong in `torrent_files`; candidate document matches belong in `document_torrent_links` and must record the matching method and verification state. An MD5 extracted from a manifest filename is only a candidate until the file content is verified; the manifest importer records such links as unverified.

Z-Library and LibGen remain separate bibliographic metadata sources. Their authorized exports can enrich the same document through normal identifier-based deduplication; a Z-Library source ID is retained as a `zlibrary` identifier, while LibGen MD5 values are stored as file hashes. The Anna's Archive torrent feed is not itself a bibliographic source and does not create placeholder documents.
