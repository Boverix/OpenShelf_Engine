from .base import Adapter, as_list, register

ACCESS = {"public": "free", "borrowable": "borrow"}


@register
class OpenLibraryAdapter(Adapter):
    source_id = "openlibrary"
    display_name = "Open Library"
    description = "Library catalog of books (search API, one record per work)"
    url = "https://openlibrary.org"
    formats = ("jsonl", "json")
    update_frequency = "fetch again"
    usage_notes = "For selected queries; bulk users should use Open Library's data dumps."
    fetch_kind = "openlibrary"
    fetch_url = "https://openlibrary.org/search.json"
    fetch_hosts = ("openlibrary.org",)

    def normalize(self, raw):
        key = str(raw.get("key") or "")
        work = key.rsplit("/", 1)[-1]
        if not key.startswith("/works/") or not work.isalnum():
            raise ValueError("record has no work key")
        languages = as_list(raw.get("language"))
        page = f"https://openlibrary.org/works/{work}"
        return self.build(
            raw, external_id=work, title=raw.get("title"), authors=as_list(raw.get("author_name")),
            # A work lists every edition's ISBN; keep a bounded number for lookups.
            ids=[("openlibrary", work), *[("isbn13", i) for i in as_list(raw.get("isbn"))[:60]]],
            alt_titles=as_list(raw.get("subtitle")), year=raw.get("first_publish_year"),
            language=languages[0] if len(languages) == 1 else None,
            publisher=as_list(raw.get("publisher"))[0] if len(as_list(raw.get("publisher"))) == 1 else None,
            doc_type="book", location=page,
            links=[{"url": page, "access": ACCESS.get(raw.get("ebook_access"), "info")}])
