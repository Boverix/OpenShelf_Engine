"""Import and index .torrent metadata manifests without fetching torrent payloads.

A manifest is parsed in memory, its v1 infohash is verified against the
registered Anna's Archive release, and the compressed original is cached.
Filename-derived MD5 values are explicitly candidates, never verified hashes.
"""

import hashlib
import re
import zlib
from pathlib import Path

from ..database import now, transaction
from ..errors import OpenShelfError

MAX_MANIFEST_BYTES = 64 * 1024 * 1024
MAX_DEPTH = 64
MAX_FILES = 2_000_000
MD5_IN_NAME = re.compile(r"(?i)(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])")


class BencodeError(ValueError):
    pass


def _decode(data, pos=0, depth=0):
    if depth > MAX_DEPTH or pos >= len(data):
        raise BencodeError("invalid or excessively nested bencode")
    token = data[pos:pos + 1]
    if token == b"i":
        end = data.find(b"e", pos + 1)
        if end < 0:
            raise BencodeError("unterminated integer")
        raw = data[pos + 1:end]
        if not re.fullmatch(rb"-?(?:0|[1-9][0-9]*)", raw) or raw == b"-0":
            raise BencodeError("invalid integer")
        try:
            return int(raw), end + 1
        except ValueError as exc:
            raise BencodeError("invalid integer") from exc
    if token in (b"l", b"d"):
        is_dict = token == b"d"
        pos += 1
        values = {} if is_dict else []
        while pos < len(data) and data[pos:pos + 1] != b"e":
            if is_dict:
                key, pos = _decode(data, pos, depth + 1)
                if not isinstance(key, bytes) or key in values:
                    raise BencodeError("dictionary keys must be unique byte strings")
                value, pos = _decode(data, pos, depth + 1)
                values[key] = value
            else:
                value, pos = _decode(data, pos, depth + 1)
                values.append(value)
        if pos >= len(data):
            raise BencodeError("unterminated list or dictionary")
        return values, pos + 1
    if token.isdigit():
        colon = data.find(b":", pos)
        if colon < 0:
            raise BencodeError("invalid byte string")
        raw_len = data[pos:colon]
        if len(raw_len) > 12 or (len(raw_len) > 1 and raw_len.startswith(b"0")):
            raise BencodeError("invalid byte string length")
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise BencodeError("invalid byte string length") from exc
        start, end = colon + 1, colon + 1 + length
        if end > len(data):
            raise BencodeError("truncated byte string")
        return data[start:end], end
    raise BencodeError("invalid bencode token")


def _top_level(data):
    if not data.startswith(b"d"):
        raise BencodeError("torrent manifest must be a bencoded dictionary")
    pos, result, info_raw = 1, {}, None
    while pos < len(data) and data[pos:pos + 1] != b"e":
        key, pos = _decode(data, pos, 1)
        start = pos
        value, pos = _decode(data, pos, 1)
        if key in result:
            raise BencodeError("duplicate top-level key")
        result[key] = value
        if key == b"info":
            info_raw = data[start:pos]
    if pos != len(data) - 1 or data[pos:pos + 1] != b"e":
        raise BencodeError("trailing bytes or truncated torrent manifest")
    if not isinstance(result.get(b"info"), dict) or not info_raw:
        raise BencodeError("torrent manifest has no info dictionary")
    return result, info_raw


def _text(value):
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def _files(info):
    raw_root = info.get(b"name")
    if not isinstance(raw_root, bytes) or not raw_root:
        raise BencodeError("torrent info dictionary has no valid name")
    root = _text(raw_root)
    entries = info.get(b"files")
    if isinstance(entries, list):
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict) or not isinstance(entry.get(b"path"), list):
                raise BencodeError("invalid multi-file entry")
            if any(not isinstance(part, bytes) or not part for part in entry[b"path"]):
                raise BencodeError("invalid path component")
            parts = [root] + [_text(part) for part in entry[b"path"]]
            length = entry.get(b"length")
            if not isinstance(length, int) or length < 0:
                raise BencodeError("invalid file length")
            yield index, "/".join(p for p in parts if p), length
            if index >= MAX_FILES:
                raise BencodeError("torrent manifest contains too many files")
    else:
        length = info.get(b"length")
        if not isinstance(length, int) or length < 0:
            raise BencodeError("invalid single-file length")
        yield 0, root, length


def import_manifest(conn, path, expected_btih=None):
    """Validate and cache a manifest; return file and candidate-link counts."""
    path = Path(path)
    size = path.stat().st_size
    if size <= 0 or size > MAX_MANIFEST_BYTES:
        raise OpenShelfError(f"manifest size must be between 1 byte and {MAX_MANIFEST_BYTES:,} bytes")
    data = path.read_bytes()
    try:
        top, info_raw = _top_level(data)
        info = top[b"info"]
    except BencodeError as exc:
        raise OpenShelfError(f"invalid torrent manifest: {exc}") from exc
    if not isinstance(info.get(b"pieces"), bytes):
        raise OpenShelfError("only BitTorrent v1 or hybrid manifests with a v1 infohash are supported")
    try:
        files = list(_files(info))
    except BencodeError as exc:
        raise OpenShelfError(f"invalid torrent manifest: {exc}") from exc
    btih = hashlib.sha1(info_raw).hexdigest()
    if expected_btih and expected_btih.strip().lower() != btih:
        raise OpenShelfError(f"manifest infohash {btih} does not match requested BTIH {expected_btih}")
    release = conn.execute("SELECT id FROM torrent_releases WHERE btih = ?", (btih,)).fetchone()
    if not release:
        raise OpenShelfError(f"no registered torrent release matches manifest BTIH {btih}")
    release_id = release["id"]
    digest = hashlib.sha256(data).hexdigest()
    indexed_files = []
    for index, name, length in files:
        match = MD5_IN_NAME.search(Path(name).name)
        candidate = match.group(0).lower() if match else None
        extension = Path(name).suffix.lower().lstrip(".") or None
        indexed_files.append((index, name, length, candidate, extension))
        if len(indexed_files) > MAX_FILES:
            raise OpenShelfError("torrent manifest contains too many files")
    files = indexed_files
    with transaction(conn, exclusive=True):
        old = conn.execute(
            "SELECT sha256 FROM torrent_manifests WHERE torrent_release_id = ?", (release_id,)
        ).fetchone()
        if old and old["sha256"] == digest:
            return {"status": "unchanged", "files": len(files), "candidate_links": 0, "btih": btih}
        conn.execute(
            "INSERT INTO torrent_manifests (torrent_release_id, sha256, original, file_count, "
            "infohash_verified, source_name, imported_at) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT (torrent_release_id) DO UPDATE SET sha256=excluded.sha256, "
            "original=excluded.original, file_count=excluded.file_count, "
            "infohash_verified=excluded.infohash_verified, source_name=excluded.source_name, "
            "imported_at=excluded.imported_at",
            (release_id, digest, zlib.compress(data, 6), len(files), True, path.name, now()),
        )
        conn.execute("DELETE FROM torrent_files WHERE torrent_release_id = ?", (release_id,))
        for index, name, length, candidate, extension in files:
            conn.execute(
                "INSERT INTO torrent_files (torrent_release_id, file_index, path, size_bytes, "
                "md5_candidate, extension) VALUES (?,?,?,?,?,?)",
                (release_id, index, name, length, candidate, extension),
            )
        # Join only exact MD5 strings reported by a bibliographic source. The
        # filename itself is not proof of the content hash: keep verification open.
        conn.execute(
            "INSERT INTO document_torrent_links (document_id, torrent_file_id, match_method, "
            "confidence, verification, created_at) "
            "SELECT DISTINCT f.document_id, tf.id, 'md5_filename_candidate', NULL, 'unverified', ? "
            "FROM torrent_files tf JOIN files f ON lower(f.md5) = tf.md5_candidate "
            "WHERE tf.torrent_release_id = ? AND tf.md5_candidate IS NOT NULL "
            "ON CONFLICT (document_id, torrent_file_id) DO NOTHING",
            (now(), release_id),
        )
        linked = conn.execute(
            "SELECT COUNT(*) FROM document_torrent_links l JOIN torrent_files tf "
            "ON tf.id = l.torrent_file_id WHERE tf.torrent_release_id = ? "
            "AND l.match_method = 'md5_filename_candidate'",
            (release_id,),
        ).fetchone()[0]
    return {"status": "imported", "files": len(files), "candidate_links": linked, "btih": btih}


def refresh_candidate_links(conn, release_id=None):
    """Reconcile unverified filename-MD5 candidates with imported bibliographic file hashes."""
    scope, params = (" AND tf.torrent_release_id = ?", (release_id,)) if release_id is not None else ("", ())
    stamp = now()
    with transaction(conn, exclusive=True):
        conn.execute(
            "DELETE FROM document_torrent_links l USING torrent_files tf "
            "WHERE l.torrent_file_id = tf.id AND l.match_method = 'md5_filename_candidate' "
            "AND l.verification = 'unverified'" + scope +
            " AND NOT EXISTS (SELECT 1 FROM files f WHERE f.document_id = l.document_id "
            "AND f.md5 = tf.md5_candidate)",
            params,
        )
        cursor = conn.execute(
            "INSERT INTO document_torrent_links (document_id, torrent_file_id, match_method, "
            "confidence, verification, created_at) "
            "SELECT DISTINCT f.document_id, tf.id, 'md5_filename_candidate', NULL, 'unverified', ? "
            "FROM files f JOIN torrent_files tf ON f.md5 = tf.md5_candidate "
            "WHERE tf.md5_candidate IS NOT NULL" + scope +
            " ON CONFLICT (document_id, torrent_file_id) DO NOTHING",
            (stamp, *params),
        )
    return cursor.rowcount
