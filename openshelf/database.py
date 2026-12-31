"""PostgreSQL schema, connections, integrity checks and backups.

The rest of the engine writes SQL with "?" placeholders and reads rows by name
or position; the small wrappers here provide that on top of psycopg.
"""

import os
import re
import subprocess
from datetime import datetime, timezone

from .errors import OpenShelfError

try:
    import psycopg
except ImportError:  # pragma: no cover - reported when a connection is needed
    psycopg = None

Error = psycopg.Error if psycopg else OSError
OperationalError = psycopg.OperationalError if psycopg else OSError

TORRENT_SCHEMA = "\nCREATE TABLE IF NOT EXISTS torrent_releases (\n    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,\n    source_id TEXT NOT NULL REFERENCES sources(id),\n    dataset_id BIGINT REFERENCES datasets(id),\n    external_id TEXT NOT NULL,\n    btih TEXT,\n    display_name TEXT NOT NULL,\n    group_name TEXT,\n    top_level_group_name TEXT,\n    magnet_link TEXT,\n    source_url TEXT,\n    torrent_size BIGINT,\n    data_size BIGINT,\n    num_files BIGINT,\n    is_metadata BOOLEAN,\n    obsolete BOOLEAN,\n    record_hash BYTEA NOT NULL,\n    original BYTEA NOT NULL,\n    normalized TEXT NOT NULL,\n    imported_at TEXT NOT NULL,\n    UNIQUE (source_id, external_id)\n);\nCREATE UNIQUE INDEX IF NOT EXISTS torrent_releases_btih ON torrent_releases(btih) WHERE btih IS NOT NULL;\nCREATE INDEX IF NOT EXISTS torrent_releases_group ON torrent_releases(top_level_group_name, group_name);\nCREATE TABLE IF NOT EXISTS torrent_files (\n    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,\n    torrent_release_id BIGINT NOT NULL REFERENCES torrent_releases(id) ON DELETE CASCADE,\n    file_index INTEGER NOT NULL,\n    path TEXT NOT NULL,\n    size_bytes BIGINT,\n    md5_candidate TEXT,\n    extension TEXT,\n    UNIQUE (torrent_release_id, file_index)\n);\nCREATE INDEX IF NOT EXISTS torrent_files_md5 ON torrent_files(md5_candidate) WHERE md5_candidate IS NOT NULL;\nCREATE INDEX IF NOT EXISTS torrent_files_extension ON torrent_files(extension);\nCREATE TABLE IF NOT EXISTS document_torrent_links (\n    document_id BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,\n    torrent_file_id BIGINT NOT NULL REFERENCES torrent_files(id) ON DELETE CASCADE,\n    file_aacid TEXT,\n    match_method TEXT NOT NULL,\n    confidence DOUBLE PRECISION,\n    verification TEXT NOT NULL DEFAULT 'unverified',\n    created_at TEXT NOT NULL,\n    PRIMARY KEY (document_id, torrent_file_id)\n);\nCREATE INDEX IF NOT EXISTS document_torrent_links_file ON document_torrent_links(torrent_file_id);\nCREATE TABLE IF NOT EXISTS torrent_manifests (\n    torrent_release_id BIGINT PRIMARY KEY REFERENCES torrent_releases(id) ON DELETE CASCADE,\n    sha256 TEXT NOT NULL,\n    original BYTEA NOT NULL,\n    file_count INTEGER NOT NULL,\n    infohash_verified BOOLEAN NOT NULL,\n    source_name TEXT,\n    imported_at TEXT NOT NULL\n);\n"

SCHEMA_VERSION = 7  # versions 1 and 2 were SQLite
MIGRATIONS = {
    # datasets.fetched; earlier fetch jobs say which datasets they registered
    3: """ALTER TABLE datasets ADD COLUMN fetched INTEGER NOT NULL DEFAULT 0;
          UPDATE datasets SET fetched = 1 WHERE id IN (
              SELECT json_array_elements_text(params::json -> 'datasets')::bigint FROM jobs
              WHERE type = 'fetch' AND params::json -> 'datasets' IS NOT NULL)""",
    4: TORRENT_SCHEMA + """
INSERT INTO torrent_releases (
    source_id, dataset_id, external_id, btih, display_name, magnet_link, source_url,
    record_hash, original, normalized, imported_at
)
SELECT r.source_id, r.dataset_id, r.external_id, ident.btih,
       COALESCE(r.normalized::jsonb ->> 'title', r.external_id),
       r.normalized::jsonb ->> 'magnet_link', r.location,
       r.record_hash, r.original, r.normalized, r.imported_at
FROM source_records r
LEFT JOIN LATERAL (
    SELECT item ->> 1 AS btih
    FROM jsonb_array_elements(COALESCE(r.normalized::jsonb -> 'identifiers', '[]'::jsonb)) AS item
    WHERE item ->> 0 = 'btih' LIMIT 1
) ident ON TRUE
WHERE r.source_id = 'annas-archive'
ON CONFLICT (source_id, external_id) DO NOTHING;
CREATE TEMP TABLE _aa_migration_documents ON COMMIT DROP AS
SELECT DISTINCT document_id FROM source_records
WHERE source_id = 'annas-archive' AND document_id IS NOT NULL;
DELETE FROM source_records WHERE source_id = 'annas-archive';
DELETE FROM documents d
WHERE d.id IN (SELECT document_id FROM _aa_migration_documents)
  AND NOT EXISTS (SELECT 1 FROM source_records r WHERE r.document_id = d.id);
""",
    5: """CREATE TABLE IF NOT EXISTS torrent_manifests (
        torrent_release_id BIGINT PRIMARY KEY REFERENCES torrent_releases(id) ON DELETE CASCADE,
        sha256 TEXT NOT NULL, original BYTEA NOT NULL, file_count INTEGER NOT NULL,
        infohash_verified BOOLEAN NOT NULL, source_name TEXT, imported_at TEXT NOT NULL
    );""",
    6: "CREATE INDEX IF NOT EXISTS files_md5 ON files(md5) WHERE md5 IS NOT NULL;",
}

SCHEMA = """
CREATE SEQUENCE record_changes;
CREATE TABLE sources (
    id TEXT PRIMARY KEY, display_name TEXT NOT NULL, description TEXT, url TEXT,
    adapter TEXT NOT NULL, formats TEXT, update_frequency TEXT, usage_notes TEXT,
    last_sync TEXT
);
CREATE TABLE datasets (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
    name TEXT NOT NULL, version TEXT NOT NULL DEFAULT '', url TEXT, path TEXT,
    format TEXT, estimated_bytes BIGINT, size_bytes BIGINT, sha256 TEXT,
    expected_sha256 TEXT, record_count BIGINT, status TEXT NOT NULL,
    fetched INTEGER NOT NULL DEFAULT 0,  -- downloaded by OpenShelf from the official source
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE (source_id, name, version)
);
CREATE TABLE documents (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, canonical_id TEXT, doi TEXT, isbn TEXT,
    title TEXT NOT NULL, alt_titles TEXT, authors_text TEXT, year INTEGER,
    language TEXT, abstract TEXT, publisher TEXT, journal TEXT, edition TEXT,
    doc_type TEXT, norm_title TEXT, work_key TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, search tsvector
);
CREATE INDEX documents_search ON documents USING gin (search);
CREATE INDEX documents_title_year ON documents(md5(norm_title), year);
CREATE INDEX documents_work_key ON documents(md5(work_key));
CREATE INDEX documents_year ON documents(year);
CREATE TABLE peers (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL, public_key TEXT NOT NULL UNIQUE, priority INTEGER NOT NULL DEFAULT 0,
    blocked INTEGER NOT NULL DEFAULT 0, accepted BIGINT NOT NULL DEFAULT 0,
    rejected BIGINT NOT NULL DEFAULT 0, reports BIGINT NOT NULL DEFAULT 0,
    last_number BIGINT NOT NULL DEFAULT 0, last_line BIGINT NOT NULL DEFAULT 0,
    last_sync TEXT, created_at TEXT NOT NULL
);
CREATE TABLE source_records (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES documents(id),
    source_id TEXT NOT NULL REFERENCES sources(id),
    dataset_id BIGINT REFERENCES datasets(id), external_id TEXT NOT NULL,
    record_hash BYTEA NOT NULL, original BYTEA NOT NULL, normalized TEXT NOT NULL,
    location TEXT, imported_at TEXT NOT NULL,
    origin BIGINT REFERENCES peers(id),  -- NULL: fetched or imported here
    changed BIGINT NOT NULL DEFAULT nextval('record_changes'),
    UNIQUE (source_id, external_id)
);
CREATE INDEX source_records_document ON source_records(document_id);
CREATE INDEX source_records_changed ON source_records(changed) WHERE origin IS NULL;
CREATE INDEX source_records_origin ON source_records(origin) WHERE origin IS NOT NULL;
CREATE TABLE identifiers (
    source_record_id BIGINT NOT NULL REFERENCES source_records(id) ON DELETE CASCADE,
    document_id BIGINT NOT NULL REFERENCES documents(id),
    scheme TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (source_record_id, scheme, value)
);
CREATE INDEX identifiers_lookup ON identifiers(scheme, value);
CREATE INDEX identifiers_document ON identifiers(document_id, scheme);
CREATE TABLE authors (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name TEXT NOT NULL,
    normalized_name TEXT NOT NULL, orcid TEXT NOT NULL DEFAULT '', alt_names TEXT,
    UNIQUE (normalized_name, orcid)
);
CREATE TABLE document_authors (
    document_id BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, author_id BIGINT NOT NULL REFERENCES authors(id),
    PRIMARY KEY (document_id, position)
);
CREATE INDEX document_authors_author ON document_authors(author_id);
CREATE TABLE files (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_record_id BIGINT NOT NULL REFERENCES source_records(id) ON DELETE CASCADE,
    document_id BIGINT NOT NULL REFERENCES documents(id),
    source_id TEXT NOT NULL REFERENCES sources(id),
    format TEXT, size_bytes BIGINT, sha256 TEXT, md5 TEXT, filename TEXT,
    availability TEXT, location TEXT, verification TEXT NOT NULL DEFAULT 'unverified'
);
CREATE INDEX files_document ON files(document_id);
CREATE INDEX files_record ON files(source_record_id);
CREATE INDEX files_md5 ON files(md5) WHERE md5 IS NOT NULL;
CREATE TABLE duplicate_candidates (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_a BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    document_b BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL,
    UNIQUE (document_a, document_b)
);
CREATE INDEX duplicate_candidates_b ON duplicate_candidates(document_b);
CREATE TABLE merge_history (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, kept_document BIGINT NOT NULL,
    merged_document BIGINT NOT NULL, snapshot TEXT NOT NULL, merged_at TEXT NOT NULL
);
CREATE TABLE jobs (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, type TEXT NOT NULL, source_id TEXT,
    dataset_id BIGINT REFERENCES datasets(id), status TEXT NOT NULL, stage TEXT,
    requested_action TEXT, params TEXT, current_record BIGINT NOT NULL DEFAULT 0,
    total BIGINT, done BIGINT NOT NULL DEFAULT 0,
    imported BIGINT NOT NULL DEFAULT 0, updated BIGINT NOT NULL DEFAULT 0,
    skipped BIGINT NOT NULL DEFAULT 0, errors BIGINT NOT NULL DEFAULT 0,
    speed DOUBLE PRECISION, eta_seconds DOUBLE PRECISION, message TEXT,
    elapsed_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, started_at TEXT, updated_at TEXT NOT NULL, finished_at TEXT
);
CREATE TABLE checkpoints (
    dataset_id BIGINT PRIMARY KEY REFERENCES datasets(id) ON DELETE CASCADE,
    job_id BIGINT, source_id TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL,
    last_record BIGINT NOT NULL, imported BIGINT NOT NULL, updated BIGINT NOT NULL,
    skipped BIGINT NOT NULL, errors BIGINT NOT NULL, status TEXT NOT NULL,
    saved_at TEXT NOT NULL
);
CREATE TABLE import_errors (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, job_id BIGINT, source_id TEXT, dataset TEXT,
    record_number BIGINT, category TEXT, description TEXT, created_at TEXT NOT NULL
);
CREATE INDEX import_errors_job ON import_errors(job_id);
-- Own records that were withdrawn, so that friends withdraw them too.
CREATE TABLE tombstones (
    source_id TEXT NOT NULL, external_id TEXT NOT NULL,
    changed BIGINT NOT NULL DEFAULT nextval('record_changes'),
    PRIMARY KEY (source_id, external_id)
);
-- Spam reports: peer_id 0 is this node, anything else a friend's published flag.
CREATE TABLE flags (
    peer_id BIGINT NOT NULL, source_id TEXT NOT NULL, external_id TEXT NOT NULL,
    created_at TEXT NOT NULL, changed BIGINT NOT NULL DEFAULT nextval('record_changes'),
    PRIMARY KEY (source_id, external_id, peer_id)
);
CREATE TABLE quarantine (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    peer_id BIGINT NOT NULL REFERENCES peers(id) ON DELETE CASCADE,
    source_id TEXT NOT NULL, external_id TEXT NOT NULL, record TEXT NOT NULL,
    reason TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE (peer_id, source_id, external_id)
);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Row:
    """A result row readable by column name or position, like sqlite3.Row."""

    __slots__ = ("_names", "_values")

    def __init__(self, names, values):
        self._names, self._values = names, values

    def __getitem__(self, key):
        return self._values[self._names[key] if isinstance(key, str) else key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def keys(self):
        return list(self._names)


def _row_factory(cursor):
    names = {column.name: i for i, column in enumerate(cursor.description or ())}
    return lambda values: Row(names, values)


def _placeholders(sql):
    return sql.replace("%", "%%").replace("?", "%s")


class Connection:
    def __init__(self, raw, url, schema):
        self.raw, self.url, self.schema = raw, url, schema

    def execute(self, sql, parameters=()):
        if parameters:
            return self.raw.execute(_placeholders(sql), tuple(parameters))
        return self.raw.execute(sql)

    def executemany(self, sql, rows):
        cursor = self.raw.cursor()
        cursor.executemany(_placeholders(sql), rows)
        return cursor

    @property
    def in_transaction(self):
        return (not self.raw.closed and
                self.raw.info.transaction_status != psycopg.pq.TransactionStatus.IDLE)

    def close(self):
        self.raw.close()


def settings(config):
    url = os.environ.get("OPENSHELF_DATABASE_URL") or config.get("database", "url")
    schema = config.get("database", "schema")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema):
        raise OpenShelfError("config database.schema: lowercase letters, digits and _ only")
    return url, schema


def _split_password(url):
    """(connection string without its password, password or None)."""
    try:
        parts = psycopg.conninfo.conninfo_to_dict(url)
    except psycopg.ProgrammingError:
        return "(unreadable connection string)", None
    password = parts.pop("password", None)
    return (url, None) if password is None else (psycopg.conninfo.make_conninfo(**parts), password)


def redacted(url):
    """The connection string as it may be shown or logged."""
    return _split_password(url)[0]


def connect(config, create=False):
    if psycopg is None:
        raise OpenShelfError("PostgreSQL driver missing: install the python3-psycopg package")
    url, schema = settings(config)
    try:
        raw = psycopg.connect(url, autocommit=True, row_factory=_row_factory, connect_timeout=10)
    except psycopg.Error as exc:
        _, password = _split_password(url)
        reason = str(exc).strip()
        if password:
            reason = reason.replace(password, "***")
        raise OpenShelfError(f"cannot connect to PostgreSQL ({redacted(url)}): {reason}") from None
    conn = Connection(raw, url, schema)
    conn.execute(f'SET search_path TO "{schema}"')
    conn.execute("SET client_min_messages TO warning")
    if not create:
        version = schema_version(conn)
        if version != SCHEMA_VERSION:
            conn.close()
            if version is None:
                raise OpenShelfError("database not initialized; run 'openshelf init' first")
            hint = "; run 'openshelf init' to upgrade it" if version in MIGRATIONS else ""
            raise OpenShelfError(f"unsupported database schema version {version}{hint}")
    return conn


def schema_version(conn):
    if conn.execute("SELECT to_regclass(?)", (f"{conn.schema}.schema_info",)).fetchone()[0] is None:
        return None
    return conn.execute("SELECT version FROM schema_info").fetchone()[0]


class transaction:
    """BEGIN ... COMMIT, rolled back on any exception.

    exclusive=True serializes everything that writes catalog records (imports,
    merges, peer syncs), while searches and job control carry on.
    """

    def __init__(self, conn, exclusive=False):
        self.conn, self.exclusive = conn, exclusive

    def __enter__(self):
        self.conn.execute("BEGIN")
        if self.exclusive:
            self.conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (self.conn.schema,))
        return self.conn

    def __exit__(self, kind, value, traceback):
        if self.conn.in_transaction:
            self.conn.execute("COMMIT" if kind is None else "ROLLBACK")


def initialize(config):
    for directory in config.directories():
        directory.mkdir(parents=True, exist_ok=True)
    conn = connect(config, create=True)
    with transaction(conn, exclusive=True):
        version = schema_version(conn)
        if version is None:
            conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{conn.schema}"')
            conn.execute(SCHEMA)
            conn.execute(TORRENT_SCHEMA)
            conn.execute("CREATE TABLE schema_info (version INTEGER NOT NULL)")
            conn.execute(f"INSERT INTO schema_info VALUES ({SCHEMA_VERSION})")
            version = SCHEMA_VERSION
        while version in MIGRATIONS:
            conn.execute(MIGRATIONS[version])
            version += 1
            conn.execute("UPDATE schema_info SET version = ?", (version,))
    if version != SCHEMA_VERSION:
        conn.close()
        raise OpenShelfError(f"unsupported database schema version {version}")
    return conn


def size_bytes(conn):
    return int(conn.execute(
        "SELECT COALESCE(SUM(pg_total_relation_size(c.oid)), 0) FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = ? AND c.relkind IN ('r','S')",
        (conn.schema,)).fetchone()[0])


def check(conn):
    """Return a list of problems; empty means healthy.

    Reads every table (which verifies page checksums where the cluster has
    them), and looks for unusable indexes and documents without records.
    """
    problems = []
    try:
        for row in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = ?", (conn.schema,)).fetchall():
            conn.execute(f'SELECT COUNT(t.*::text) FROM "{row[0]}" t').fetchone()
        problems += [f"unusable index {r[0]}" for r in conn.execute(
            "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = ? AND NOT i.indisvalid",
            (conn.schema,))]
        orphans = conn.execute(
            "SELECT COUNT(*) FROM documents d WHERE NOT EXISTS "
            "(SELECT 1 FROM source_records r WHERE r.document_id = d.id)").fetchone()[0]
        if orphans:
            problems.append(f"{orphans} documents have no source record")
    except psycopg.Error as exc:
        problems.append(str(exc).strip())
    return problems


def backup(conn, destination, tick=None):
    """pg_dump this schema. Restore with pg_restore; see OPERATIONS.md."""
    partial = destination.with_name(destination.name + ".partial")
    command = ["pg_dump", "--format=custom", f"--schema={conn.schema}", f"--file={partial}"]
    url, password = _split_password(conn.url)
    command.append(f"--dbname={url}")
    # Arguments are visible to every user in the process list; the environment is not.
    environment = None if password is None else {**os.environ, "PGPASSWORD": password}
    try:
        process = subprocess.Popen(command, stderr=subprocess.PIPE, text=True, env=environment)
        try:
            while True:
                try:
                    _, errors = process.communicate(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    if tick:
                        tick()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if process.returncode:
            raise OpenShelfError(f"pg_dump failed: {errors.strip()[:500]}")
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)
