import re

from .base import Adapter, register


@register
class GutenbergAdapter(Adapter):
    source_id = "gutenberg"
    display_name = "Project Gutenberg"
    description = "Public-domain books (official CSV catalog)"
    url = "https://www.gutenberg.org"
    formats = ("csv",)
    update_frequency = "weekly"
    fetch_kind = "file"
    fetch_url = "https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv.gz"
    fetch_hosts = ("www.gutenberg.org", "gutenberg.org")
    usage_notes = "Public domain in the USA; status elsewhere varies."

    def normalize(self, raw):
        number = (raw.get("Text#") or "").strip()
        if not number.isdigit():
            raise ValueError("row has no Text# number")
        authors = []
        for part in (raw.get("Authors") or "").split(";"):
            part = re.sub(r"\[[^\]]*\]", "", part)  # roles such as [Translator]
            # Life dates: "1797-1851", "384 BCE-322 BCE", "active 1566", "jin shi 1592".
            part = re.sub(r"(,\s*(?:[^,]*\d[^,]*|active [^,]*))+$", "", part.strip())
            if part:
                authors.append(part)
        kind = (raw.get("Type") or "").strip().lower()
        # "Issued" is the Gutenberg release date, not the publication year.
        return self.build(
            raw, external_id=number, title=raw.get("Title"), authors=authors,
            ids=[("gutenberg", number)], language=raw.get("Language"),
            publisher="Project Gutenberg", doc_type="book" if kind == "text" else kind,
            location=f"https://www.gutenberg.org/ebooks/{number}")
