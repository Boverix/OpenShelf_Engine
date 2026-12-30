"""Offline search over the local database."""

import json
import zlib

from ..errors import NotFoundError
from .filters import compile_query
from .links import where_to_find


def _sources(conn, document_id):
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT source_id FROM source_records WHERE document_id = ? ORDER BY source_id", (document_id,))]


def search(conn, query, limit=20, offset=0, on_tick=None):
    """Return {'total', 'results'}. on_tick is called before the database is queried."""
    where, parameters, tsquery = compile_query(query)
    condition = " AND ".join(where)
    if tsquery:
        order, ordering = "ts_rank(d.search, to_tsquery('simple', ?)) DESC, d.id", [tsquery]
    else:
        order, ordering = "d.year DESC NULLS LAST, d.id", []
    if on_tick:
        on_tick()
    total = conn.execute(f"SELECT COUNT(*) FROM documents d WHERE {condition}", parameters).fetchone()[0]
    rows = conn.execute(
        f"SELECT d.id, d.title, d.authors_text, d.year, d.language, d.doc_type, d.doi, d.isbn "
        f"FROM documents d WHERE {condition} ORDER BY {order} LIMIT ? OFFSET ?",
        (*parameters, *ordering, limit, offset)).fetchall()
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
