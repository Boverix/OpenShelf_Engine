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
    """Return {'total', 'results'}. on_tick is called while SQLite is working."""
    source, where, parameters, ranked = compile_query(query)
    condition = " AND ".join(where)
    order = "bm25(documents_fts, 10.0, 5.0, 5.0, 1.0, 1.0, 1.0), d.id" if ranked else "d.year DESC, d.id"
    if on_tick:
        conn.set_progress_handler(lambda: on_tick() and 0, 100000)
    try:
        total = conn.execute(f"SELECT COUNT(*) FROM {source} WHERE {condition}", parameters).fetchone()[0]
        rows = conn.execute(
            f"SELECT d.id, d.title, d.authors_text, d.year, d.language, d.doc_type, d.doi, d.isbn "
            f"FROM {source} WHERE {condition} ORDER BY {order} LIMIT ? OFFSET ?",
            (*parameters, limit, offset)).fetchall()
    finally:
        conn.set_progress_handler(None, 0)
    return {"total": total, "results": [
        {**dict(r), "sources": _sources(conn, r["id"]), "links": where_to_find(conn, r["id"])} for r in rows]}


def document(conn, document_id):
    """Full details: unified fields, identifiers, source records, files, related editions."""
    row = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"no such document: {document_id}")
    result = dict(row)
    result["identifiers"] = [f"{r[0]}:{r[1]}" for r in conn.execute(
        "SELECT DISTINCT scheme, value FROM identifiers WHERE document_id = ? ORDER BY 1, 2", (document_id,))]
    result["links"] = where_to_find(conn, document_id)
    result["files"] = [dict(r) for r in conn.execute(
        "SELECT source_id, format, size_bytes, md5, sha256, verification FROM files WHERE document_id = ?",
        (document_id,))]
    result["records"] = [
        {"source": r["source_id"], "external_id": r["external_id"], "location": r["location"],
         "imported_at": r["imported_at"], "original": json.loads(zlib.decompress(r["original"]))}
        for r in conn.execute("SELECT * FROM source_records WHERE document_id = ? ORDER BY id", (document_id,))]
    result["related_editions"] = [dict(r) for r in conn.execute(
        "SELECT id, title, year, language, edition FROM documents WHERE work_key = ? AND id != ? LIMIT 20",
        (result["work_key"], document_id))]
    return result
