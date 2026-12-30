"""Offline search over the local database."""

import json
import zlib

from ..errors import NotFoundError
from .filters import compile_query
from .links import where_to_find


def _sources(conn, document_id):
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT source_id FROM source_records WHERE document_id = ? ORDER BY source_id", (document_id,))]


COLUMNS = "d.id, d.title, d.authors_text, d.year, d.language, d.doc_type, d.doi, d.isbn"
# How many of the best matches get the second, more expensive, scoring.
RERANK = 1000


def _ranked(conn, condition, parameters, ranking, limit, offset):
    """Best matches first, in two stages so that broad queries stay affordable.

    Stage one scores every match by word weight relative to document length,
    with an exact title on top. Stage two reorders only the first RERANK of
    them, rewarding whole words, all words in the title, and the phrase. Later
    pages keep the stage-one order, so no result is repeated or skipped.
    """
    first = "ts_rank(d.search, to_tsquery('simple', ?), 1)"
    first_parameters = [ranking.prefix]
    if ranking.whole:
        first += " + (d.norm_title = ?)::int * 4"
        first_parameters.append(ranking.whole)
    matches = f"SELECT {COLUMNS}, d.search, {first} AS score FROM documents d WHERE {condition} " \
              "ORDER BY score DESC, d.id LIMIT ? OFFSET ?"
    rows = []
    if offset < RERANK:
        second, second_parameters = "score + ts_rank(d.search, to_tsquery('simple', ?), 1)", [ranking.exact]
        for tsquery in (ranking.title, ranking.phrase):
            if tsquery:
                second += " + (d.search @@ to_tsquery('simple', ?))::int"
                second_parameters.append(tsquery)
        rows = conn.execute(
            f"SELECT {COLUMNS} FROM ({matches}) d ORDER BY {second} DESC, d.id LIMIT ? OFFSET ?",
            (*first_parameters, *parameters, RERANK, 0, *second_parameters, limit, offset)).fetchall()
    if offset + limit > RERANK:
        start = max(offset, RERANK)
        rows += conn.execute(
            f"SELECT {COLUMNS} FROM ({matches}) d ORDER BY score DESC, d.id",
            (*first_parameters, *parameters, offset + limit - start, start)).fetchall()
    return rows


def search(conn, query, limit=20, offset=0, on_tick=None):
    """Return {'total', 'results'}. on_tick is called before the database is queried."""
    where, parameters, ranking = compile_query(query)
    condition = " AND ".join(where)
    if on_tick:
        on_tick()
    total = conn.execute(f"SELECT COUNT(*) FROM documents d WHERE {condition}", parameters).fetchone()[0]
    if ranking:
        rows = _ranked(conn, condition, parameters, ranking, limit, offset)
    else:
        rows = conn.execute(
            f"SELECT {COLUMNS} FROM documents d WHERE {condition} "
            "ORDER BY d.year DESC NULLS LAST, d.id LIMIT ? OFFSET ?", (*parameters, limit, offset)).fetchall()
    return {"total": total, "results": [
        {**dict(r), "sources": _sources(conn, r["id"]), "links": where_to_find(conn, r["id"])} for r in rows]}


def document(conn, document_id):
    """Full details: unified fields, identifiers, source records, files, related editions."""
    row = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"no such document: {document_id}")
    result = dict(row)
    del result["search"]
    result["identifiers"] = [f"{r[0]}:{r[1]}" for r in conn.execute(
        "SELECT DISTINCT scheme, value FROM identifiers WHERE document_id = ? ORDER BY 1, 2", (document_id,))]
    result["links"] = where_to_find(conn, document_id)
    result["files"] = [dict(r) for r in conn.execute(
        "SELECT source_id, format, size_bytes, md5, sha256, verification FROM files WHERE document_id = ?",
        (document_id,))]
    result["records"] = [
        {"source": r["source_id"], "external_id": r["external_id"], "location": r["location"],
         "imported_at": r["imported_at"], "peer": r["peer"],
         "original": json.loads(zlib.decompress(r["original"]))}
        for r in conn.execute(
            "SELECT s.*, p.name AS peer FROM source_records s LEFT JOIN peers p ON p.id = s.origin "
            "WHERE s.document_id = ? ORDER BY s.id", (document_id,))]
    result["related_editions"] = [dict(r) for r in conn.execute(
        "SELECT id, title, year, language, edition FROM documents "
        "WHERE md5(work_key) = md5(?) AND work_key = ? AND id != ? LIMIT 20",
        (result["work_key"], result["work_key"], document_id))]
    return result
