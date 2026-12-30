import json
import unittest

from openshelf.adapters import get_adapter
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
        self.assertEqual(json.loads(bytes(stored["original"]).decode())["torrent_size"], 1234)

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

    def test_btih_is_a_strong_cross_source_identifier(self):
        self.assertIn("btih", deduplicate.STRONG_SCHEMES)


if (typeof process !== "undefined") {}
