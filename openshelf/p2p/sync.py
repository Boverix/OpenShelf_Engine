"""Pulls a friend's feed and applies it, a signed segment at a time."""

import gzip
import hashlib
import io
import json
import urllib.error
import urllib.request

from .. import resources
from ..database import now, transaction
from ..errors import OpenShelfError
from ..metadata import normalize
from ..metadata.store import delete_record, upsert_many
from . import (MAX_FEED_BYTES, MAX_SEGMENT_BYTES, MAX_SEGMENT_PLAIN, MAX_SEGMENT_RECORDS, keys, peers,
               publish, validate)

PROBATION_QUOTA = 10000
MAX_FLAGS = 1000          # per friend per sync
MAX_HELD = 10000          # quarantined records per friend


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def download(url, limit):
    # Friends are reached directly (usually over a VPN), never through a proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent": "OpenShelf"}), timeout=60) as response:
            data = response.read(limit + 1)
    except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
        raise OpenShelfError(f"cannot reach {url}: {getattr(exc, 'reason', exc)}") from exc
    if len(data) > limit:
        raise OpenShelfError(f"{url} is larger than allowed")
    return data


def _operations(data):
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as handle:
        plain = handle.read(MAX_SEGMENT_PLAIN + 1)
    if len(plain) > MAX_SEGMENT_PLAIN:
        raise OpenShelfError("segment expands beyond the limit")
    lines = plain.splitlines()
    if len(lines) > MAX_SEGMENT_RECORDS:
        raise OpenShelfError("segment has too many records")
    operations = []
    for line in lines:
        try:
            operations.append(json.loads(line))
        except (ValueError, RecursionError):
            operations.append(None)
    return operations


STOPWORDS = frozenset("a an and the of on in to for with from by at as is its "
                      "de la le les des du der die das und el los il".split())


def _related(a, b):
    """Most significant words of the shorter title appear in the other one."""
    first, second = (set(normalize.key(t).split()) for t in (a, b))
    first, second = first - STOPWORDS or first, second - STOPWORDS or second
    shared = len(first & second)
    return (shared >= 0.6 * min(len(first), len(second))
            and shared >= min(2, max(len(first), len(second))))


def _conflicts_with_own(conn, item):
    """A DOI we know first hand, under an unrelated title, suggests poisoning."""
    for scheme, value in item.identifiers:
        if scheme != "doi":
            continue
        rows = conn.execute(
            "SELECT d.title FROM identifiers i JOIN source_records r ON r.id = i.source_record_id "
            "JOIN documents d ON d.id = i.document_id WHERE i.scheme = 'doi' AND i.value = ? "
            "AND r.origin IS NULL LIMIT 5", (value,)).fetchall()
        if rows and not any(_related(item.title, r[0]) for r in rows):
            return True
    return False


class _Segment:
    """Judges a whole segment before anything from it is stored."""

    def __init__(self, conn, config, operations):
        self.puts, self.deletes, self.flags, self.held = [], [], [], []
        self.rejected = 0
        words = config.get("p2p", "blocked_words")
        for operation in operations:
            try:
                name = validate.key(operation)
                kind = operation.get("op")
                if kind == "del":
                    self.deletes.append(name)
                elif kind == "flag":
                    self.flags.append(name)
                elif kind == "put":
                    if peers.flagged(conn, config, *name):
                        raise validate.Rejected("reported as spam")
                    item = validate.record(*name, operation.get("record"), words)
                    (self.held if _conflicts_with_own(conn, item) else self.puts).append((name, item))
                else:
                    raise validate.Rejected("unknown operation")
            except validate.Rejected:
                self.rejected += 1
        flood = validate.flood_keys(self.puts)
        self.rejected += len(flood)
        self.puts = [(n, i) for n, i in self.puts if n not in flood]


def _hold(conn, peer, name, item, reason):
    if conn.execute("SELECT COUNT(*) FROM quarantine WHERE peer_id = ?", (peer["id"],)).fetchone()[0] >= MAX_HELD:
        return
    data = item.as_dict()
    del data["external_id"]
    conn.execute(
        "INSERT INTO quarantine (peer_id, source_id, external_id, record, reason, created_at) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT (peer_id, source_id, external_id) "
        "DO UPDATE SET record = excluded.record, reason = excluded.reason",
        (peer["id"], *name, json.dumps(data, ensure_ascii=False), reason, now()))


def _apply(conn, config, peer, segment, counts, flags_left):
    """Store one judged segment. The caller holds the exclusive transaction."""
    peer = peers.get(conn, peer["id"])
    # Judge with this segment's rejections already counted, so a flood of junk
    # blocks the friend before any of it is stored.
    standing = peers.level({**peer, "rejected": peer["rejected"] + segment.rejected,
                            "accepted": peer["accepted"] + len(segment.puts)})
    accepted, wanted = 0, {}
    for name, item in segment.puts:
        existing = conn.execute(
            "SELECT r.id, r.origin, p.priority FROM source_records r LEFT JOIN peers p ON p.id = r.origin "
            "WHERE r.source_id = ? AND r.external_id = ?", name).fetchone()
        withdrawn = not existing and conn.execute(
            "SELECT 1 FROM tombstones WHERE source_id = ? AND external_id = ?", name).fetchone()
        if withdrawn or existing and (existing["origin"] is None or
                         (existing["origin"] != peer["id"] and existing["priority"] >= peer["priority"])):
            counts["skipped"] += 1  # our own copy, or a preferred friend's, stays
        elif standing == "trusted":
            wanted.setdefault(name[0], []).append((item, item.as_dict()))
        elif standing == "review":
            _hold(conn, peer, name, item, "friend's score is low")
    for source_id, items in wanted.items():
        for outcome in upsert_many(conn, source_id, None, items, origin=peer["id"]):
            if isinstance(outcome, Exception):
                segment.rejected += 1
            else:
                counts[outcome] += 1
                accepted += outcome != "skipped"
    if standing != "blocked":
        for name, item in segment.held:
            _hold(conn, peer, name, item, "DOI conflicts with your own record")
        for name in segment.deletes:  # only what this friend supplied
            row = conn.execute("SELECT id FROM source_records WHERE source_id = ? AND external_id = ? "
                               "AND origin = ?", (*name, peer["id"])).fetchone()
            if row:
                delete_record(conn, row[0])
    if standing == "trusted":
        for name in segment.flags[:max(flags_left, 0)]:
            conn.execute("INSERT INTO flags (peer_id, source_id, external_id, created_at) VALUES (?,?,?,?) "
                         "ON CONFLICT DO NOTHING", (peer["id"], *name, now()))
            if peers.flagged(conn, config, *name):
                row = conn.execute("SELECT id, origin FROM source_records WHERE source_id = ? "
                                   "AND external_id = ? AND origin IS NOT NULL", name).fetchone()
                if row:
                    conn.execute("UPDATE peers SET rejected = rejected + 1 WHERE id = ?", (row["origin"],))
                    delete_record(conn, row["id"])
    counts["errors"] += segment.rejected
    conn.execute("UPDATE peers SET accepted = accepted + ?, rejected = rejected + ?, blocked = ? WHERE id = ?",
                 (accepted, segment.rejected, int(standing == "blocked"), peer["id"]))
    return standing


def sync(conn, config, peer_id, progress=None, should_stop=None):
    """Return (counts, message). Resumes after the last segment applied."""
    peer = peers.get(conn, peer_id)
    if peer["level"] == "blocked":
        raise OpenShelfError(f"{peer['name']} is blocked; 'openshelf peer unblock' to try again")
    raw = download(peer["url"] + "/feed.json", MAX_FEED_BYTES)
    manifest = publish.read_feed(raw, peer["public_key"])
    segments = manifest["segments"]
    if len(segments) < peer["last_number"]:
        raise OpenShelfError("the friend's feed went backwards; remove and add them again if they rebuilt it")

    limit = config.get("p2p", "max_records_per_sync")
    if peer["accepted"] < config.get("p2p", "probation_records"):
        limit = min(limit, PROBATION_QUOTA)
    counts = dict.fromkeys(("imported", "updated", "skipped", "errors"), 0)
    mirror = config.path("p2p", "dir") / "feed" / "mirrors" / keys.fingerprint(peer["public_key"])
    seen = flags_used = 0
    pending = segments[peer["last_number"]:]
    message = "up to date"
    for index, entry in enumerate(pending):
        if seen >= limit:
            message = f"quota reached; {len(pending) - index} segments left for the next sync"
            break
        if should_stop and should_stop():
            return counts, None
        resources.require_import_capacity(config, conn)
        if not 0 < entry["bytes"] <= MAX_SEGMENT_BYTES:
            raise OpenShelfError("segment size is out of bounds")
        name = publish.segment_name(entry["number"])
        data = download(f"{peer['url']}/segments/{name}", entry["bytes"])
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise OpenShelfError(f"segment {entry['number']} does not match its signed checksum")
        operations = _operations(data)
        seen += len(operations)
        with transaction(conn, exclusive=True):
            segment = _Segment(conn, config, operations)
            standing = _apply(conn, config, peer, segment, counts, MAX_FLAGS - flags_used)
            flags_used += len(segment.flags)
            if standing != "blocked":
                conn.execute("UPDATE peers SET last_number = ? WHERE id = ?", (entry["number"], peer["id"]))
        if standing == "blocked":
            raise OpenShelfError(f"{peer['name']} sent too much spam or invalid data and is now blocked")
        if config.get("p2p", "mirror"):
            (mirror / "segments").mkdir(parents=True, exist_ok=True)
            (mirror / "segments" / name).write_bytes(data)
        if progress:
            progress(index + 1, len(pending), counts)
    else:
        if config.get("p2p", "mirror") and all(
                (mirror / "segments" / publish.segment_name(s["number"])).exists() for s in segments):
            mirror.mkdir(parents=True, exist_ok=True)
            (mirror / "feed.json").write_bytes(raw)
    with transaction(conn):
        conn.execute("UPDATE peers SET last_sync = ? WHERE id = ?", (now(), peer["id"]))
    return counts, message
