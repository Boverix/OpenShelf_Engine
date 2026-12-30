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


def _terms(text):
    """Quoted prefix terms, so partial words match."""
    words = normalize.key(text).split()
    if not words:
        raise OpenShelfError(f"nothing searchable in {text!r}")
    return " AND ".join(f'"{w}"*' for w in words)


def compile_query(query):
    """Return (from_clause, where_clauses, parameters, ranked)."""
    match = []
    if query.text:
        match.append(f"({_terms(query.text)})")
    for column, value in (("title alt_titles", query.title), ("authors_text", query.author),
                          ("publisher", query.publisher)):
        if value:
            match.append(f"{{{column}}} : ({_terms(value)})")
    where, parameters = [], []
    source = "documents d"
    if match:
        source = "documents_fts JOIN documents d ON d.id = documents_fts.rowid"
        where.append("documents_fts MATCH ?")
        parameters.append(" AND ".join(match))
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
    return source, where, parameters, bool(match)
