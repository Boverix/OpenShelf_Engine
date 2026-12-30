"""Treats everything a friend sends as untrusted input."""

import json
import re
from datetime import date

from ..metadata import identifiers, normalize
from ..models import Record
from . import SHARE_ABSTRACTS, SHAREABLE

SCHEMES = ("doi", "isbn13", "isbn", "arxiv", "iacr", "openalex", "pmid", "gutenberg", "openlibrary", "issn")
CHECKED = {"doi": identifiers.doi, "isbn13": identifiers.isbn13, "arxiv": identifiers.arxiv}
LIMITS = {"language": 40, "publisher": 500, "journal": 1000, "edition": 200, "doc_type": 80, "abstract": 20000}
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")
# Advertising in a name. Titles may quote addresses legitimately only rarely.
PROMOTION = re.compile(r"https?://|www\.[a-z0-9-]+\.[a-z]{2,}|\bt\.me/", re.IGNORECASE)
OPENLIBRARY_LINK = re.compile(r"https://openlibrary\.org/[A-Za-z0-9_./-]+")


class Rejected(Exception):
    pass


def _text(value, limit, name):
    if not isinstance(value, str) or len(value) > limit or CONTROL.search(value):
        raise Rejected(f"bad {name}")
    return value


def key(operation):
    """(source, external id) of an operation, or Rejected."""
    if not isinstance(operation, dict) or operation.get("source") not in SHAREABLE:
        raise Rejected("source cannot be shared")
    external = _text(operation.get("id"), 300, "record id")
    if not external or external != external.strip():
        raise Rejected("bad record id")
    return operation["source"], external


def record(source_id, external_id, data, blocked_words=""):
    """Return a clean Record built from a friend's fields, or raise Rejected."""
    if not isinstance(data, dict):
        raise Rejected("not a record")
    title = _text(data.get("title"), 2000, "title").strip()
    if not normalize.key(title):
        raise Rejected("empty title")
    clean = Record(external_id=external_id, title=title)

    authors = data.get("authors", [])
    if not isinstance(authors, list) or len(authors) > 6000:
        raise Rejected("bad authors")
    for author in authors:
        if not isinstance(author, dict):
            raise Rejected("bad authors")
        name = _text(author.get("name"), 400, "author")
        clean.authors.append({"name": name, "orcid": _text(author.get("orcid") or "", 40, "orcid")})

    alternatives = data.get("alt_titles", [])
    if not isinstance(alternatives, list) or len(alternatives) > 20:
        raise Rejected("bad alternative titles")
    clean.alt_titles = [_text(t, 2000, "alternative title") for t in alternatives]

    for name, limit in LIMITS.items():
        if data.get(name) is not None:
            setattr(clean, name, _text(data[name], limit, name))
    if source_id not in SHARE_ABSTRACTS:
        clean.abstract = None

    year = data.get("year")
    if year is not None:
        if type(year) is not int or not 0 < year <= date.today().year + 2:
            raise Rejected("impossible year")
        clean.year = year

    pairs = data.get("identifiers", [])
    if not isinstance(pairs, list) or len(pairs) > 200:
        raise Rejected("bad identifiers")
    for pair in pairs:
        if not isinstance(pair, list) or len(pair) != 2 or pair[0] not in SCHEMES:
            raise Rejected("bad identifiers")
        scheme, value = pair[0], _text(pair[1], 500, "identifier")
        if scheme in CHECKED and CHECKED[scheme](value) != value:
            raise Rejected(f"invalid {scheme}")
        clean.identifiers.append((scheme, value))

    names = [title, *clean.alt_titles, clean.publisher or "", *(a["name"] for a in clean.authors)]
    if any(PROMOTION.search(n) for n in names):
        raise Rejected("advertising")
    words = [normalize.key(w) for w in blocked_words.split(",") if normalize.key(w)]
    padded = f" {normalize.key(' '.join(names))} "
    if any(f" {w} " in padded for w in words):
        raise Rejected("blocked word")

    # Only known hosts may become links; everything else comes from identifiers.
    links = data.get("links", [])
    if source_id == "openlibrary" and isinstance(links, list):
        clean.links = [{"url": l["url"], "access": l["access"]} for l in links[:6]
                       if isinstance(l, dict) and isinstance(l.get("url"), str)
                       and OPENLIBRARY_LINK.fullmatch(l["url"]) and l.get("access") in ("free", "borrow", "info")]
    return clean


def flood_keys(records, limit=20):
    """Keys of records that repeat the same title, authors and year too often."""
    seen = {}
    for name, item in records:
        signature = json.dumps([normalize.key(item.title), [a["name"] for a in item.authors], item.year])
        seen.setdefault(signature, []).append(name)
    return {name for names in seen.values() if len(names) > limit for name in names}
