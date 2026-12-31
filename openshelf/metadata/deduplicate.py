"""Duplicate detection.

Exact identifiers attach a record to an existing document. Anything weaker is
only recorded as a candidate for a person to accept or reject.
"""

import json

from ..database import now, transaction
from ..errors import OpenShelfError
from . import normalize

# Identifier schemes that name one publication wherever they appear.
STRONG_SCHEMES = ("arxiv", "openalex", "pmid", "gutenberg", "iacr", "openlibrary", "sha256", "md5")


def _documents_with(conn, scheme, value):
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT document_id FROM identifiers WHERE scheme = ? AND value = ? "
        "ORDER BY document_id LIMIT 5", (scheme, value))]


def _values(conn, document_id, scheme):
    return {r[0] for r in conn.execute(
        "SELECT value FROM identifiers WHERE document_id = ? AND scheme = ?", (document_id, scheme))}


def _isbn_conflict(conn, record, document_id):
    """Why an ISBN match must not be merged automatically, or None.

    Chapters carry their book's ISBN and catalogs reuse ISBNs across editions,
    so an ISBN alone is not proof of identity.
    """
    doc = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
    ours, theirs = normalize.key(record.title), doc["norm_title"]
    if not (ours == theirs or ours.startswith(theirs + " ") or theirs.startswith(ours + " ")):
        return "different title"
    for name in ("language", "edition", "doc_type"):
        a, b = getattr(record, name), doc[name]
        if a and b and normalize.key(a) != normalize.key(b):
            return f"different {name.replace('doc_', '')}"
    dois = {v for s, v in record.identifiers if s == "doi"}
    if dois and doc["doi"] and doc["doi"] not in dois:
        return "different DOI"
    return None


def find_match(conn, record):
    """Return (document_id or None, [(other_document_id, reason)])."""
    match, candidates = None, []

    def consider(document_id, reason):
        nonlocal match
        if match is None:
            match = document_id
        elif document_id != match:
            candidates.append((document_id, reason))

    for scheme, value in record.identifiers:
        if scheme == "doi":
            for document_id in _documents_with(conn, scheme, value):
                consider(document_id, "same DOI")
    dois = {v for s, v in record.identifiers if s == "doi"}
    for scheme, value in record.identifiers:
        if scheme == "isbn13":
            for document_id in _documents_with(conn, scheme, value):
                conflict = _isbn_conflict(conn, record, document_id)
                if conflict:
                    candidates.append((document_id, f"same ISBN, {conflict}"))
                else:
                    consider(document_id, "same ISBN")
    for scheme, value in record.identifiers:
        if scheme in STRONG_SCHEMES:
            for document_id in _documents_with(conn, scheme, value):
                known = _values(conn, document_id, "doi")
                if dois and known and not dois & known:
                    candidates.append((document_id, f"same {scheme}, different DOI"))
                else:
                    consider(document_id, f"same {scheme}")

    title = normalize.key(record.title)
    if match is None and title and record.authors and record.year:
        first = normalize.surname(record.authors[0]["name"])
        rows = conn.execute(
            "SELECT id, authors_text FROM documents WHERE md5(norm_title) = md5(?) AND norm_title = ? "
            "AND year = ? LIMIT 5", (title, title, record.year))
        for row in rows.fetchall():
            other = (row["authors_text"] or "").split("; ")[0]
            if normalize.surname(other) == first:
                candidates.append((row["id"], "same title, author and year"))

    seen = {match}
    unique = []
    for document_id, reason in candidates:
        if document_id not in seen:
            seen.add(document_id)
            unique.append((document_id, reason))
    return match, unique


def add_candidates(conn, document_id, candidates):
    for other, reason in candidates:
        a, b = sorted((document_id, other))
        conn.execute(
            "INSERT INTO duplicate_candidates (document_a, document_b, reason, created_at) "
            "VALUES (?,?,?,?) ON CONFLICT DO NOTHING", (a, b, reason, now()))


def pending(conn, limit=50):
    return [dict(r) for r in conn.execute(
        "SELECT c.*, a.title AS title_a, b.title AS title_b FROM duplicate_candidates c "
        "JOIN documents a ON a.id = c.document_a JOIN documents b ON b.id = c.document_b "
        "WHERE c.status = 'pending' ORDER BY c.id LIMIT ?", (limit,))]


def _candidate(conn, candidate_id):
    row = conn.execute(
        "SELECT * FROM duplicate_candidates WHERE id = ? AND status = 'pending'", (candidate_id,)).fetchone()
    if row is None:
        raise OpenShelfError(f"no pending duplicate candidate {candidate_id}")
    return row


def reject(conn, candidate_id):
    with transaction(conn, exclusive=True):
        _candidate(conn, candidate_id)
        conn.execute("UPDATE duplicate_candidates SET status = 'rejected' WHERE id = ?", (candidate_id,))


def merge(conn, candidate_id):
    """Move everything from the newer document onto the older one."""
    from .store import rebuild_document

    with transaction(conn, exclusive=True):
        row = _candidate(conn, candidate_id)
        keep, gone = row["document_a"], row["document_b"]
        snapshot = dict(conn.execute("SELECT * FROM documents WHERE id = ?", (gone,)).fetchone())
        del snapshot["search"]
        snapshot["source_record_ids"] = [r[0] for r in conn.execute(
            "SELECT id FROM source_records WHERE document_id = ?", (gone,))]
        conn.execute(
            "INSERT INTO merge_history (kept_document, merged_document, snapshot, merged_at) VALUES (?,?,?,?)",
            (keep, gone, json.dumps(snapshot), now()))
        # Preserve torrent associations while coalescing duplicate links.
        conn.execute(
            "UPDATE document_torrent_links kept SET "
            "file_aacid = COALESCE(kept.file_aacid, gone.file_aacid), "
            "match_method = CASE WHEN gone.verification = 'verified' "
            "AND kept.verification != 'verified' THEN gone.match_method ELSE kept.match_method END, "
            "confidence = COALESCE(kept.confidence, gone.confidence), "
            "verification = CASE WHEN kept.verification = 'verified' OR gone.verification = 'verified' "
            "THEN 'verified' ELSE kept.verification END, "
            "created_at = LEAST(kept.created_at, gone.created_at) "
            "FROM document_torrent_links gone WHERE kept.document_id = ? AND gone.document_id = ? "
            "AND kept.torrent_file_id = gone.torrent_file_id",
            (keep, gone),
        )
        conn.execute(
            "UPDATE document_torrent_links l SET document_id = ? WHERE l.document_id = ? "
            "AND NOT EXISTS (SELECT 1 FROM document_torrent_links k "
            "WHERE k.document_id = ? AND k.torrent_file_id = l.torrent_file_id)",
            (keep, gone, keep),
        )
        conn.execute("DELETE FROM document_torrent_links WHERE document_id = ?", (gone,))
        # What might duplicate the removed document might duplicate the kept one.
        conn.execute(
            "INSERT INTO duplicate_candidates (document_a, document_b, reason, status, created_at) "
            "SELECT LEAST(other, ?), GREATEST(other, ?), reason, status, created_at FROM ("
            "SELECT CASE WHEN document_a = ? THEN document_b ELSE document_a END AS other, reason, status, "
            "created_at FROM duplicate_candidates WHERE ? IN (document_a, document_b)) c "
            "WHERE other <> ? ON CONFLICT DO NOTHING", (keep, keep, gone, gone, keep))
        for table in ("source_records", "identifiers", "files"):
            conn.execute(f"UPDATE {table} SET document_id = ? WHERE document_id = ?", (keep, gone))
        conn.execute("DELETE FROM documents WHERE id = ?", (gone,))  # cascades candidates
        rebuild_document(conn, keep)
    return keep, gone
