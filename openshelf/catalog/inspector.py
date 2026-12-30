"""Register local dataset files, sample them, and verify their checksums."""

import hashlib
from pathlib import Path

from ..adapters import get_adapter
from ..errors import OpenShelfError
from ..importers import FatalImportError, RecordError, detect_format, open_reader
from ..models import Deleted
from . import registry


def file_sha256(path, progress=None):
    digest = hashlib.sha256()
    total, done = Path(path).stat().st_size, 0
    with open(path, "rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
            done += len(block)
            if progress:
                progress(done, total)
    return digest.hexdigest()


def inspect_file(config, source_id, path, fmt=None, sample=20):
    """Parse the first records with the source's adapter, changing nothing."""
    adapter = get_adapter(source_id)
    reader = open_reader(path, fmt, config.get("imports", "max_record_mb") * 1024 * 1024, adapter.record_tags)
    result = {"format": reader.format, "size_bytes": reader.total_bytes, "sampled": 0,
              "usable": 0, "skipped": 0, "errors": [], "titles": []}
    try:
        for item in reader:
            result["sampled"] += 1
            if isinstance(item, RecordError):
                result["errors"].append(f"{item.category}: {item.description}")
            else:
                try:
                    record = adapter.normalize(item)
                except Exception as exc:
                    result["errors"].append(f"{type(exc).__name__}: {exc}")
                else:
                    if record is None or isinstance(record, Deleted):
                        result["skipped"] += 1
                    else:
                        result["usable"] += 1
                        result["titles"].append(record.title)
            if result["sampled"] >= sample:
                break
    except FatalImportError as exc:
        result["errors"].append(str(exc))
    return result


def register_file(conn, config, source_id, path, name=None, version="", fmt=None,
                  expected_sha256=None, progress=None,
                  fetched=False):
    """Add a local file to the inventory and record its checksum."""
    path = Path(path).resolve()
    get_adapter(source_id)
    if not path.is_file():
        raise OpenShelfError(f"not a file: {path}")
    fmt = fmt or detect_format(path)[0]
    name = name or path.name
    checksum = file_sha256(path, progress)
    if expected_sha256 and checksum != expected_sha256.lower():
        raise OpenShelfError(f"checksum mismatch: file is {checksum}")
    existing = conn.execute(
        "SELECT * FROM datasets WHERE source_id = ? AND name = ? AND version = ?",
        (source_id, name, version)).fetchone()
    fields = {"path": str(path), "format": fmt, "size_bytes": path.stat().st_size, "sha256": checksum}
    if expected_sha256:
        fields["expected_sha256"] = expected_sha256.lower()
    if not existing or existing["sha256"] != checksum:
        fields["status"] = registry.VERIFIED if expected_sha256 else registry.DOWNLOADED
        fields["record_count"] = None
        fields["fetched"] = int(fetched)
    elif fetched:
        fields["fetched"] = 1
    if existing and existing["format"] != fmt:
        # Record positions depend on the parser, so the old checkpoint is void.
        conn.execute("DELETE FROM checkpoints WHERE dataset_id = ?", (existing["id"],))
    return registry.save_dataset(conn, source_id, name, version, **fields)


def verify(conn, dataset, progress=None):
    """Re-hash a dataset file. Returns (ok, message)."""
    if not dataset["path"] or not Path(dataset["path"]).is_file():
        registry.set_dataset(conn, dataset["id"], status=registry.UNAVAILABLE)
        return False, "file is missing"
    checksum = file_sha256(dataset["path"], progress)
    if checksum != dataset["sha256"]:
        return False, "file changed since it was registered; register it again"
    if dataset["status"] in (registry.DOWNLOADED, registry.INSPECTED, registry.UNAVAILABLE):
        registry.set_dataset(conn, dataset["id"], status=registry.VERIFIED)
    return True, f"sha256 {checksum}"
