"""Catalog inventory: which sources exist and what is known about their datasets."""

from ..adapters import REGISTRY, get_adapter
from ..database import now, transaction
from ..errors import NotFoundError

# Dataset life cycle. "Catalog available" and "imported" are deliberately distinct.
DISCOVERED, AVAILABLE, INSPECTED = "discovered", "available", "inspected"
DOWNLOADED, VERIFIED = "downloaded", "verified"
PARTIAL, IMPORTED = "partially_imported", "imported"
OUTDATED, UNAVAILABLE = "outdated", "unavailable"
STATUSES = (DISCOVERED, AVAILABLE, INSPECTED, DOWNLOADED, VERIFIED, PARTIAL, IMPORTED, OUTDATED, UNAVAILABLE)


def sync_sources(conn):
    """Make the sources table reflect the installed adapters."""
    with transaction(conn):
        for source_id, adapter in sorted(REGISTRY.items()):
            conn.execute(
                "INSERT INTO sources (id, display_name, description, url, adapter, formats, "
                "update_frequency, usage_notes) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET display_name = excluded.display_name, "
                "description = excluded.description, url = excluded.url, adapter = excluded.adapter, "
                "formats = excluded.formats, update_frequency = excluded.update_frequency, "
                "usage_notes = excluded.usage_notes",
                (source_id, adapter.display_name, adapter.description, adapter.url, adapter.__name__,
                 ",".join(adapter.formats), adapter.update_frequency, adapter.usage_notes))


def list_sources(conn):
    rows = conn.execute(
        "SELECT s.*, "
        "(SELECT COUNT(*) FROM datasets d WHERE d.source_id = s.id) AS datasets, "
        "(SELECT COUNT(*) FROM source_records r WHERE r.source_id = s.id) + "
        "(SELECT COUNT(*) FROM torrent_releases tr WHERE tr.source_id = s.id) AS records, "
        "(SELECT status FROM datasets d WHERE d.source_id = s.id ORDER BY updated_at DESC, id DESC LIMIT 1) "
        "AS status FROM sources s ORDER BY s.id")
    return [dict(r) for r in rows]


def datasets(conn, source_id=None):
    where, args = ("WHERE source_id = ?", (source_id,)) if source_id else ("", ())
    return [dict(r) for r in conn.execute(f"SELECT * FROM datasets {where} ORDER BY id", args)]


def get_dataset(conn, dataset_id):
    row = conn.execute("SELECT * FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"no such dataset: {dataset_id}")
    return dict(row)


def set_dataset(conn, dataset_id, **fields):
    """Update a dataset. The caller owns the transaction, if one is open."""
    fields["updated_at"] = now()
    columns = ", ".join(f"{name} = ?" for name in fields)
    conn.execute(f"UPDATE datasets SET {columns} WHERE id = ?", (*fields.values(), dataset_id))


def save_dataset(conn, source_id, name, version, **fields):
    """Create or update the dataset identified by (source, name, version)."""
    get_adapter(source_id)
    with transaction(conn):
        row = conn.execute(
            "SELECT id FROM datasets WHERE source_id = ? AND name = ? AND version = ?",
            (source_id, name, version)).fetchone()
        if row:
            dataset_id = row["id"]
        else:
            dataset_id = conn.execute(
                "INSERT INTO datasets (source_id, name, version, status, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?) RETURNING id",
                (source_id, name, version, DISCOVERED, now(), now())).fetchone()[0]
        set_dataset(conn, dataset_id, **fields)
    return dataset_id
