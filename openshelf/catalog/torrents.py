"""Persistence for torrent releases, separate from bibliographic documents."""

import hashlib
import json
import zlib

from ..adapters import get_adapter
from ..database import now


def _integer(value):
    try:
        number = int(value)
        return number if number >= 0 else None
    except (TypeError, ValueError):
        return None


def _boolean(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().casefold()
    if text in {"true", "1", "yes", "y"}:
        return True
    if text in {"false", "0", "no", "n"}:
        return False
    return None


def upsert_many(conn, source_id, dataset_id, raw_items):
    """Store a batch of raw torrent-feed objects; return imported/updated/skipped/errors."""
    adapter = get_adapter(source_id)
    outcomes = []
    stamp = now()
    for raw in raw_items:
        conn.execute("SAVEPOINT torrent_record")
        try:
            record = adapter.normalize(raw)
            if record is None:
                outcomes.append("skipped")
                continue
            encoded = json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
            normalized = json.dumps(record.as_dict(), ensure_ascii=False, sort_keys=True)
            digest = hashlib.sha256(encoded + normalized.encode("utf-8")).digest()[:16]
            original = zlib.compress(encoded, 6)
            btih = next((value for scheme, value in record.identifiers if scheme == "btih"), None)
            if btih:
                existing = conn.execute(
                    "SELECT id, record_hash FROM torrent_releases "
                    "WHERE btih = ? OR (source_id = ? AND external_id = ?) "
                    "ORDER BY CASE WHEN btih = ? THEN 0 ELSE 1 END LIMIT 1",
                    (btih, source_id, record.external_id, btih),
                ).fetchone()
            else:
                existing = conn.execute(
                    "SELECT id, record_hash FROM torrent_releases "
                    "WHERE source_id = ? AND external_id = ? LIMIT 1",
                    (source_id, record.external_id),
                ).fetchone()
            if existing and bytes(existing["record_hash"]) == digest:
                outcomes.append("skipped")
                continue
            values = (
                source_id, dataset_id, record.external_id, btih, record.title,
                raw.get("group_name"), raw.get("top_level_group_name"), record.magnet_link,
                record.location, _integer(raw.get("torrent_size")), _integer(raw.get("data_size")),
                _integer(raw.get("num_files")), _boolean(raw.get("is_metadata")),
                _boolean(raw.get("obsolete")), digest, original, normalized, stamp,
            )
            if existing:
                conn.execute(
                    "UPDATE torrent_releases SET source_id=?, dataset_id=?, external_id=?, btih=?, "
                    "display_name=?, group_name=?, top_level_group_name=?, magnet_link=?, source_url=?, "
                    "torrent_size=?, data_size=?, num_files=?, is_metadata=?, obsolete=?, record_hash=?, "
                    "original=?, normalized=?, imported_at=? WHERE id=?",
                    (*values, existing["id"]),
                )
                outcomes.append("updated")
            else:
                conn.execute(
                    "INSERT INTO torrent_releases (source_id, dataset_id, external_id, btih, display_name, "
                    "group_name, top_level_group_name, magnet_link, source_url, torrent_size, data_size, "
                    "num_files, is_metadata, obsolete, record_hash, original, normalized, imported_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    values,
                )
                outcomes.append("imported")
        except Exception as exc:
            conn.execute("ROLLBACK TO SAVEPOINT torrent_record")
            outcomes.append(exc)
        finally:
            conn.execute("RELEASE SAVEPOINT torrent_record")
    return outcomes
