"""Copies the records of an old SQLite database into PostgreSQL."""

import json
import sqlite3
import zlib
from pathlib import Path

from .database import transaction
from .errors import OpenShelfError
from .metadata.store import upsert_many
from .models import Record


def import_sqlite(conn, path, progress=None):
    """Safe to repeat: records already present are skipped. Returns the counts."""
    path = Path(path).resolve()
    if not path.is_file():
        raise OpenShelfError(f"no such file: {path}")
    old = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    counts = dict.fromkeys(("imported", "updated", "skipped"), 0)
    try:
        rows = old.execute("SELECT source_id, external_id, original, normalized FROM source_records ORDER BY id")
        while batch := rows.fetchmany(500):
            by_source = {}
            for source_id, external_id, original, normalized in batch:
                data = json.loads(normalized)
                data.pop("external_id", None)
                data["identifiers"] = [tuple(i) for i in data["identifiers"]]
                by_source.setdefault(source_id, []).append(
                    (Record(external_id=external_id, **data), json.loads(zlib.decompress(original))))
            with transaction(conn, exclusive=True):
                for source_id, items in by_source.items():
                    for outcome in upsert_many(conn, source_id, None, items):
                        if isinstance(outcome, Exception):
                            raise OpenShelfError(f"a {source_id} record failed: {outcome}")
                        counts[outcome] += 1
            if progress:
                progress(sum(counts.values()))
    except sqlite3.DatabaseError as exc:
        raise OpenShelfError(f"cannot read {path}: {exc}") from exc
    finally:
        old.close()
    return counts
