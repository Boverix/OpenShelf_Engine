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


def _terms(text, weight=""):
    """Prefix terms for to_tsquery, so partial words match."""
    words = normalize.key(text).split()
    if not words:
        raise OpenShelfError(f"nothing searchable in {text!r}")
    # normalize.key leaves only letters and digits; anything else never reaches to_tsquery.
    words = ["".join(c for c in w if c.isalnum()) for w in words]
    return " & ".join(f"{w}:*{weight}" for w in words if w)


def compile_query(query):
    """Return (where_clauses, parameters, tsquery or None)."""
    match = []
    if query.text:
        match.append(_terms(query.text))
    # Weights set by store.rebuild_document: A titles, B authors, C publisher.
    for weight, value in (("A", query.title), ("B", query.author), ("C", query.publisher)):
        if value:
            match.append(_terms(value, weight))
    where, parameters = [], []
    tsquery = " & ".join(match) or None
    if tsquery:
        where.append("d.search @@ to_tsquery('simple', ?)")
        parameters.append(tsquery)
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
    return where, parameters, tsquery
