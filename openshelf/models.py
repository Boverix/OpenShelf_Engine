"""The normalized record every adapter produces."""

from dataclasses import asdict, dataclass, field


@dataclass
class Deleted:
    """A source says it has withdrawn this record."""

    external_id: str


@dataclass
class Record:
    external_id: str
    title: str
    authors: list = field(default_factory=list)  # [{"name": str, "orcid": str}]
    alt_titles: list = field(default_factory=list)
    year: int | None = None
    language: str | None = None
    abstract: str | None = None
    publisher: str | None = None
    journal: str | None = None
    edition: str | None = None
    doc_type: str | None = None
    identifiers: list = field(default_factory=list)  # [(scheme, value)]
    files: list = field(default_factory=list)  # [{"format", "size_bytes", "md5", ...}]
    location: str | None = None
    links: list = field(default_factory=list)  # [{"url": str, "access": "free"|"borrow"|"info"}]
    magnet_link: str | None = None

    def as_dict(self):
        data = asdict(self)
        if not data["links"]:  # keeps stored hashes of records without links unchanged
            del data["links"]
        if not data["magnet_link"]:  # keeps hashes unchanged for sources without magnet links
            del data["magnet_link"]
        return data
