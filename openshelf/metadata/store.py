"""Writing records into the unified database.

A document is derived from its source records: each field takes the first
non-empty value in import order. Source records keep their original metadata,
so the unified view can always be recomputed.
"""

import hashlib
import json
import zlib

from ..database import now
from . import deduplicate, normalize

FIELDS = ("year", "language", "abstract", "publisher", "journal", "edition", "doc_type")
CANONICAL_ORDER = ("doi", "isbn13", "arxiv", "iacr", "openalex", "pmid", "gutenberg", "openlibrary")


def _author_id(conn, name, orcid):
    normalized = normalize.key(name)
    row = conn.execute(
        "SELECT id, name, alt_names FROM authors WHERE normalized_name = ? AND orcid = ?",
        (normalized, orcid)).fetchone()
    if row is None:
        return conn.execute(
            "INSERT INTO authors (name, normalized_name, orcid) VALUES (?,?,?)",
            (name, normalized, orcid)).lastrowid
    alternatives = json.loads(row["alt_names"] or "[]")
    if name != row["name"] and name not in alternatives and len(alternatives) < 10:
        conn.execute("UPDATE authors SET alt_names = ? WHERE id = ?",
                     (json.dumps(alternatives + [name]), row["id"]))
    return row["id"]


def rebuild_document(conn, document_id):
    records = [json.loads(r[0]) for r in conn.execute(
        "SELECT normalized FROM source_records WHERE document_id = ? ORDER BY id", (document_id,))]
    values = {name: next((r[name] for r in records if r[name]), None) for name in FIELDS}
    title = records[0]["title"]
    alternatives = []
    for record in records:
        for candidate in [record["title"], *record["alt_titles"]]:
            if candidate != title and candidate not in alternatives:
                alternatives.append(candidate)
    authors = next((r["authors"] for r in records if r["authors"]), [])
    identifiers = [tuple(i) for r in records for i in r["identifiers"]]
    first = {}
    for scheme, value in identifiers:
        first.setdefault(scheme, value)
    canonical = next((f"{s}:{first[s]}" for s in CANONICAL_ORDER if s in first), None)
    norm_title = normalize.key(title)
    work_key = f"{norm_title}|{normalize.surname(authors[0]['name'])}" if authors else None
    values.update(
        canonical_id=canonical, doi=first.get("doi"), isbn=first.get("isbn13"), title=title,
        alt_titles="; ".join(alternatives) or None,
        authors_text="; ".join(a["name"] for a in authors) or None,
        norm_title=norm_title, work_key=work_key, updated_at=now())
    columns = ", ".join(f"{name} = ?" for name in values)
    conn.execute(f"UPDATE documents SET {columns} WHERE id = ?", (*values.values(), document_id))
    conn.execute("DELETE FROM document_authors WHERE document_id = ?", (document_id,))
    conn.executemany(
        "INSERT INTO document_authors (document_id, position, author_id) VALUES (?,?,?)",
        [(document_id, position, _author_id(conn, a["name"], a.get("orcid", "")))
         for position, a in enumerate(authors)])


def upsert(conn, source_id, dataset_id, record, original):
    """Store one record inside the caller's transaction.

    Returns 'imported', 'updated' or 'skipped' (identical to what is stored).
    """
    text = json.dumps(original, ensure_ascii=False, sort_keys=True, default=str)
    encoded = text.encode("utf-8", "replace")
    normalized = json.dumps(record.as_dict(), ensure_ascii=False, sort_keys=True)
    normalized = normalized.encode("utf-8", "replace").decode("utf-8")
    # Covers the adapter's output too, so an improved adapter re-applies.
    digest = hashlib.sha256(encoded + normalized.encode()).digest()[:16]
    existing = conn.execute(
        "SELECT id, document_id, record_hash FROM source_records WHERE source_id = ? AND external_id = ?",
        (source_id, record.external_id)).fetchone()
    if existing and existing["record_hash"] == digest:
        return "skipped"

    blob = zlib.compress(encoded, 6)
    stamp = now()
    candidates = []
    if existing:
        outcome, record_id, document_id = "updated", existing["id"], existing["document_id"]
        conn.execute(
            "UPDATE source_records SET dataset_id = ?, record_hash = ?, original = ?, normalized = ?, "
            "location = ?, imported_at = ? WHERE id = ?",
            (dataset_id, digest, blob, normalized, record.location, stamp, record_id))
        conn.execute("DELETE FROM identifiers WHERE source_record_id = ?", (record_id,))
        conn.execute("DELETE FROM files WHERE source_record_id = ?", (record_id,))
    else:
        outcome = "imported"
        document_id, candidates = deduplicate.find_match(conn, record)
        if document_id is None:
            document_id = conn.execute(
                "INSERT INTO documents (title, created_at, updated_at) VALUES (?,?,?)",
                (record.title, stamp, stamp)).lastrowid
        record_id = conn.execute(
            "INSERT INTO source_records (document_id, source_id, dataset_id, external_id, record_hash, "
            "original, normalized, location, imported_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (document_id, source_id, dataset_id, record.external_id, digest, blob, normalized,
             record.location, stamp)).lastrowid
    conn.executemany(
        "INSERT OR IGNORE INTO identifiers (source_record_id, document_id, scheme, value) VALUES (?,?,?,?)",
        [(record_id, document_id, s, v) for s, v in record.identifiers])
    conn.executemany(
        "INSERT INTO files (source_record_id, document_id, source_id, format, size_bytes, sha256, md5, "
        "filename, availability, location) VALUES (?,?,?,?,?,?,?,?,?,?)",
        [(record_id, document_id, source_id, f.get("format"), f.get("size_bytes"), f.get("sha256"),
          f.get("md5"), f.get("filename"), f.get("availability"), f.get("location"))
         for f in record.files])
    rebuild_document(conn, document_id)
    deduplicate.add_candidates(conn, document_id, candidates)
    return outcome
