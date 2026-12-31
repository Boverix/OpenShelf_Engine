import contextlib
import io
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from openshelf import database, jobs, resources, service, telegram
from openshelf.cli import main
from openshelf.metadata import deduplicate
from openshelf.adapters import get_adapter
from openshelf.database import transaction
from openshelf.metadata.store import upsert_many
from openshelf.importers import FatalImportError, open_reader

from .support import EngineCase, works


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


class OperationTests(EngineCase):
    def run_cli(self, *arguments):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--config", str(self.dir / "config.yaml"), *arguments])
        return code, out.getvalue(), err.getvalue()

    def test_json_output_holds_no_terminal_controls(self):
        self.load("crossref", self.write("w.jsonl", [{"DOI": "10.1/x", "title": ["Bad \x9b31m title"]}]))
        identifier = self.conn.execute("SELECT id FROM documents").fetchone()[0]
        _, output, _ = self.run_cli("show", str(identifier))
        self.assertNotIn("\x9b", output)
        self.assertEqual(json.loads(output)["records"][0]["original"]["title"], ["Bad \x9b31m title"])

    def test_bad_log_level_is_a_message_and_old_sections_are_ignored(self):
        path = self.dir / "config.yaml"
        path.write_text(self.settings + self.database_settings + "downloads:\n  validate_pdf: true\n")
        self.assertEqual(self.run_cli("status")[0], 0)
        path.write_text(self.settings + self.database_settings + "logging:\n  level: loud\n")
        code, _, errors = self.run_cli("status")
        self.assertEqual(code, 2)
        self.assertIn("logging.level", errors)

    def test_status_lists_an_old_unfinished_job(self):
        old = jobs.create(self.conn, "import")
        for _ in range(100):
            jobs.update(self.conn, jobs.create(self.conn, "check"), status=jobs.COMPLETED)
        self.assertEqual([j["id"] for j in service.status(self.conn, self.config)["active_jobs"]], [old])

    def test_a_file_removed_while_measuring_is_ignored(self):
        with mock.patch.object(Path, "is_file", return_value=True), \
                mock.patch.object(Path, "rglob", return_value=[self.dir / "gone"]):
            self.assertEqual(resources.directory_bytes(self.dir), 0)

    def test_merge_keeps_the_other_candidates(self):
        self.load("crossref", self.write("w.jsonl", works(3)))
        ids = [r[0] for r in self.conn.execute("SELECT id FROM documents ORDER BY id")]
        deduplicate.add_candidates(self.conn, ids[0], [(ids[1], "x")])
        deduplicate.add_candidates(self.conn, ids[1], [(ids[2], "y")])
        deduplicate.merge(self.conn, deduplicate.pending(self.conn)[0]["id"])
        self.assertEqual([(c["document_a"], c["document_b"]) for c in deduplicate.pending(self.conn)],
                         [(ids[0], ids[2])])


class PasswordTests(unittest.TestCase):
    URL = "postgresql://someone:hunter2@127.0.0.1:1/nothing"

    def test_password_is_not_shown_or_put_in_arguments(self):
        self.assertNotIn("hunter2", database.redacted(self.URL))
        with mock.patch.object(subprocess, "Popen", side_effect=OSError) as popen, self.assertRaises(OSError):
            database.backup(mock.Mock(schema="s", url=self.URL), Path("unused.dump"))
        self.assertNotIn("hunter2", " ".join(popen.call_args.args[0]))
        self.assertEqual(popen.call_args.kwargs["env"]["PGPASSWORD"], "hunter2")


class TelegramAddressTests(unittest.TestCase):
    def test_ip_addresses_are_removed(self):
        for text in ("203.0.113.7", "get 203.0.113.7/book.pdf", "at 10.0.0.1:8080/x"):
            self.assertNotRegex(telegram.safe(text), r"\d+\.\d+\.\d+|book|/x")
        self.assertEqual(telegram.safe("Version 2.5 of 1984"), "Version 2.5 of 1984")


if __name__ == "__main__":
    unittest.main()
