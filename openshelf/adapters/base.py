import hashlib
import json

from ..metadata import identifiers, normalize
from ..models import Record

REGISTRY = {}


def register(cls):
    REGISTRY[cls.source_id] = cls
    return cls


def as_list(value):
    if value in (None, ""):
        return []
    return value if isinstance(value, list) else [value]


def first(value):
    values = as_list(value)
    return values[0] if values else None


def text_of(value):
    """Text of a value that may be an XML element with attributes."""
    if isinstance(value, dict):
        value = value.get("#text")
    return normalize.clean(value)


class Adapter:
    source_id = ""
    display_name = ""
    description = ""
    url = ""
    formats = ()
    update_frequency = "manual"
    usage_notes = ""
    record_tags = ()  # XML element names that hold one record
    fetch_kind = None  # "file", "openalex", "oai" or "crossref"
    fetch_url = None
    fetch_hosts = ()

    def normalize(self, raw):
        """Return a Record, or None to skip (for example a deleted record).

        Raise ValueError for a record that cannot be used.
        """
        raise NotImplementedError

    def build(self, raw, external_id=None, title=None, authors=(), ids=(), **fields):
        """Apply the common normalization rules and construct a Record."""
        title = normalize.strip_markup(title)
        if not title:
            raise ValueError("record has no title")
        people = []
        for author in authors:
            name, orcid = (author if isinstance(author, tuple) else (author, ""))
            name = normalize.display_name(name)
            if name and normalize.key(name):
                people.append({"name": name, "orcid": identifiers.orcid(orcid)})
        checkers = {
            "doi": identifiers.doi, "isbn13": identifiers.isbn13, "arxiv": identifiers.arxiv,
            "md5": lambda v: identifiers.hexhash(v, 32), "sha256": lambda v: identifiers.hexhash(v, 64),
        }
        cleaned = []
        for scheme, value in ids:
            value = checkers.get(scheme, normalize.clean)(value)
            if value and (scheme, value) not in cleaned:
                cleaned.append((scheme, value))
        files = [f for f in fields.pop("files", ()) if any(f.values())]
        for entry in files:
            cleaned += [(s, entry[s]) for s in ("md5", "sha256") if entry.get(s) and (s, entry[s]) not in cleaned]
        external_id = normalize.clean(external_id)
        if not external_id:
            body = json.dumps(raw, sort_keys=True, default=str)
            external_id = "hash:" + hashlib.sha256(body.encode()).hexdigest()[:32]
        for name in ("publisher", "journal", "edition", "doc_type"):
            fields[name] = normalize.clean(fields.get(name))
        fields["abstract"] = normalize.strip_markup(fields.get("abstract"))
        fields["magnet_link"] = normalize.clean(fields.get("magnet_link"))
        fields["language"] = normalize.language(fields.get("language"))
        fields["year"] = normalize.year(fields.get("year"))
        fields["alt_titles"] = [t for t in map(normalize.strip_markup, fields.get("alt_titles", ())) if t]
        return Record(external_id=external_id, title=title, authors=people,
                      identifiers=cleaned, files=files, **fields)


class OAIMixin:
    """Unwraps OAI-PMH records as returned by ListRecords."""

    def unwrap(self, raw):
        """Return (identifier, metadata); metadata is None for a deleted record."""
        header = raw.get("header") or {}
        if header.get("@status") == "deleted":
            return text_of(header.get("identifier")), None
        metadata = raw.get("metadata") or {}
        body = next((v for k, v in metadata.items() if isinstance(v, dict) and not k.startswith("@")), None)
        if body is None:
            raise ValueError("OAI record has no metadata")
        return text_of(header.get("identifier")), body
