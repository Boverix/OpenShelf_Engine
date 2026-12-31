"""Writes this node's feed: signed, append-only segments of its own records."""

import base64
import gzip
import hashlib
import json

from ..database import transaction
from ..errors import OpenShelfError
from . import MAX_SEGMENT_PLAIN, MAX_SEGMENT_RECORDS, SHARE_ABSTRACTS, SHAREABLE, keys


def shared_record(source_id, normalized):
    """What leaves this node: bibliographic fields only."""
    record = json.loads(normalized)
    for name in ("files", "location", "external_id"):
        record.pop(name, None)
    links = record.pop("links", None)
    if links and source_id == "openlibrary":
        record["links"] = links
    if source_id not in SHARE_ABSTRACTS:
        record.pop("abstract", None)
    return {k: v for k, v in record.items() if v not in (None, [], "")}


def read_feed(path, public=None):
    """Return the manifest of a feed.json, verifying it against a key if given."""
    try:
        outer = json.loads(path if isinstance(path, bytes) else path.read_bytes())
        text = outer["manifest"].encode()
        signature = base64.b64decode(outer["signature"])
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise OpenShelfError("not a feed") from exc
    if public is not None and not keys.verify(public, text, signature):
        raise OpenShelfError("feed signature does not match the friend's key")
    try:
        manifest = json.loads(text)
        segments = manifest["segments"]
        valid = manifest["version"] == 1 and isinstance(manifest["changes_until"], int) and all(
            segment["number"] == number and isinstance(segment["bytes"], int)
            and isinstance(segment["sha256"], str)
            for number, segment in enumerate(segments, 1))
        if not valid:
            raise ValueError("unexpected manifest values")
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise OpenShelfError("malformed feed manifest") from exc
    return manifest


def segment_name(number):
    return f"{number:06d}.jsonl.gz"


def _changes(conn, since, until):
    """Every change in (since, until] as feed operations."""
    marks = ",".join("?" * len(SHAREABLE))
    last = since
    while True:  # in pages, so memory stays flat however large the first publish is
        rows = conn.execute(
            f"SELECT changed, source_id, external_id, normalized FROM source_records WHERE origin IS NULL "
            f"AND changed > ? AND changed <= ? AND source_id IN ({marks}) ORDER BY changed LIMIT 2000",
            (last, until, *SHAREABLE)).fetchall()
        if not rows:
            break
        last = rows[-1]["changed"]
        for row in rows:
            yield {"op": "put", "source": row["source_id"], "id": row["external_id"],
                   "record": shared_record(row["source_id"], row["normalized"])}
    # A withdrawn record that was fetched again is a put, not a delete.
    for row in conn.execute(
            f"SELECT source_id, external_id FROM tombstones t WHERE changed > ? AND changed <= ? "
            f"AND source_id IN ({marks}) AND NOT EXISTS (SELECT 1 FROM source_records r WHERE "
            f"r.source_id = t.source_id AND r.external_id = t.external_id AND r.origin IS NULL)",
            (since, until, *SHAREABLE)).fetchall():
        yield {"op": "del", "source": row["source_id"], "id": row["external_id"]}
    for row in conn.execute(
            "SELECT source_id, external_id FROM flags WHERE peer_id = 0 AND changed > ? AND changed <= ?",
            (since, until)).fetchall():
        yield {"op": "flag", "source": row["source_id"], "id": row["external_id"]}


def publish(conn, config, tick=None):
    """Append everything changed since the last publish. Returns (operations, segments)."""
    directory = config.path("p2p", "dir") / "feed"
    (directory / "segments").mkdir(parents=True, exist_ok=True)
    public = keys.public_key(config)
    feed = directory / "feed.json"
    manifest = read_feed(feed, public) if feed.exists() else {"version": 1, "changes_until": 0, "segments": []}
    since = manifest["changes_until"]
    with transaction(conn, exclusive=True):  # no writer is halfway through a batch
        until = conn.execute("SELECT nextval('record_changes')").fetchone()[0]
    if until <= since:
        raise OpenShelfError("this database is older than the published feed; see OPERATIONS.md")

    total, added, lines, size = 0, 0, [], 0

    def flush():
        nonlocal lines, size, added
        number = len(manifest["segments"]) + 1
        data = gzip.compress("".join(lines).encode(), 6, mtime=0)
        partial = directory / "segments" / (segment_name(number) + ".partial")
        partial.write_bytes(data)
        partial.replace(directory / "segments" / segment_name(number))
        manifest["segments"].append({"number": number, "bytes": len(data), "records": len(lines),
                                     "sha256": hashlib.sha256(data).hexdigest()})
        lines, size, added = [], 0, added + 1

    for operation in _changes(conn, since, until):
        line = json.dumps(operation, ensure_ascii=False, separators=(",", ":")) + "\n"
        lines.append(line)
        total += 1
        size += len(line.encode())
        if len(lines) >= MAX_SEGMENT_RECORDS or size >= MAX_SEGMENT_PLAIN // 4:
            flush()
            if tick:
                tick(total)
    if lines:
        flush()
    manifest["changes_until"] = until
    text = json.dumps(manifest, separators=(",", ":"))
    partial = directory / "feed.json.partial"
    partial.write_text(json.dumps({"manifest": text, "signature": base64.b64encode(
        keys.sign(config, text.encode())).decode()}))
    partial.replace(feed)  # manifest and signature change together
    return total, added
