"""Writing records into the unified database.

A document is derived from its source records: each field takes the first
non-empty value in import order. Source records keep their original metadata,
so the unified view can always be recomputed.
"""

import hashlib
import json
import zlib

from .. import database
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
            "INSERT INTO authors (name, normalized_name, orcid) VALUES (?,?,?) RETURNING id",
            (name, normalized, orcid)).fetchone()[0]
    alternatives = json.loads(row["alt_names"] or "[]")
    if name != row["name"] and name not in alternatives and len(alternatives) < 10:
        conn.execute("UPDATE authors SET alt_names = ? WHERE id = ?",
                     (json.dumps(alternatives + [name]), row["id"]))
    return row["id"]


def _document_values(records):
    """(columns, search text by weight, authors) for a document made of these records."""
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
    # Indexed text is normalized exactly like query words; weights A-D also
    # serve as the title, author, publisher and other fields.
    weighted = [normalize.key(f"{title} {values['alt_titles'] or ''}"),
                normalize.key(values["authors_text"] or ""), normalize.key(values["publisher"] or ""),
                normalize.key(f"{(values['abstract'] or '')[:100000]} {values['journal'] or ''}")]
    return values, weighted, authors


def rebuild_document(conn, document_id):
    records = [json.loads(r[0]) for r in conn.execute(
        "SELECT normalized FROM source_records WHERE document_id = ? ORDER BY id", (document_id,))]
    values, weighted, authors = _document_values(records)
    columns = ", ".join(f"{name} = ?" for name in values)
    search = " || ".join(f"setweight(to_tsvector('simple', ?), '{w}')" for w in "ABCD")
    conn.execute(f"UPDATE documents SET {columns}, search = {search} WHERE id = ?",
                 (*values.values(), *weighted, document_id))
    conn.execute("DELETE FROM document_authors WHERE document_id = ?", (document_id,))
    conn.executemany(
        "INSERT INTO document_authors (document_id, position, author_id) VALUES (?,?,?)",
        [(document_id, position, _author_id(conn, a["name"], a.get("orcid", "")))
         for position, a in enumerate(authors)])


def _encode(record, original):
    text = json.dumps(original, ensure_ascii=False, sort_keys=True, default=str)
    encoded = text.encode("utf-8", "replace")
    normalized = json.dumps(record.as_dict(), ensure_ascii=False, sort_keys=True)
    normalized = normalized.encode("utf-8", "replace").decode("utf-8")
    # Covers the adapter's output too, so an improved adapter re-applies.
    digest = hashlib.sha256(encoded + normalized.encode()).digest()[:16]
    return encoded, normalized, digest


def upsert(conn, source_id, dataset_id, record, original, origin=None):
    """Store one record inside the caller's transaction.

    Returns 'imported', 'updated' or 'skipped' (identical to what is stored).
    origin is the id of the peer that supplied the record, None for our own.
    """
    encoded, normalized, digest = _encode(record, original)
    existing = conn.execute(
        "SELECT id, document_id, record_hash, origin FROM source_records WHERE source_id = ? AND external_id = ?",
        (source_id, record.external_id)).fetchone()
    if existing and existing["record_hash"] == digest:
        if existing["origin"] is not None and origin is None:  # we now have it first hand
            conn.execute("UPDATE source_records SET origin = NULL, changed = nextval('record_changes') "
                         "WHERE id = ?", (existing["id"],))
        return "skipped"

    blob = zlib.compress(encoded, 6)
    stamp = now()
    candidates = []
    if existing:
        outcome, record_id, document_id = "updated", existing["id"], existing["document_id"]
        conn.execute(
            "UPDATE source_records SET dataset_id = ?, record_hash = ?, original = ?, normalized = ?, "
            "location = ?, imported_at = ?, origin = ?, changed = nextval('record_changes') WHERE id = ?",
            (dataset_id, digest, blob, normalized, record.location, stamp, origin, record_id))
        conn.execute("DELETE FROM identifiers WHERE source_record_id = ?", (record_id,))
        conn.execute("DELETE FROM files WHERE source_record_id = ?", (record_id,))
    else:
        outcome = "imported"
        document_id, candidates = deduplicate.find_match(conn, record)
        if document_id is None:
            document_id = conn.execute(
                "INSERT INTO documents (title, created_at, updated_at) VALUES (?,?,?) RETURNING id",
                (record.title, stamp, stamp)).fetchone()[0]
        record_id = conn.execute(
            "INSERT INTO source_records (document_id, source_id, dataset_id, external_id, record_hash, "
            "original, normalized, location, imported_at, origin) VALUES (?,?,?,?,?,?,?,?,?,?) RETURNING id",
            (document_id, source_id, dataset_id, record.external_id, digest, blob, normalized,
             record.location, stamp, origin)).fetchone()[0]
    conn.executemany(
        "INSERT INTO identifiers (source_record_id, document_id, scheme, value) VALUES (?,?,?,?) "
        "ON CONFLICT DO NOTHING",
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


def delete_record(conn, record_id):
    """Remove one source record; a document left without records goes too."""
    row = conn.execute("DELETE FROM source_records WHERE id = ? RETURNING document_id", (record_id,)).fetchone()
    if row is None:
        return
    if conn.execute("SELECT 1 FROM source_records WHERE document_id = ? LIMIT 1", (row[0],)).fetchone():
        rebuild_document(conn, row[0])
    else:
        conn.execute("DELETE FROM documents WHERE id = ?", (row[0],))


def withdraw(conn, source_id, external_id):
    """Remove a record its source has deleted, and tell friends if we had published it.

    Returns True if something was removed. The caller holds the exclusive transaction.
    """
    row = conn.execute("SELECT id, origin FROM source_records WHERE source_id = ? AND external_id = ?",
                       (source_id, external_id)).fetchone()
    if row is None:
        return False
    delete_record(conn, row["id"])
    if row["origin"] is None:
        conn.execute("INSERT INTO tombstones (source_id, external_id) VALUES (?,?) "
                     "ON CONFLICT (source_id, external_id) DO UPDATE SET changed = nextval('record_changes')",
                     (source_id, external_id))
    return True


# --- bulk writing ------------------------------------------------------
# One statement per step for a whole batch, for records that cannot match
# anything. Everything else takes the one-record path above.

MATCHING = ("doi", "isbn13", *deduplicate.STRONG_SCHEMES)


def _signatures(record):
    """What deduplicate.find_match could join this record to another by."""
    found = [("id", record.external_id)]
    found += [(s, v) for s, v in record.identifiers if s in MATCHING]
    if record.authors and record.year:
        found.append(("title", normalize.key(record.title), record.year))
    return set(found)


def _fresh(conn, source_id, items):
    """Indexes of the items that match nothing stored and nothing else here."""
    signatures = [_signatures(record) for record, _ in items]
    counts = {}
    for found in signatures:
        for signature in found:
            counts[signature] = counts.get(signature, 0) + 1
    taken = {("id", r[0]) for r in conn.execute(
        "SELECT external_id FROM source_records WHERE source_id = ? AND external_id = ANY(?)",
        (source_id, [record.external_id for record, _ in items]))}
    pairs = sorted({s for s in counts if s[0] in MATCHING})
    if pairs:
        taken |= {(r[0], r[1]) for r in conn.execute(
            "SELECT i.scheme, i.value FROM unnest(?::text[], ?::text[]) AS w(scheme, value) "
            "JOIN identifiers i ON i.scheme = w.scheme AND i.value = w.value",
            ([p[0] for p in pairs], [p[1] for p in pairs]))}
    titles = sorted({s for s in counts if s[0] == "title"})
    if titles:
        taken |= {("title", r[0], r[1]) for r in conn.execute(
            "SELECT d.norm_title, d.year FROM unnest(?::text[], ?::int[]) AS w(title, year) "
            "JOIN documents d ON md5(d.norm_title) = md5(w.title) AND d.year = w.year",
            ([t[1] for t in titles], [t[2] for t in titles]))}
    return [i for i, found in enumerate(signatures)
            if not any(s in taken or counts[s] > 1 for s in found)]


def _reserve(conn, table, count):
    return [r[0] for r in conn.execute(
        "SELECT nextval(pg_get_serial_sequence(?, 'id')) FROM generate_series(1, ?)",
        (f"{conn.schema}.{table}", count))]


def _insert_fresh(conn, source_id, dataset_id, items, origin):
    stamp = now()
    document_ids = _reserve(conn, "documents", len(items))
    record_ids = _reserve(conn, "source_records", len(items))
    documents, records, identifiers, files, authored = [], [], [], [], []
    for (record, original), document_id, record_id in zip(items, document_ids, record_ids):
        encoded, normalized, digest = _encode(record, original)
        values, weighted, authors = _document_values([json.loads(normalized)])
        documents.append((document_id, stamp, *values.values(), *weighted))
        records.append((record_id, document_id, source_id, dataset_id, record.external_id, digest,
                        zlib.compress(encoded, 6), normalized, record.location, stamp, origin))
        identifiers += [(record_id, document_id, s, v) for s, v in record.identifiers]
        files += [(record_id, document_id, source_id, f.get("format"), f.get("size_bytes"), f.get("sha256"),
                   f.get("md5"), f.get("filename"), f.get("availability"), f.get("location"))
                  for f in record.files]
        authored += [(document_id, position, a["name"], a.get("orcid", ""))
                     for position, a in enumerate(authors)]
        columns = list(values)

    search = " || ".join(f"setweight(to_tsvector('simple', ?), '{w}')" for w in "ABCD")
    conn.executemany(
        f"INSERT INTO documents (id, created_at, {', '.join(columns)}, search) OVERRIDING SYSTEM VALUE "
        f"VALUES (?,?,{','.join('?' * len(columns))},{search})", documents)
    conn.executemany(
        "INSERT INTO source_records (id, document_id, source_id, dataset_id, external_id, record_hash, "
        "original, normalized, location, imported_at, origin) OVERRIDING SYSTEM VALUE "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)", records)
    conn.executemany(
        "INSERT INTO identifiers (source_record_id, document_id, scheme, value) VALUES (?,?,?,?) "
        "ON CONFLICT DO NOTHING", identifiers)
    if files:
        conn.executemany(
            "INSERT INTO files (source_record_id, document_id, source_id, format, size_bytes, sha256, md5, "
            "filename, availability, location) VALUES (?,?,?,?,?,?,?,?,?,?)", files)
    if not authored:
        return
    keys = [(normalize.key(name), orcid) for _, _, name, orcid in authored]
    first_names = {}
    for key, (_, _, name, _) in zip(keys, authored):
        first_names.setdefault(key, name)
    wanted = ([k[0] for k in first_names], [k[1] for k in first_names])
    conn.execute(
        "INSERT INTO authors (name, normalized_name, orcid) SELECT * FROM unnest(?::text[], ?::text[], ?::text[]) "
        "ON CONFLICT (normalized_name, orcid) DO NOTHING", (list(first_names.values()), *wanted))
    known = {(r["normalized_name"], r["orcid"]): (r["id"], r["name"]) for r in conn.execute(
        "SELECT a.id, a.name, a.normalized_name, a.orcid FROM unnest(?::text[], ?::text[]) AS w(n, o) "
        "JOIN authors a ON a.normalized_name = w.n AND a.orcid = w.o", wanted)}
    conn.executemany(
        "INSERT INTO document_authors (document_id, position, author_id) VALUES (?,?,?)",
        [(document_id, position, known[key][0]) for key, (document_id, position, _, _) in zip(keys, authored)])
    for key, (_, _, name, orcid) in zip(keys, authored):
        if name != known[key][1]:  # remembers the other spelling
            _author_id(conn, name, orcid)


def _attempt(conn, work):
    """Run work inside a savepoint: (result, None) or (None, error)."""
    conn.execute("SAVEPOINT record")
    try:
        result = work()
    except MemoryError:
        raise
    except Exception as exc:
        # Disk full, a lost connection and the like are not one record's fault.
        if not conn.in_transaction or isinstance(exc, database.OperationalError):
            raise
        conn.execute("ROLLBACK TO SAVEPOINT record")
        conn.execute("RELEASE SAVEPOINT record")
        return None, exc
    conn.execute("RELEASE SAVEPOINT record")
    return result, None


def upsert_many(conn, source_id, dataset_id, items, origin=None):
    """Store [(record, original)] inside the caller's transaction.

    Returns, per item, 'imported', 'updated', 'skipped' or the exception that
    kept that one record out.
    """
    outcomes = [None] * len(items)
    if len(items) > 1:
        def bulk():
            chosen = _fresh(conn, source_id, items)
            if chosen:
                _insert_fresh(conn, source_id, dataset_id, [items[i] for i in chosen], origin)
            return chosen

        chosen, error = _attempt(conn, bulk)
        # After an error every record is retried alone, which isolates the bad one.
        for index in chosen or ():
            outcomes[index] = "imported"
    for index, (record, original) in enumerate(items):
        if outcomes[index] is None:
            result, error = _attempt(
                conn, lambda: upsert(conn, source_id, dataset_id, record, original, origin))
            outcomes[index] = error or result
    return outcomes
