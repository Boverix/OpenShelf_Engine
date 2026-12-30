import contextlib
import hashlib
import io
import json
import unittest
import zlib

from openshelf.catalog.torrent_manifests import import_manifest
from openshelf.catalog.torrents import upsert_many
from openshelf.database import transaction
from openshelf.errors import OpenShelfError
from openshelf.metadata import deduplicate
from openshelf.cli import main

from .support import EngineCase


def bencode(value):
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(bencode(item) for item in value) + b"e"
    if isinstance(value, dict):
        return b"d" + b"".join(bencode(k) + bencode(value[k]) for k in sorted(value)) + b"e"
    raise TypeError(type(value))


class TorrentManifestTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.md5 = "0123456789abcdef0123456789abcdef"
        self.info = {
            b"length": 4096,
            b"name": (self.md5 + ".epub").encode(),
            b"piece length": 16384,
            b"pieces": b"x" * 20,
        }
        self.manifest = bencode({b"announce": b"https://tracker.invalid/announce", b"info": self.info})
        self.btih = hashlib.sha1(bencode(self.info)).hexdigest()
        self.path = self.dir / "sample.torrent"
        self.path.write_bytes(self.manifest)
        with transaction(self.conn):
            self.assertEqual(upsert_many(self.conn, "annas-archive", None, [{
                "display_name": "Manifest test release",
                "btih": self.btih,
                "magnet_link": f"magnet:?xt=urn:btih:{self.btih}",
            }]), ["imported"])

    def test_import_verifies_infohash_and_builds_md5_candidate_links(self):
        self.load("libgen", self.write("libgen.jsonl", [{
            "id": "lg-1", "title": "Example e-book", "author": "A. Author",
            "md5": self.md5, "extension": "epub", "filesize": 4096,
        }]))
        result = import_manifest(self.conn, self.path, self.btih)
        self.assertEqual(result["status"], "imported")
        self.assertEqual((result["files"], result["candidate_links"]), (1, 1))
        file = self.conn.execute("SELECT * FROM torrent_files").fetchone()
        self.assertEqual(file["md5_candidate"], self.md5)
        self.assertEqual(file["size_bytes"], 4096)
        link = self.conn.execute("SELECT * FROM document_torrent_links").fetchone()
        self.assertEqual(link["match_method"], "md5_filename_candidate")
        self.assertEqual(link["verification"], "unverified")
        self.assertIsNone(link["confidence"])
        cached = self.conn.execute("SELECT * FROM torrent_manifests").fetchone()
        self.assertEqual(cached["sha256"], hashlib.sha256(self.manifest).hexdigest())
        self.assertEqual(zlib.decompress(bytes(cached["original"])), self.manifest)
        self.assertTrue(cached["infohash_verified"])

    def test_multi_file_manifest_paths_are_indexed(self):
        info = {
            b"name": b"collection",
            b"piece length": 16384,
            b"pieces": b"y" * 20,
            b"files": [{
                b"length": 2048,
                b"path": [b"books", (self.md5 + ".pdf").encode()],
            }],
        }
        btih = hashlib.sha1(bencode(info)).hexdigest()
        with transaction(self.conn):
            self.assertEqual(upsert_many(self.conn, "annas-archive", None, [{
                "display_name": "Multi-file test release", "btih": btih,
                "magnet_link": f"magnet:?xt=urn:btih:{btih}",
            }]), ["imported"])
        path = self.dir / "multi.torrent"
        path.write_bytes(bencode({b"info": info}))
        result = import_manifest(self.conn, path)
        self.assertEqual(result["files"], 1)
        file = self.conn.execute("SELECT path, md5_candidate FROM torrent_files WHERE torrent_release_id = "
                                 "(SELECT id FROM torrent_releases WHERE btih = ?)", (btih,)).fetchone()
        self.assertEqual(file["path"], "collection/books/" + self.md5 + ".pdf")
        self.assertEqual(file["md5_candidate"], self.md5)

    def test_document_merge_preserves_torrent_links_and_verification(self):
        self.load("custom", self.write("doc-a.jsonl", [{"id": "doc-a", "title": "First distinct title"}]))
        self.load("custom", self.write("doc-b.jsonl", [{"id": "doc-b", "title": "Second distinct title"}]))
        documents = [row["id"] for row in self.conn.execute(
            "SELECT id FROM documents ORDER BY id").fetchall()]
        import_manifest(self.conn, self.path)
        file_id = self.conn.execute("SELECT id FROM torrent_files").fetchone()["id"]
        keep, gone = documents
        with transaction(self.conn):
            self.conn.execute(
                "INSERT INTO document_torrent_links (document_id, torrent_file_id, match_method, "
                "verification, created_at) VALUES (?,?,?, ?,?)",
                (keep, file_id, "manual_candidate", "unverified", "2026-01-01"),
            )
            self.conn.execute(
                "INSERT INTO document_torrent_links (document_id, torrent_file_id, match_method, "
                "verification, created_at) VALUES (?,?,?, ?,?)",
                (gone, file_id, "manual_verified", "verified", "2026-01-02"),
            )
            candidate = self.conn.execute(
                "INSERT INTO duplicate_candidates (document_a, document_b, reason, created_at) "
                "VALUES (?,?,?,?) RETURNING id", (keep, gone, "test merge", "2026-01-03")
            ).fetchone()["id"]
        deduplicate.merge(self.conn, candidate)
        links = self.conn.execute(
            "SELECT document_id, verification, match_method FROM document_torrent_links"
        ).fetchall()
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["document_id"], keep)
        self.assertEqual(links[0]["verification"], "verified")
        self.assertEqual(links[0]["match_method"], "manual_verified")

    def test_manifest_refresh_preserves_verified_file_links(self):
        self.load("libgen", self.write("verified-libgen.jsonl", [{
            "id": "verified-lg-1", "title": "Verified link book", "md5": self.md5,
            "extension": "epub",
        }]))
        import_manifest(self.conn, self.path)
        before = self.conn.execute("SELECT torrent_file_id FROM document_torrent_links").fetchone()
        self.conn.execute("UPDATE document_torrent_links SET verification = 'verified'")
        revised = self.dir / "revised.torrent"
        revised.write_bytes(bencode({
            b"announce": b"https://different-tracker.invalid/announce",
            b"info": self.info,
        }))
        result = import_manifest(self.conn, revised)
        after = self.conn.execute("SELECT torrent_file_id, verification FROM document_torrent_links").fetchone()
        self.assertEqual(result["status"], "imported")
        self.assertEqual(after["torrent_file_id"], before["torrent_file_id"])
        self.assertEqual(after["verification"], "verified")

    def test_metadata_import_after_manifest_refreshes_candidate_links(self):
        result = import_manifest(self.conn, self.path)
        self.assertEqual(result["candidate_links"], 0)
        self.load("libgen", self.write("later-libgen.jsonl", [{
            "id": "later-lg-1", "title": "Imported after manifest",
            "md5": self.md5, "extension": "epub",
        }]))
        link = self.conn.execute("SELECT * FROM document_torrent_links").fetchone()
        self.assertIsNotNone(link)
        self.assertEqual(link["verification"], "unverified")
        self.assertEqual(link["match_method"], "md5_filename_candidate")

    def test_reimport_is_idempotent(self):
        self.assertEqual(import_manifest(self.conn, self.path)["status"], "imported")
        self.assertEqual(import_manifest(self.conn, self.path)["status"], "unchanged")
        self.assertEqual(self.count("torrent_files"), 1)

    def test_wrong_infohash_is_rejected(self):
        with self.assertRaisesRegex(OpenShelfError, "does not match"):
            import_manifest(self.conn, self.path, "0" * 40)

    def test_unknown_release_is_rejected(self):
        other = self.dir / "other.torrent"
        info = {**self.info, b"name": b"other.epub"}
        other.write_bytes(bencode({b"info": info}))
        with self.assertRaisesRegex(OpenShelfError, "no registered torrent release"):
            import_manifest(self.conn, other)

    def test_v2_only_and_malformed_manifests_are_rejected(self):
        v2 = self.dir / "v2.torrent"
        v2.write_bytes(bencode({b"info": {b"meta version": 2, b"name": b"v2"}}))
        with self.assertRaisesRegex(OpenShelfError, "v1 or hybrid"):
            import_manifest(self.conn, v2)
        malformed = self.dir / "bad.torrent"
        malformed.write_bytes(b"d4:info")
        with self.assertRaisesRegex(OpenShelfError, "invalid torrent manifest"):
            import_manifest(self.conn, malformed)

    def test_cli_import_and_search(self):
        self.load("libgen", self.write("cli-libgen.jsonl", [{
            "id": "cli-lg-1", "title": "CLI indexed book", "md5": self.md5, "extension": "epub",
        }]))
        document_id = self.conn.execute(
            "SELECT id FROM documents WHERE title = 'CLI indexed book'"
        ).fetchone()["id"]
        config = str(self.dir / "config.yaml")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["--config", config, "catalog", "torrent-manifest", "import", str(self.path)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["btih"], self.btih)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["--config", config, "catalog", "torrent", "search", "--btih", self.btih])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())[0]["btih"], self.btih)
        for option, value in (("--md5", self.md5), ("--document-id", str(document_id))):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main(["--config", config, "catalog", "torrent", "search", option, value])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue())[0]["btih"], self.btih)

    def test_manifest_size_limit_is_enforced(self):
        huge = self.dir / "huge.torrent"
        huge.write_bytes(b"x" * (64 * 1024 * 1024 + 1))
        with self.assertRaisesRegex(OpenShelfError, "manifest size"):
            import_manifest(self.conn, huge)


if __name__ == "__main__":
    unittest.main()
