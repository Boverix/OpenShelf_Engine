"""Friends, their reputation, quarantine and spam reports."""

import json
import shutil
from urllib.parse import urlsplit

from ..database import now, transaction
from ..errors import NotFoundError, OpenShelfError
from ..metadata.store import delete_record, upsert
from . import keys, validate

# score = (accepted + 500) / (accepted + 500 + 10 * (rejected + 25 * reports))
# A new friend drops to review at 1 report or 6 bad records, and is blocked at
# 2 reports or 34 bad records. Every accepted record earns a little slack.
TRUSTED, REVIEW = 0.9, 0.6
ME = 0  # flags.peer_id of this node's own reports


def score(accepted, rejected, reports):
    good = accepted + 500
    return good / (good + 10 * (rejected + 25 * reports))


def level(peer):
    """'trusted' imports, 'review' quarantines everything, 'blocked' is not synced."""
    if peer["blocked"]:
        return "blocked"
    value = score(peer["accepted"], peer["rejected"], peer["reports"])
    return "trusted" if value >= TRUSTED else "review" if value >= REVIEW else "blocked"


def _describe(row):
    peer = dict(row)
    peer["score"] = round(score(peer["accepted"], peer["rejected"], peer["reports"]), 2)
    peer["level"] = level(peer)
    peer["fingerprint"] = keys.fingerprint(peer["public_key"])
    return peer


def listing(conn):
    rows = conn.execute(
        "SELECT p.*, (SELECT COUNT(*) FROM source_records r WHERE r.origin = p.id) AS records, "
        "(SELECT COUNT(*) FROM quarantine q WHERE q.peer_id = p.id) AS held FROM peers p ORDER BY p.name")
    return [_describe(r) for r in rows.fetchall()]


def get(conn, name_or_id):
    column = "id" if isinstance(name_or_id, int) else "name"
    row = conn.execute(f"SELECT * FROM peers WHERE {column} = ?", (name_or_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"no such friend: {name_or_id}")
    return _describe(row)


def add(conn, name, url, public_key, priority=0):
    """Trust a friend's key. The key must reach you by a channel you trust."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.query or parts.fragment:
        raise OpenShelfError("the feed address must be a plain http or https URL")
    if not name or not name.isprintable() or len(name) > 40:
        raise OpenShelfError("bad name")
    keys.decode(public_key)
    with transaction(conn):
        if conn.execute("SELECT 1 FROM peers WHERE name = ? OR public_key = ?", (name, public_key)).fetchone():
            raise OpenShelfError("a friend with that name or key already exists")
        return conn.execute(
            "INSERT INTO peers (name, url, public_key, priority, created_at) VALUES (?,?,?,?,?) RETURNING id",
            (name, url.rstrip("/"), public_key, priority, now())).fetchone()[0]


def block(conn, peer_id):
    with transaction(conn):
        conn.execute("UPDATE peers SET blocked = 1 WHERE id = ?", (get(conn, peer_id)["id"],))


def unblock(conn, peer_id):
    """A fresh start: lifts the block and clears the counts against the friend."""
    with transaction(conn):
        conn.execute("UPDATE peers SET blocked = 0, rejected = 0, reports = 0 WHERE id = ?",
                     (get(conn, peer_id)["id"],))


def remove(conn, config, peer_id):
    """Forget a friend together with every record they supplied and their mirrored feed."""
    peer = get(conn, peer_id)
    peer_id = peer["id"]
    with transaction(conn, exclusive=True):
        for row in conn.execute("SELECT id FROM source_records WHERE origin = ?", (peer_id,)).fetchall():
            delete_record(conn, row[0])
        conn.execute("DELETE FROM flags WHERE peer_id = ?", (peer_id,))
        conn.execute("DELETE FROM peers WHERE id = ?", (peer_id,))
    shutil.rmtree(config.path("p2p", "dir") / "feed" / "mirrors" / peer["fingerprint"], ignore_errors=True)


def mirrored(conn, fingerprint):
    """True when the friend with this key is still known and not blocked."""
    return any(p["fingerprint"] == fingerprint and p["level"] != "blocked" for p in listing(conn))


def report(conn, document_id):
    """Mark what friends supplied for a document as spam. Returns the number removed."""
    with transaction(conn, exclusive=True):
        rows = conn.execute(
            "SELECT id, source_id, external_id, origin FROM source_records "
            "WHERE document_id = ? AND origin IS NOT NULL", (document_id,)).fetchall()
        if not rows:
            raise OpenShelfError("nothing in this document came from a friend")
        for row in rows:
            conn.execute("INSERT INTO flags (peer_id, source_id, external_id, created_at) VALUES (?,?,?,?) "
                         "ON CONFLICT DO NOTHING", (ME, row["source_id"], row["external_id"], now()))
            conn.execute("UPDATE peers SET reports = reports + 1 WHERE id = ?", (row["origin"],))
            delete_record(conn, row["id"])
    return len(rows)


def flagged(conn, config, source_id, external_id):
    """True when this node, or enough friends, reported the record."""
    mine, friends = conn.execute(
        "SELECT COUNT(*) FILTER (WHERE peer_id = 0), COUNT(*) FILTER (WHERE peer_id <> 0) "
        "FROM flags WHERE source_id = ? AND external_id = ?", (source_id, external_id)).fetchone()
    return bool(mine) or friends >= config.get("p2p", "flag_quorum")


def quarantine(conn, limit=100):
    rows = conn.execute(
        "SELECT q.id, p.name AS peer, q.source_id, q.external_id, q.record, q.reason, q.created_at "
        "FROM quarantine q JOIN peers p ON p.id = q.peer_id ORDER BY q.id LIMIT ?", (limit,))
    return [{**dict(r), "record": json.loads(r["record"])} for r in rows.fetchall()]


def decide(conn, quarantine_id, accept):
    with transaction(conn, exclusive=True):
        row = conn.execute("DELETE FROM quarantine WHERE id = ? RETURNING *", (quarantine_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"nothing held under {quarantine_id}")
        if accept:
            data = json.loads(row["record"])
            item = validate.record(row["source_id"], row["external_id"], data)
            existing = conn.execute(
                "SELECT origin FROM source_records WHERE source_id = ? AND external_id = ?",
                (row["source_id"], row["external_id"])).fetchone()
            if not existing or existing["origin"] is not None:
                upsert(conn, row["source_id"], None, item, data, origin=row["peer_id"])
        column = "accepted" if accept else "rejected"
        conn.execute(f"UPDATE peers SET {column} = {column} + 1 WHERE id = ?", (row["peer_id"],))
