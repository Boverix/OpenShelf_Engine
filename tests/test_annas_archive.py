import io
import json
import unittest
import zlib
from unittest.mock import patch

from openshelf import jobs
from openshelf.adapters import get_adapter
from openshelf.catalog import registry
from openshelf.catalog.fetch import FetchRun, create_fetch
from openshelf.database import transaction
from openshelf.metadata import deduplicate

from .support import EngineCase


class AnnasArchiveAdapterTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.adapter = get_adapter("annas-archive")

    def test_maps_torrent_metadata_and_preserves_original(self):
        raw = {
            "url": "https://annas-archive.gl/md5/abc",
            "top_level_group_name": "fiction",
            "group_name": "novel",
            "display_name": "Example novel",
            "added_to_torrents_list_at": "2026-12-10",
            "is_metadata": False,
            "btih": "0123456789abcdef0123456789abcdef01234567",
            "magnet_link": "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567",
            "torrent_size": 1234,
            "num_files": 1,
            "data_size": 1200,
        }
        record = self.adapter.normalize(raw)
        self.assertEqual(record.external_id, raw["btih"])
        self.assertEqual(record.title, raw["display_name"])
        self.assertEqual(record.location, raw["url"])
        self.assertEqual(record.magnet_link, raw["magnet_link"])
        self.assertIn(("btih", raw["btih"]), record.identifiers)

        from openshelf.catalog.torrents import upsert_many
        with transaction(self.conn):
            first = upsert_many(self.conn, "annas-archive", None, [raw])
        self.assertEqual(first, ["imported"])
        stored = self.conn.execute(
            "SELECT original, normalized, magnet_link, torrent_size, btih FROM torrent_releases "
            "WHERE source_id = 'annas-archive'"
        ).fetchone()
        self.assertEqual(stored["magnet_link"], raw["magnet_link"])
        self.assertEqual(stored["btih"], raw["btih"])
        self.assertEqual(stored["torrent_size"], 1234)
        self.assertEqual(json.loads(stored["normalized"])["magnet_link"], raw["magnet_link"])
        original = json.loads(zlib.decompress(bytes(stored["original"])).decode("utf-8"))
        self.assertEqual(original["torrent_size"], 1234)
        self.assertEqual(self.count("documents"), 0)
        with transaction(self.conn):
            repeated = upsert_many(self.conn, "annas-archive", None, [raw])
        self.assertEqual(repeated, ["skipped"])
        changed = {**raw, "torrent_size": 1235}
        with transaction(self.conn):
            revised = upsert_many(self.conn, "annas-archive", None, [changed])
        self.assertEqual(revised, ["updated"])
        self.assertEqual(self.count("torrent_releases"), 1)

    def test_extracts_btih_from_magnet_when_missing(self):
        magnet = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
        record = self.adapter.normalize({"display_name": "Magnet title", "magnet_link": magnet})
        self.assertEqual(record.external_id, "0123456789abcdef0123456789abcdef01234567")
        self.assertIn(("btih", record.external_id), record.identifiers)

    def test_accepts_legacy_nested_custom_export(self):
        record = self.adapter.normalize({
            "aacid": "legacy-1",
            "metadata": {"title": "Nested title", "extension": "epub"},
        })
        self.assertEqual(record.external_id, "legacy-1")
        self.assertEqual(record.title, "Nested title")

    def test_canonicalizes_base32_btih(self):
        hex_hash = "0123456789abcdef0123456789abcdef01234567"
        import base64
        base32_hash = base64.b32encode(bytes.fromhex(hex_hash)).decode().rstrip("=").lower()
        record = self.adapter.normalize({"display_name": "Base32", "btih": base32_hash})
        self.assertEqual(record.external_id, hex_hash)
        self.assertIn(("btih", hex_hash), record.identifiers)

    def test_rejects_malformed_btih(self):
        with self.assertRaises(ValueError):
            self.adapter.normalize({"display_name": "Bad hash", "btih": "not-a-btih"})

    def test_fetch_streams_into_database_without_local_json_copy(self):
        raw = {
            "display_name": "Streamed title",
            "btih": "0123456789abcdef0123456789abcdef01234567",
            "magnet_link": "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567",
        }
        body = json.dumps([raw]).encode()

        class Response(io.BytesIO):
            def __init__(self, data, etag='"feed-version-1"'):
                super().__init__(data)
                self.headers = {"ETag": etag, "Content-Length": str(len(data))}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        job_id = create_fetch(
            self.conn, "annas-archive",
            url="https://annas-archive.gl/dyn/torrents.json",
        )
        with patch("openshelf.catalog.fetch.Client.open", return_value=Response(body)):
            result = FetchRun(self.conn, self.config, job_id).run()

        self.assertEqual(result["status"], jobs.COMPLETED)
        dataset = self.conn.execute(
            "SELECT path, format, status FROM datasets WHERE source_id = 'annas-archive'"
        ).fetchone()
        self.assertIsNone(dataset["path"])
        self.assertEqual(dataset["format"], "json")
        self.assertEqual(dataset["status"], "imported")
        stored = self.conn.execute(
            "SELECT normalized, magnet_link, btih FROM torrent_releases WHERE source_id = 'annas-archive'"
        ).fetchone()
        self.assertEqual(json.loads(stored["normalized"])["magnet_link"], raw["magnet_link"])
        self.assertEqual(stored["magnet_link"], raw["magnet_link"])
        self.assertEqual(stored["btih"], raw["btih"])
        self.assertEqual(self.count("documents"), 0)
        source = next(item for item in registry.list_sources(self.conn) if item["id"] == "annas-archive")
        self.assertEqual(source["records"], 1)

        revised = {**raw, "display_name": "Updated streamed title"}
        second_job = create_fetch(
            self.conn, "annas-archive", url="https://annas-archive.gl/dyn/torrents.json")
        with patch("openshelf.catalog.fetch.Client.open", return_value=Response(json.dumps([revised]).encode(), '"feed-version-2"')):
            second = FetchRun(self.conn, self.config, second_job).run()
        self.assertEqual(second["status"], jobs.COMPLETED)
        self.assertEqual(self.count("torrent_releases"), 1)
        self.assertEqual(self.count("datasets", "source_id = 'annas-archive'"), 2)
        title = self.conn.execute(
            "SELECT display_name FROM torrent_releases WHERE btih = ?", (raw["btih"],)
        ).fetchone()["display_name"]
        self.assertEqual(title, "Updated streamed title")

    def test_zlibrary_and_libgen_are_registered_metadata_adapters(self):
        zlibrary = get_adapter("zlibrary").normalize({
            "id": "internal-row-123", "zlibrary_id": "zlib-123", "title": "Example from Z-Library",
            "authors": ["A. Writer"], "year": 2020, "extension": "epub",
        })
        self.assertEqual(zlibrary.external_id, "zlib-123")
        self.assertIn(("zlibrary", "zlib-123"), zlibrary.identifiers)

        libgen = get_adapter("libgen").normalize({
            "id": "libgen-456", "title": "Example from LibGen",
            "author": "B. Writer", "md5": "0123456789abcdef0123456789abcdef",
            "extension": "pdf", "filesize": 2048,
        })
        self.assertEqual(libgen.external_id, "libgen-456")
        self.assertTrue(any(f["md5"] == "0123456789abcdef0123456789abcdef" for f in libgen.files))
        self.assertIn("zlibrary", get_adapter("zlibrary").source_id)
        self.assertIn("libgen", get_adapter("libgen").source_id)
        self.load("zlibrary", self.write("zlibrary.jsonl", [{
            "zlibrary_id": "zlib-123", "title": "Example from Z-Library",
            "authors": ["A. Writer"], "year": 2020, "extension": "epub",
        }]))
        self.assertEqual(
            self.conn.execute("SELECT value FROM identifiers WHERE scheme = 'zlibrary'").fetchone()["value"],
            "zlib-123",
        )
        self.load("libgen", self.write("libgen.jsonl", [{
            "id": "libgen-456", "title": "Example from LibGen", "author": "B. Writer",
            "md5": "0123456789abcdef0123456789abcdef", "extension": "pdf", "filesize": 2048,
        }]))
        self.assertEqual(
            self.conn.execute("SELECT md5 FROM files WHERE source_id = 'libgen'").fetchone()["md5"],
            "0123456789abcdef0123456789abcdef",
        )

    def test_btih_does_not_merge_unrelated_bibliographic_records(self):
        # A torrent can contain a collection; its hash is not a publication ID.
        self.assertNotIn("btih", deduplicate.STRONG_SCHEMES)
