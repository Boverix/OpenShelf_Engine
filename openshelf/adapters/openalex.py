from .base import Adapter, register


def _abstract(index):
    if not isinstance(index, dict):
        return None
    words = sorted((p, w) for w, positions in index.items() for p in positions)
    return " ".join(w for _, w in words[:5000])


@register
class OpenAlexAdapter(Adapter):
    source_id = "openalex"
    display_name = "OpenAlex"
    description = "Scholarly works (snapshot JSON Lines)"
    url = "https://openalex.org"
    formats = ("jsonl",)
    update_frequency = "monthly snapshot"
    fetch_kind = "openalex"
    fetch_url = "https://openalex.s3.amazonaws.com/data/jsonl/works/"
    fetch_hosts = ("openalex.s3.amazonaws.com",)
    usage_notes = "CC0."

    def normalize(self, raw):
        work = str(raw.get("id") or "").rsplit("/", 1)[-1]
        if not work:
            raise ValueError("record has no OpenAlex id")
        authors = []
        for entry in raw.get("authorships") or []:
            person = entry.get("author") or {}
            authors.append((person.get("display_name"), person.get("orcid") or ""))
        location = raw.get("primary_location") or {}
        pmid = str((raw.get("ids") or {}).get("pmid") or "").rstrip("/").rsplit("/", 1)[-1]
        oa = raw.get("open_access") or {}
        free = oa.get("is_oa") and oa.get("oa_url")
        return self.build(
            raw, external_id=work, title=raw.get("title") or raw.get("display_name"), authors=authors,
            ids=[("openalex", work), ("doi", raw.get("doi")), ("pmid", pmid)],
            year=raw.get("publication_year"), language=raw.get("language"),
            abstract=_abstract(raw.get("abstract_inverted_index")),
            journal=(location.get("source") or {}).get("display_name"), doc_type=raw.get("type"),
            location=location.get("landing_page_url"),
            links=[{"url": str(free), "access": "free"}] if free else [])
