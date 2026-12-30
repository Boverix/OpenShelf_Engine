"""SQLite schema, connections, integrity checks and backups."""

import sqlite3
from datetime import datetime, timezone

from .errors import OpenShelfError

SCHEMA_VERSION = 2
MIGRATIONS = {1: "ALTER TABLE jobs ADD COLUMN params TEXT;"}

SCHEMA = """
CREATE TABLE sources (
    id TEXT PRIMARY KEY, display_name TEXT NOT NULL, description TEXT, url TEXT,
    adapter TEXT NOT NULL, formats TEXT, update_frequency TEXT, usage_notes TEXT,
    last_sync TEXT
);
CREATE TABLE datasets (
    id INTEGER PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
    name TEXT NOT NULL, version TEXT NOT NULL DEFAULT '', url TEXT, path TEXT,
    format TEXT, estimated_bytes INTEGER, size_bytes INTEGER, sha256 TEXT,
    expected_sha256 TEXT, record_count INTEGER, status TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE (source_id, name, version)
);
CREATE TABLE documents (
    id INTEGER PRIMARY KEY, canonical_id TEXT, doi TEXT, isbn TEXT,
    title TEXT NOT NULL, alt_titles TEXT, authors_text TEXT, year INTEGER,
    language TEXT, abstract TEXT, publisher TEXT, journal TEXT, edition TEXT,
    doc_type TEXT, norm_title TEXT, work_key TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX documents_title_year ON documents(norm_title, year);
CREATE INDEX documents_work_key ON documents(work_key);
CREATE INDEX documents_year ON documents(year);
CREATE TABLE source_records (
    id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
    source_id TEXT NOT NULL REFERENCES sources(id),
    dataset_id INTEGER REFERENCES datasets(id), external_id TEXT NOT NULL,
    record_hash BLOB NOT NULL, original BLOB NOT NULL, normalized TEXT NOT NULL,
    location TEXT, imported_at TEXT NOT NULL,
    UNIQUE (source_id, external_id)
);
CREATE INDEX source_records_document ON source_records(document_id);
CREATE TABLE identifiers (
    source_record_id INTEGER NOT NULL REFERENCES source_records(id) ON DELETE CASCADE,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    scheme TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (source_record_id, scheme, value)
) WITHOUT ROWID;
CREATE INDEX identifiers_lookup ON identifiers(scheme, value);
CREATE INDEX identifiers_document ON identifiers(document_id, scheme);
CREATE TABLE authors (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, normalized_name TEXT NOT NULL,
    orcid TEXT NOT NULL DEFAULT '', alt_names TEXT,
    UNIQUE (normalized_name, orcid)
);
CREATE TABLE document_authors (
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, author_id INTEGER NOT NULL REFERENCES authors(id),
    PRIMARY KEY (document_id, position)
) WITHOUT ROWID;
CREATE INDEX document_authors_author ON document_authors(author_id);
CREATE TABLE files (
    id INTEGER PRIMARY KEY,
    source_record_id INTEGER NOT NULL REFERENCES source_records(id) ON DELETE CASCADE,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    source_id TEXT NOT NULL REFERENCES sources(id),
    format TEXT, size_bytes INTEGER, sha256 TEXT, md5 TEXT, filename TEXT,
    availability TEXT, location TEXT, verification TEXT NOT NULL DEFAULT 'unverified'
);
CREATE INDEX files_document ON files(document_id);
CREATE INDEX files_record ON files(source_record_id);
CREATE TABLE duplicate_candidates (
    id INTEGER PRIMARY KEY,
    document_a INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    document_b INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL,
    UNIQUE (document_a, document_b)
);
CREATE INDEX duplicate_candidates_b ON duplicate_candidates(document_b);
CREATE TABLE merge_history (
    id INTEGER PRIMARY KEY, kept_document INTEGER NOT NULL,
    merged_document INTEGER NOT NULL, snapshot TEXT NOT NULL, merged_at TEXT NOT NULL
);
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY, type TEXT NOT NULL, source_id TEXT,
    dataset_id INTEGER REFERENCES datasets(id), status TEXT NOT NULL, stage TEXT,
    requested_action TEXT, params TEXT, current_record INTEGER NOT NULL DEFAULT 0,
    total INTEGER, done INTEGER NOT NULL DEFAULT 0,
    imported INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0,
    speed REAL, eta_seconds REAL, message TEXT,
    elapsed_seconds REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, started_at TEXT, updated_at TEXT NOT NULL, finished_at TEXT
);
CREATE TABLE checkpoints (
    dataset_id INTEGER PRIMARY KEY REFERENCES datasets(id) ON DELETE CASCADE,
    job_id INTEGER, source_id TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL,
    last_record INTEGER NOT NULL, imported INTEGER NOT NULL, updated INTEGER NOT NULL,
    skipped INTEGER NOT NULL, errors INTEGER NOT NULL, status TEXT NOT NULL,
    saved_at TEXT NOT NULL
);
CREATE TABLE import_errors (
    id INTEGER PRIMARY KEY, job_id INTEGER, source_id TEXT, dataset TEXT,
    record_number INTEGER, category TEXT, description TEXT, created_at TEXT NOT NULL
);
CREATE INDEX import_errors_job ON import_errors(job_id);
CREATE VIRTUAL TABLE documents_fts USING fts5(
    title, alt_titles, authors_text, abstract, publisher, journal,
    content='documents', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER documents_ai AFTER INSERT ON documents BEGIN
    INSERT INTO documents_fts(rowid, title, alt_titles, authors_text, abstract, publisher, journal)
    VALUES (new.id, new.title, new.alt_titles, new.authors_text, new.abstract, new.publisher, new.journal);
END;
CREATE TRIGGER documents_ad AFTER DELETE ON documents BEGIN
    INSERT INTO documents_fts(documents_fts, rowid, title, alt_titles, authors_text, abstract, publisher, journal)
    VALUES ('delete', old.id, old.title, old.alt_titles, old.authors_text, old.abstract, old.publisher, old.journal);
END;
CREATE TRIGGER documents_au AFTER UPDATE ON documents BEGIN
    INSERT INTO documents_fts(documents_fts, rowid, title, alt_titles, authors_text, abstract, publisher, journal)
    VALUES ('delete', old.id, old.title, old.alt_titles, old.authors_text, old.abstract, old.publisher, old.journal);
    INSERT INTO documents_fts(rowid, title, alt_titles, authors_text, abstract, publisher, journal)
    VALUES (new.id, new.title, new.alt_titles, new.authors_text, new.abstract, new.publisher, new.journal);
END;
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(config, create=False):
    path = config.db_path
    if not create and not path.exists():
        raise OpenShelfError(f"database not found at {path}; run 'openshelf init' first")
    # Autocommit mode: every transaction is opened explicitly with transaction().
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute("PRAGMA temp_store = FILE")
    conn.execute(f"PRAGMA cache_size = -{int(config.get('database', 'cache_size_mb')) * 1024}")
    if not create:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            conn.close()
            hint = "; run 'openshelf init' to upgrade it" if version in MIGRATIONS else ""
            raise OpenShelfError(f"unsupported database schema version {version}{hint}")
    return conn


class transaction:
    """BEGIN IMMEDIATE ... COMMIT, rolled back on any exception."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, kind, value, traceback):
        # SQLite may already have rolled back (disk full, I/O error).
        if self.conn.in_transaction:
            self.conn.execute("COMMIT" if kind is None else "ROLLBACK")


def initialize(config):
    for directory in config.directories():
        directory.mkdir(parents=True, exist_ok=True)
    conn = connect(config, create=True)
    conn.execute("PRAGMA journal_mode = WAL")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        conn.executescript(f"BEGIN; {SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
    while version in MIGRATIONS:
        conn.executescript(f"BEGIN; {MIGRATIONS[version]} PRAGMA user_version = {version + 1}; COMMIT;")
        version += 1
    if version not in (0, SCHEMA_VERSION):
        raise OpenShelfError(f"unsupported database schema version {version}")
    return conn


def check(conn):
    """Return a list of problems; empty means healthy."""
    problems = [r[0] for r in conn.execute("PRAGMA integrity_check") if r[0] != "ok"]
    problems += [f"foreign key violation in {r[0]} row {r[1]}" for r in conn.execute("PRAGMA foreign_key_check")]
    try:
        conn.execute("INSERT INTO documents_fts(documents_fts, rank) VALUES ('integrity-check', 1)")
    except sqlite3.DatabaseError as exc:
        problems.append(f"search index: {exc}")
    return problems


def backup(conn, destination, progress=None):
    partial = destination.with_name(destination.name + ".partial")
    target = sqlite3.connect(partial)
    try:
        # A transaction on the source pins one snapshot, so concurrent writers
        # cannot force the copy to restart over and over.
        conn.execute("BEGIN")
        conn.execute("SELECT 1 FROM sqlite_master").fetchone()
        conn.backup(target, pages=2000, progress=progress)
    except BaseException:
        target.close()
        partial.unlink(missing_ok=True)
        raise
    else:
        target.close()
        partial.replace(destination)
    finally:
        if conn.in_transaction:
            conn.execute("COMMIT")
