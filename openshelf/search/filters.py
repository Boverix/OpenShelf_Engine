"""Turns a search request into SQL. User text never becomes FTS or SQL syntax."""

from dataclasses import dataclass

from ..errors import OpenShelfError
from ..metadata import identifiers, normalize


@dataclass
class Query:
    text: str | None = None
    title: str | None = None
    author: str | None = None
    publisher: str | None = None
    doi: str | None = None
    isbn: str | None = None
    arxiv: str | None = None
    year_from: int | None = None
    year_to: int | None = None
    language: str | None = None
    doc_type: str | None = None
    source: str | None = None


def _words(text):
    # normalize.key leaves only letters and digits; anything else never reaches to_tsquery.
    words = ["".join(c for c in w if c.isalnum()) for w in normalize.key(text).split()]
    words = [w for w in words if w]
    if not words:
        raise OpenShelfError(f"nothing searchable in {text!r}")
    return words


@dataclass
class Ranking:
    """What orders the matches. All are to_tsquery strings except whole."""
    prefix: str              # every word, matching the start of words too (also the filter)
    exact: str               # every word, whole words only
    title: str | None        # every free-text or title word in the title
    phrase: str | None       # those words next to each other, in that order
    whole: str | None        # the normalized title the query would be in full


def compile_query(query):
    """Return (where_clauses, parameters, Ranking or None)."""
    prefix, exact, titles = [], [], []
    # Weights set by store.rebuild_document: A titles, B authors, C publisher.
    for weight, value in (("", query.text), ("A", query.title), ("B", query.author),
                          ("C", query.publisher)):
        if value:
            words = _words(value)
            prefix += [f"{w}:*{weight}" for w in words]
            exact += [f"{w}:{weight}" if weight else w for w in words]
            if weight in ("", "A"):
                titles += words
    where, parameters, ranking = [], [], None
    if prefix:
        ranking = Ranking(
            " & ".join(prefix), " & ".join(exact),
            " & ".join(f"{w}:*A" for w in titles) if titles else None,
            " <-> ".join(f"{w}:*A" for w in titles) if len(titles) > 1 else None,
            " ".join(titles) if titles else None)
        where.append("d.search @@ to_tsquery('simple', ?)")
        parameters.append(ranking.prefix)
    for scheme, value, check in (("doi", query.doi, identifiers.doi), ("isbn13", query.isbn, identifiers.isbn13),
                                 ("arxiv", query.arxiv, identifiers.arxiv)):
        if value:
            normalized = check(value)
            if not normalized:
                raise OpenShelfError(f"not a valid {scheme.replace('13', '').upper()}: {value}")
            where.append("d.id IN (SELECT document_id FROM identifiers WHERE scheme = ? AND value = ?)")
            parameters += [scheme, normalized]
    for clause, value in (("d.year >= ?", query.year_from), ("d.year <= ?", query.year_to),
                          ("d.language = ?", normalize.language(query.language)),
                          ("d.doc_type = ?", query.doc_type)):
        if value is not None:
            where.append(clause)
            parameters.append(value)
    if query.source:
        where.append("EXISTS (SELECT 1 FROM source_records r WHERE r.document_id = d.id AND r.source_id = ?)")
        parameters.append(query.source)
    if not where:
        raise OpenShelfError("give a search term or at least one filter")
    return where, parameters, ranking
