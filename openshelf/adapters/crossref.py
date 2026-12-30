from .base import Adapter, as_list, first, register

TYPES = {"journal-article": "article", "book-chapter": "chapter", "proceedings-article": "article",
         "posted-content": "preprint", "monograph": "book", "edited-book": "book"}


@register
class CrossrefAdapter(Adapter):
    source_id = "crossref"
    display_name = "Crossref"
    description = "DOI registration records"
    url = "https://www.crossref.org"
    formats = ("jsonl", "json")
    fetch_kind = "crossref"
    fetch_url = "https://api.crossref.org/works"
    fetch_hosts = ("api.crossref.org",)
    update_frequency = "yearly public data file; API for changes"
    usage_notes = "Bibliographic metadata is free to reuse; abstracts may be copyrighted."

    def normalize(self, raw):
        doi = raw.get("DOI")
        if not doi:
            raise ValueError("record has no DOI")
        authors = [(" ".join(filter(None, (a.get("given"), a.get("family")))) or a.get("name"),
                    a.get("ORCID", "")) for a in as_list(raw.get("author"))]
        date = (raw.get("issued") or raw.get("published") or {}).get("date-parts") or [[None]]
        kind = raw.get("type")
        return self.build(
            raw, external_id=str(doi).lower(), title=first(raw.get("title")), authors=authors,
            ids=[("doi", doi), *[("isbn13", i) for i in as_list(raw.get("ISBN"))],
                 *[("issn", i) for i in as_list(raw.get("ISSN"))]],
            alt_titles=as_list(raw.get("subtitle")), year=date[0][0] if date[0] else None,
            language=raw.get("language"), abstract=raw.get("abstract"),
            publisher=raw.get("publisher"), journal=first(raw.get("container-title")),
            edition=raw.get("edition-number"), doc_type=TYPES.get(kind, kind),
            location=raw.get("URL"))
