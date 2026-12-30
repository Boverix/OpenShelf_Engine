import unittest

from openshelf import database, telegram
from openshelf.adapters import get_adapter
from openshelf.database import transaction
from openshelf.metadata.store import upsert_many
from openshelf.importers import FatalImportError, open_reader

from .support import EngineCase


class XmlTests(EngineCase):
    def read(self, data, limit=1024 * 1024):
        path = self.dir / "r.xml"
        path.write_bytes(data)
        return list(open_reader(path, "xml", limit))

    def test_entities_are_refused_in_any_encoding(self):
        document = ('<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE r [<!ENTITY a "x">]>'
                    "<r><record><title>&a;</title></record></r>")
        for data in (document.encode("utf-16"), document.replace("UTF-16", "UTF-8").encode()):
            with self.assertRaises(FatalImportError):
                self.read(data)

    def test_oversized_record_is_refused_and_large_files_are_not(self):
        with self.assertRaises(FatalImportError):
            self.read(b"<r><record><title>" + b"x" * (2 * 1024 * 1024) + b"</title></record></r>")
        many = b"<r>" + b"<record><title>t</title></record>" * 100000 + b"</r>"
        self.assertEqual(len(self.read(many)), 100000)


class MigrationTests(EngineCase):
    def test_version_3_learns_which_datasets_were_fetched(self):
        self.conn.execute("INSERT INTO datasets (source_id, name, status, created_at, updated_at) "
                          "VALUES ('openalex', 'a', 'imported', 'x', 'x'), ('openalex', 'b', 'imported', 'x', 'x')")
        first = self.conn.execute("SELECT MIN(id) FROM datasets").fetchone()[0]
        self.conn.execute("INSERT INTO jobs (type, status, params, created_at, updated_at) "
                          "VALUES ('fetch', 'completed', ?, 'x', 'x')", (f'{{"datasets": [{first}]}}',))
        self.conn.execute("ALTER TABLE datasets DROP COLUMN fetched")
        self.conn.execute("UPDATE schema_info SET version = 3")
        database.initialize(self.config).close()
        self.assertEqual([r[0] for r in self.conn.execute("SELECT fetched FROM datasets ORDER BY id")], [1, 0])

    def test_version_6_adds_files_md5_index(self):
        self.conn.execute("DROP INDEX files_md5")
        self.conn.execute("UPDATE schema_info SET version = 6")
        database.initialize(self.config).close()
        self.assertIsNotNone(self.conn.execute("SELECT to_regclass(?)", (f"{self.conn.schema}.files_md5",)).fetchone()[0])
        self.assertEqual(database.schema_version(self.conn), 7)

    def test_version_4_migrates_anna_records_out_of_bibliographic_documents(self):
        raw = {
            "display_name": "Legacy torrent release",
            "btih": "0123456789abcdef0123456789abcdef01234567",
            "magnet_link": "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567",
        }
        record = get_adapter("annas-archive").normalize(raw)
        with transaction(self.conn):
            self.assertEqual(upsert_many(self.conn, "annas-archive", None, [(record, raw)]), ["imported"])
        self.conn.execute("DROP TABLE document_torrent_links")
        self.conn.execute("DROP TABLE torrent_files")
        self.conn.execute("DROP TABLE torrent_manifests")
        self.conn.execute("DROP TABLE torrent_releases")
        self.conn.execute("UPDATE schema_info SET version = 4")
        database.initialize(self.config).close()
        stored = self.conn.execute("SELECT magnet_link, btih, original FROM torrent_releases").fetchone()
        self.assertEqual(stored["magnet_link"], raw["magnet_link"])
        self.assertEqual(stored["btih"], raw["btih"])
        self.assertTrue(bytes(stored["original"]))
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM source_records WHERE source_id = 'annas-archive'").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 0)


class TelegramAddressTests(unittest.TestCase):
    def test_ip_addresses_are_removed(self):
        for text in ("203.0.113.7", "get 203.0.113.7/book.pdf", "at 10.0.0.1:8080/x"):
            self.assertNotRegex(telegram.safe(text), r"\d+\.\d+\.\d+|book|/x")
        self.assertEqual(telegram.safe("Version 2.5 of 1984"), "Version 2.5 of 1984")


if __name__ == "__main__":
    unittest.main()
