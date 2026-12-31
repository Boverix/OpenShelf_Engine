import json
import sqlite3
import threading
import unittest
import urllib.error
import urllib.request
import zlib
from unittest import mock

from openshelf import jobs, migrate
from openshelf.errors import OpenShelfError
from openshelf.p2p import jobs as p2p_jobs
from openshelf.p2p import keys, peers, publish, sync, validate
from openshelf.p2p.server import create_server
from openshelf.search import Query, document, search

from .support import EngineCase, works


class Node(EngineCase):
    """A second engine with its own database, key and feed server."""

    def runTest(self):
        pass


class SharingCase(EngineCase):
    def setUp(self):
        super().setUp()
        self.friend = self.node("alice")

    def node(self, name):
        node = Node()
        node.setUp()
        self.addCleanup(node.doCleanups)
        server = create_server(node.config, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        node.url = f"http://127.0.0.1:{server.server_address[1]}"
        node.name = name
        return node

    def befriend(self, node, priority=0, url=None):
        return peers.add(self.conn, node.name, url or node.url, keys.public_key(node.config), priority)

    def run_job(self, node, job_type, peer_id=None):
        job_id = p2p_jobs.create(node.conn, job_type, peer_id)
        return p2p_jobs.run(node.conn, node.config, job_id)

    def publish(self, node):
        job = self.run_job(node, "publish")
        self.assertEqual(job["status"], jobs.COMPLETED, job["message"])
        return job

    def sync(self, peer_id, expect=jobs.COMPLETED):
        job = self.run_job(self, "sync", peer_id)
        self.assertEqual(job["status"], expect, job["message"])
        return job


class SharingTests(SharingCase):
    def test_records_arrive_and_are_searchable_with_updates_and_reports(self):
        self.friend.load("crossref", self.friend.write("w.jsonl", works(25)))
        self.publish(self.friend)
        peer_id = self.befriend(self.friend)
        self.assertEqual(self.sync(peer_id)["imported"], 25)
        self.assertEqual(search(self.conn, Query(text="synthetic study"))["total"], 25)
        self.assertEqual(self.sync(peer_id)["imported"], 0)
        # Only what was fetched first hand is ever published.
        self.publish(self)
        feed = self.config.path("p2p", "dir") / "feed" / "feed.json"
        self.assertEqual(publish.read_feed(feed)["segments"], [])

        changed = works(2)
        changed[0]["title"] = ["A corrected title"]
        self.friend.load("crossref", self.friend.write("v2.jsonl", changed))
        self.publish(self.friend)
        self.assertEqual(self.sync(peer_id)["updated"], 1)

        found = search(self.conn, Query(title="corrected"))["results"][0]
        self.assertEqual(document(self.conn, found["id"])["records"][0]["peer"], "alice")
        self.assertEqual(peers.report(self.conn, found["id"]), 1)
        self.assertEqual(self.count("documents"), 24)
        self.assertEqual(peers.get(self.conn, peer_id)["reports"], 1)
        peers.remove(self.conn, self.config, peer_id)
        self.assertEqual((self.count("documents"), self.count("source_records")), (0, 0))

    def test_private_fields_and_unofficial_sources_are_not_shared(self):
        self.friend.load("custom", self.friend.write("c.jsonl", [{"id": "1", "title": "Operator export"}]))
        record = works(1)[0]
        record["abstract"] = "Publisher text"
        self.friend.load("crossref", self.friend.write("w.jsonl", [record]))
        self.publish(self.friend)
        self.sync(self.befriend(self.friend))
        self.assertEqual([r[0] for r in self.conn.execute("SELECT source_id FROM source_records")], ["crossref"])
        self.assertEqual(self.count("documents", "abstract IS NOT NULL"), 0)

    def test_spam_blocks_the_friend_before_anything_is_stored(self):
        spam = works(70)
        for item in spam[:60]:
            item["title"] = ["Cheap pills at http://spam.example"]
        self.friend.load("crossref", self.friend.write("w.jsonl", spam))
        self.publish(self.friend)
        peer_id = self.befriend(self.friend)
        job = self.sync(peer_id, jobs.FAILED)
        self.assertIn("blocked", job["message"])
        self.assertEqual(self.count("source_records"), 0)
        self.assertEqual(peers.get(self.conn, peer_id)["level"], "blocked")
        self.sync(peer_id, jobs.FAILED)
        peers.unblock(self.conn, peer_id)
        self.assertEqual(peers.get(self.conn, peer_id)["level"], "trusted")

    def test_low_score_quarantines_until_reviewed(self):
        self.friend.load("crossref", self.friend.write("w.jsonl", works(5)))
        self.publish(self.friend)
        peer_id = self.befriend(self.friend)
        self.conn.execute("UPDATE peers SET reports = 1 WHERE id = ?", (peer_id,))
        self.sync(peer_id)
        self.assertEqual(self.count("source_records"), 0)
        held = peers.quarantine(self.conn)
        self.assertEqual(len(held), 5)
        peers.decide(self.conn, held[0]["id"], True)
        peers.decide(self.conn, held[1]["id"], False)
        self.assertEqual(self.count("source_records"), 1)
        self.assertEqual((peers.get(self.conn, peer_id)["accepted"], peers.get(self.conn, peer_id)["rejected"]), (1, 1))

    def test_own_copy_wins_and_doi_poisoning_is_held(self):
        self.load("crossref", self.write("mine.jsonl", works(1)))
        theirs = works(1)
        theirs[0]["title"] = ["Something else entirely"]
        self.friend.load("crossref", self.friend.write("w.jsonl", theirs))
        self.friend.load("openalex", self.friend.write("o.jsonl", [
            {"id": "https://openalex.org/W1", "doi": "10.1234/w0", "title": "Unrelated advertisement"}]))
        self.publish(self.friend)
        self.sync(self.befriend(self.friend))
        self.assertEqual(self.conn.execute("SELECT title FROM documents").fetchone()[0], "Synthetic study number 0")
        self.assertEqual(self.count("source_records"), 1)
        self.assertIn("DOI conflicts", peers.quarantine(self.conn)[0]["reason"])

    def test_two_friends_flagging_removes_a_third_friends_record(self):
        bob, carol = self.node("bob"), self.node("carol")
        self.friend.load("crossref", self.friend.write("w.jsonl", works(3)))
        self.publish(self.friend)
        self.sync(self.befriend(self.friend))
        for node in (bob, carol):
            node.load("crossref", node.write("w.jsonl", works(3)))
            node.conn.execute("INSERT INTO flags (peer_id, source_id, external_id, created_at) "
                              "VALUES (0, 'crossref', '10.1234/w1', 'now')")
            self.publish(node)
        self.sync(self.befriend(bob))
        self.assertEqual(self.count("source_records"), 3)
        self.sync(self.befriend(carol))
        self.assertEqual(self.count("source_records"), 2)

    def test_wrong_key_tampering_and_mirrors(self):
        self.friend.load("crossref", self.friend.write("w.jsonl", works(3)))
        self.publish(self.friend)
        other = self.node("mallory")
        wrong = peers.add(self.conn, "impostor", self.friend.url, keys.public_key(other.config))
        self.assertIn("signature", self.sync(wrong, jobs.FAILED)["message"])
        peers.remove(self.conn, self.config, wrong)

        segment = self.friend.config.path("p2p", "dir") / "feed" / "segments" / publish.segment_name(1)
        original = segment.read_bytes()
        segment.write_bytes(original[:-1] + b"x")
        peer_id = self.befriend(self.friend)
        self.assertIn("checksum", self.sync(peer_id, jobs.FAILED)["message"])
        segment.write_bytes(original)
        self.sync(peer_id)
        # We now re-serve the friend's signed feed; a third node can use it.
        third = self.node("dave")
        mirror = f"{self.node_url()}/mirrors/{keys.fingerprint(keys.public_key(self.friend.config))}"
        third_peer = peers.add(third.conn, "alice", mirror, keys.public_key(self.friend.config))
        job = self.run_job(third, "sync", third_peer)
        self.assertEqual(job["imported"], 3, job["message"])

    def node_url(self):
        server = create_server(self.config, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"


class HardeningTests(SharingCase):
    def test_flag_limit_holds_once_passed(self):
        peer = peers.get(self.conn, self.befriend(self.friend))
        segment = mock.Mock(puts=[], held=[], deletes=[], rejected=0,
                            flags=[("crossref", f"10.1/{i}") for i in range(30)])
        sync._apply(self.conn, self.config, peer, segment, {"errors": 0}, -5)
        self.assertEqual(self.count("flags"), 0)

    def test_mirror_stops_when_a_friend_is_blocked_or_removed(self):
        self.friend.load("crossref", self.friend.write("w.jsonl", works(3)))
        self.publish(self.friend)
        peer_id = self.befriend(self.friend)
        self.sync(peer_id)
        mine = self.node("me")
        mine.config = self.config
        server = create_server(self.config, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        fingerprint = peers.get(self.conn, peer_id)["fingerprint"]
        url = f"http://127.0.0.1:{server.server_address[1]}/mirrors/{fingerprint}/feed.json"

        def served():
            try:
                with urllib.request.urlopen(url, timeout=10) as response:
                    return response.status
            except urllib.error.HTTPError as exc:
                exc.close()
                return exc.code

        self.assertEqual(served(), 200)
        peers.block(self.conn, peer_id)
        self.assertEqual(served(), 404)
        peers.unblock(self.conn, peer_id)
        self.assertEqual(served(), 200)
        peers.remove(self.conn, self.config, peer_id)
        self.assertEqual(served(), 404)
        self.assertFalse((self.config.path("p2p", "dir") / "feed" / "mirrors" / fingerprint).exists())

    def test_a_record_withdrawn_at_the_source_is_withdrawn_from_friends(self):
        def harvest(name, header, body=""):
            record = f"<harvest><record><header{header}><identifier>oai:arXiv.org:2101.00001</identifier></header>{body}</record></harvest>"
            self.friend.load("arxiv", self.friend.write(name, [record]))
            self.publish(self.friend)

        harvest("a.xml", "", "<metadata><arXiv><id>2101.00001</id><title>Short lived</title></arXiv></metadata>")
        peer_id = self.befriend(self.friend)
        self.sync(peer_id)
        self.assertEqual(self.count("documents"), 1)
        harvest("b.xml", ' status="deleted"')
        self.assertEqual(self.friend.count("documents"), 0)
        self.sync(peer_id)
        self.assertEqual(self.count("documents"), 0)

    def test_one_common_word_does_not_make_titles_related(self):
        self.assertFalse(sync._related("Synthetic study number 0", "Miracle pills: the study nobody wants"))
        self.assertFalse(sync._related("The theory of graphs", "The best casino"))
        self.assertFalse(sync._related("A long study of graph theory", "Study"))
        self.assertTrue(sync._related("Deep learning", "Deep learning: a review"))
        self.assertTrue(sync._related("Nature", "Nature"))


class ValidationTests(unittest.TestCase):
    def test_malformed_feeds_are_refused(self):
        for raw in (b"", b"[]", b"[" * 100000, b'{"manifest": 1, "signature": ""}',
                    b'{"manifest": "[]", "signature": ""}'):
            with self.assertRaises(OpenShelfError, msg=raw[:40]):
                publish.read_feed(raw)

    def test_manifest_values_are_checked(self):
        for manifest in ({"version": 9, "changes_until": 0, "segments": []},
                         {"version": 1, "changes_until": "x", "segments": []},
                         {"version": 1, "changes_until": 0, "segments": [{"number": 2}]}):
            raw = json.dumps({"manifest": json.dumps(manifest), "signature": ""}).encode()
            with self.assertRaises(OpenShelfError, msg=manifest):
                publish.read_feed(raw)

    def test_hostile_fields_are_refused_or_dropped(self):
        good = {"title": "T", "links": [{"url": "https://evil.example/x", "access": "free"}]}
        self.assertEqual(validate.record("openlibrary", "OL1W", good).links, [])
        for bad in ({"title": ""}, {"title": "a\x00b"}, {"title": "T", "year": 9999},
                    {"title": "T", "identifiers": [["doi", "nope"]]}, {"title": "T", "authors": "x"}):
            with self.assertRaises(validate.Rejected, msg=bad):
                validate.record("crossref", "x", bad)
        with self.assertRaises(validate.Rejected):
            validate.key({"source": "zlibrary", "id": "1"})
        with self.assertRaises(validate.Rejected):
            validate.record("crossref", "x", {"title": "Best casino"}, "casino")
        with self.assertRaises(OpenShelfError):
            keys.decode("AAAA")


class SqliteMigrationTests(EngineCase):
    def test_old_database_is_copied_and_repeatable(self):
        path = self.dir / "old.db"
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE source_records (id INTEGER, source_id, external_id, original, normalized)")
        normalized = {"external_id": "10.1234/a", "title": "Old record", "authors": [{"name": "A B", "orcid": ""}],
                      "alt_titles": [], "year": 1999, "language": None, "abstract": None, "publisher": None,
                      "journal": None, "edition": None, "doc_type": None, "identifiers": [["doi", "10.1234/a"]],
                      "files": [], "location": None}
        old.execute("INSERT INTO source_records VALUES (1, 'crossref', '10.1234/a', ?, ?)",
                    (zlib.compress(b"{}"), json.dumps(normalized)))
        old.commit()
        old.close()
        self.assertEqual(migrate.import_sqlite(self.conn, path)["imported"], 1)
        self.assertEqual(migrate.import_sqlite(self.conn, path)["skipped"], 1)
        self.assertEqual(search(self.conn, Query(author="a b"))["total"], 1)


if __name__ == "__main__":
    unittest.main()
