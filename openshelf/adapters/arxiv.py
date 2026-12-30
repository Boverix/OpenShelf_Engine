from ..metadata import identifiers
from ..models import Deleted
from .base import Adapter, OAIMixin, as_list, register, text_of


def _submission_year(arxiv_id):
    """arXiv ids start with YYMM (after the archive name in pre-2007 ids)."""
    short = int(arxiv_id.rsplit("/", 1)[-1][:2])
    return (1900 if short >= 91 else 2000) + short


@register
class ArxivAdapter(OAIMixin, Adapter):
    source_id = "arxiv"
    display_name = "arXiv"
    description = "Scientific preprints"
    url = "https://arxiv.org"
    formats = ("jsonl", "xml")
    update_frequency = "daily"
    usage_notes = "Metadata is CC0; each paper carries its own licence."
    record_tags = ("record",)
    fetch_kind = "oai"
    fetch_url = "https://oaipmh.arxiv.org/oai"
    fetch_hosts = ("oaipmh.arxiv.org",)
    oai_prefix = "arXiv"

    def normalize(self, raw):
        if "header" in raw:
            external, body = self.unwrap(raw)
            if body is None:  # oai:arXiv.org:<id>
                withdrawn = identifiers.arxiv((external or "").split(":", 2)[-1])
                return Deleted(withdrawn) if withdrawn else None
        else:
            body = raw
        arxiv_id = identifiers.arxiv(text_of(body.get("id")))
        if not arxiv_id:
            raise ValueError("record has no arXiv identifier")
        authors = body.get("authors")
        if body.get("authors_parsed"):  # JSON snapshot: [family, given, suffix]
            names = [" ".join(p for p in (a[1], a[0], a[2] if len(a) > 2 else "") if p)
                     for a in body["authors_parsed"]]
        elif isinstance(authors, dict):  # OAI arXiv format
            names = [" ".join(filter(None, (text_of(a.get("forenames")), text_of(a.get("keyname")))))
                     for a in as_list(authors.get("author"))]
        else:
            names = str(authors or "").replace(" and ", ", ").split(", ")
        journal = text_of(body.get("journal-ref"))
        return self.build(
            raw, external_id=arxiv_id, title=text_of(body.get("title")), authors=names,
            ids=[("arxiv", arxiv_id), ("doi", (text_of(body.get("doi")) or "").split(" ")[0])],
            year=_submission_year(arxiv_id),
            abstract=text_of(body.get("abstract")), journal=journal, doc_type="preprint",
            location=f"https://arxiv.org/abs/{arxiv_id}")
