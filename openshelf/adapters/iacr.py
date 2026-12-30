import re

from ..models import Deleted
from .base import Adapter, OAIMixin, as_list, first, register, text_of


@register
class IacrAdapter(OAIMixin, Adapter):
    source_id = "iacr"
    display_name = "IACR ePrint"
    description = "Cryptology research preprints"
    url = "https://eprint.iacr.org"
    formats = ("xml", "jsonl")
    update_frequency = "daily"
    usage_notes = "Metadata harvested over OAI-PMH (Dublin Core)."
    record_tags = ("record",)
    fetch_kind = "oai"
    fetch_url = "https://eprint.iacr.org/oai"
    fetch_hosts = ("eprint.iacr.org",)
    oai_prefix = "oai_dc"

    def normalize(self, raw):
        external, body = None, raw
        if "header" in raw:
            external, body = self.unwrap(raw)
            if body is None:
                withdrawn = re.search(r"(?:^|[:/])((?:19|20)\d\d/\d+)$", external or "")
                return Deleted(withdrawn.group(1)) if withdrawn else None
        links = [text_of(v) or "" for v in as_list(body.get("identifier"))]
        match = None
        for candidate in [external, text_of(body.get("id")), *links]:
            match = re.search(r"(?:^|[:/])((?:19|20)\d\d/\d+)$", candidate or "")
            if match:
                break
        if not match:
            raise ValueError("record has no ePrint number")
        number = match.group(1)
        authors = [text_of(a) for a in as_list(body.get("creator") or body.get("authors"))]
        return self.build(
            raw, external_id=number, title=text_of(first(body.get("title"))), authors=authors,
            ids=[("iacr", number)],
            year=number[:4], abstract=text_of(first(body.get("description") or body.get("abstract"))),
            language=text_of(first(body.get("language"))), doc_type="preprint",
            location=f"https://eprint.iacr.org/{number}")
