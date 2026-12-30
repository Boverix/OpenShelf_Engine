import io
import json
import unittest
import zlib
from unittest.mock import patch

from openshelf import jobs
from openshelf.adapters import get_adapter
from openshelf.catalog.fetch import FetchRun, create_fetch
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

        path = self.write("aa.json", [raw])
        result = self.load("annas-archive", path)
        self.assertEqual(result["imported"], 1)
        stored = self.conn.execute(
            "SELECT original, normalized FROM source_records WHERE source_id = 'annas-archive'"
        ).fetchone()
        self.assertEqual(json.loads(stored["normalized"])["magnet_link"], raw["magnet_link"])
        original = json.loads(zlib.decompress(bytes(stored["original"])).decode("utf-8"))
        self.assertEqual(original["torrent_size"], 1234)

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
            def __init__(self, data):
                super().__init__(data)
                self.headers = {"ETag": '"feed-version-1"', "Content-Length": str(len(data))}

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
            "SELECT normalized FROM source_records WHERE source_id = 'annas-archive'"
        ).fetchone()
        self.assertEqual(json.loads(stored["normalized"])["magnet_link"], raw["magnet_link"])

    def test_btih_does_not_merge_unrelated_bibliographic_records(self):
        # A torrent can contain a collection; its hash is not a publication ID.
        self.assertNotIn("btih", deduplicate.STRONG_SCHEMES)
