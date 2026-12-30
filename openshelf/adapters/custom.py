"""Generic field mapping for metadata exports the operator supplies.

These adapters only read local files. They do not fetch, scrape or download
anything from the named services.
"""

import re

from .base import Adapter, as_list, register

ALIASES = {
    "external_id": ("id", "record_id", "zlibrary_id", "zlibraryid", "aacid", "md5", "doi"),
    "title": ("title",),
    "authors": ("authors", "author", "creator"),
    "year": ("year", "publication_year", "date", "published"),
    "language": ("language", "lang"),
    "publisher": ("publisher",),
    "journal": ("journal", "series_title", "container_title"),
    "edition": ("edition",),
    "abstract": ("abstract", "description"),
    "doc_type": ("document_type", "doc_type"),
    "isbn": ("isbn", "isbn13", "isbn10", "identifier", "isbns"),
    "doi": ("doi",),
    "md5": ("md5", "md5_reported"),
    "sha256": ("sha256",),
    "format": ("extension", "format", "filetype"),
    "size": ("filesize", "filesize_reported", "size_bytes", "size"),
    "filename": ("filename", "original_filename"),
}


@register
class CustomAdapter(Adapter):
    source_id = "custom"
    display_name = "Custom export"
    description = "Any JSON, CSV, TSV or XML export with common field names"
    formats = ("jsonl", "json", "csv", "tsv", "xml")
    usage_notes = "The operator is responsible for the right to use the export."
    default_type = None
    fetch_kind = "file"  # only from a URL the operator gives

    def normalize(self, raw):
        data = dict(raw)
        if isinstance(raw.get("metadata"), dict):  # container formats nest the fields
            data.update(raw["metadata"])
        data = {str(k).strip().lower().replace("-", "_").replace(" ", "_"): v for k, v in data.items()}

        def get(name):
            for alias in ALIASES[name]:
                value = data.get(alias)
                if value not in (None, "", [], "0"):
                    return value
            return None

        def scalar(name):
            value = get(name)
            return value[0] if isinstance(value, list) else value

        authors = get("authors")
        if isinstance(authors, str):
            authors = re.split(r"\s*;\s*|\s+and\s+|\s*&\s*", authors)
        authors = [a.get("name") if isinstance(a, dict) else a for a in as_list(authors)]
        isbns = []
        for value in as_list(get("isbn")):
            isbns += re.split(r"[,;|]\s*", str(value))
        size = str(scalar("size") or "")
        entry = {
            "format": str(scalar("format") or "").lower().lstrip(".") or None,
            "size_bytes": int(size) if size.isdigit() and len(size) < 15 else None,
            "md5": str(scalar("md5") or "").lower() or None,
            "sha256": str(scalar("sha256") or "").lower() or None,
            "filename": scalar("filename"),
        }
        for name, length in (("md5", 32), ("sha256", 64)):
            if entry[name] and not re.fullmatch(rf"[0-9a-f]{{{length}}}", entry[name]):
                entry[name] = None
        external_id = scalar("external_id")
        source_ids = []
        if self.source_id == "zlibrary" and external_id:
            source_ids.append(("zlibrary", external_id))
        return self.build(
            raw, external_id=external_id, title=scalar("title"), authors=authors,
            ids=[("doi", scalar("doi")), *[("isbn13", i) for i in isbns], *source_ids],
            files=[entry], year=scalar("year"), language=scalar("language"),
            publisher=scalar("publisher"), journal=scalar("journal"), edition=scalar("edition"),
            abstract=scalar("abstract"), doc_type=scalar("doc_type") or self.default_type)


def _mapped(source_id, display_name, description, doc_type, notes):
    register(type(f"{source_id.title()}Adapter", (CustomAdapter,), {
        "source_id": source_id, "display_name": display_name, "description": description,
        "default_type": doc_type, "usage_notes": notes, "fetch_kind": None}))


_NOTE = "Metadata only, from exports you are authorized to use."
_mapped("zlibrary", "Z-Library", "Book metadata export", "book", _NOTE)
_mapped("libgen", "LibGen", "Book and paper metadata export", None, _NOTE)
_mapped("scimag", "SciMag", "Scientific article metadata", "article", _NOTE)
_mapped("scihub-refs", "Sci-Hub references", "DOI references, discovery only", "article", _NOTE)
