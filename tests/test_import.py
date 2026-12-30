import gzip
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from openshelf import database, engine, jobs
from openshelf.metadata import store
from openshelf.catalog import inspector, registry
from openshelf.errors import ResourceError

from .support import EngineCase, works

ROOT = Path(__file__).resolve().parent.parent


class ImportTests(EngineCase):
    def test_import_and_reimport_is_idempotent(self):
        path = self.write("w.jsonl.gz", works(95))
        job = self.load("crossref", path)
        self.assertEqual((job["status"], job["imported"]), (jobs.COMPLETED, 95))
        again = self.load("crossref", path)
        self.assertEqual((again["imported"], again["skipped"]), (0, 95))
        self.assertEqual(self.count("source_records"), 95)
        self.assertEqual(self.count("documents"), 95)
        self.assertEqual(registry.datasets(self.conn)[0]["record_count"], 95)
        self.assertEqual(database.check(self.conn), [])

    def test_changed_record_is_updated_and_original_kept(self):
        rows = works(3)
        self.load("crossref", self.write("w.jsonl", rows))
        rows[1]["title"] = ["A corrected title"]
        job = self.load("crossref", self.write("w.jsonl", rows))
        self.assertEqual((job["updated"], job["skipped"]), (1, 2))
        self.assertEqual(self.count("documents", "title = 'A corrected title'"), 1)
        self.assertEqual(self.count("documents", "search @@ to_tsquery('simple', 'corrected')"), 1)

    def test_bad_records_are_logged_not_fatal(self):
        rows = works(10) + ["{not json}\n", "[1]\n", {"title": ["no doi"]}] + works(10, 10)
        job = self.load("crossref", self.write("w.jsonl", rows))
        self.assertEqual((job["status"], job["imported"], job["errors"]), (jobs.COMPLETED, 20, 3))
        numbers = [r[0] for r in self.conn.execute("SELECT record_number FROM import_errors ORDER BY 1")]
        self.assertEqual(numbers, [11, 12, 13])

    def test_error_threshold_pauses(self):
        job = self.load("crossref", self.write("w.jsonl", [{"x": i} for i in range(100)]))
        self.assertEqual(job["status"], jobs.PAUSED)
        self.assertIn("error threshold", job["message"])

    def test_wrong_format_can_be_corrected(self):
        path = self.write("w.dat", works(30))
        self.assertEqual(self.load("crossref", path, fmt="csv")["status"], jobs.PAUSED)
        job = self.load("crossref", path, fmt="jsonl")
        self.assertEqual((job["status"], self.count("source_records")), (jobs.COMPLETED, 30))

    def test_pause_and_resume(self):
        path = self.write("w.jsonl", works(100))
        calls = []
        job = self.load("crossref", path, should_stop=lambda: calls.append(1) or len(calls) >= 3)
        self.assertEqual((job["status"], job["current_record"]), (jobs.PAUSED, 30))
        self.assertEqual(registry.datasets(self.conn)[0]["status"], registry.PARTIAL)
        job = engine.run_import(self.conn, self.config, job["id"])
        self.assertEqual((job["status"], job["imported"], job["skipped"]), (jobs.COMPLETED, 100, 0))
        self.assertEqual(self.count("source_records"), 100)

    def test_truncated_gzip_is_never_complete(self):
        path = self.write("w.jsonl.gz", works(500))
        path.write_bytes(path.read_bytes()[:-200])
        job = self.load("crossref", path)
        self.assertEqual(job["status"], jobs.FAILED)
        self.assertEqual(registry.datasets(self.conn)[0]["status"], registry.PARTIAL)
        self.assertEqual(self.count("source_records"), job["imported"])

    def test_disk_reserve_waits_for_resource(self):
        path = self.write("w.jsonl", works(50))
        failure = [None, None, ResourceError("disk reserve reached")]
        with mock.patch("openshelf.resources.require_import_capacity", side_effect=failure):
            job = self.load("crossref", path)
        self.assertEqual((job["status"], job["current_record"]), (jobs.WAITING, 20))
        job = engine.run_import(self.conn, self.config, job["id"])
        self.assertEqual((job["status"], job["imported"]), (jobs.COMPLETED, 50))

    def test_failed_batch_is_rolled_back_whole(self):
        path = self.write("w.jsonl", works(50))
        real, seen = store._encode, []

        def exploding(*args):
            seen.append(1)
            if len(seen) == 15:
                raise KeyboardInterrupt
            return real(*args)

        with mock.patch("openshelf.metadata.store._encode", exploding), self.assertRaises(KeyboardInterrupt):
            self.load("crossref", path)
        self.assertEqual(self.count("source_records"), 10)
        job = jobs.list_jobs(self.conn)[0]
        job = engine.run_import(self.conn, self.config, job["id"])
        self.assertEqual((job["imported"], self.count("source_records")), (50, 50))

    def test_one_unstorable_record_does_not_lose_its_batch(self):
        real = store._encode

        def broken(record, original):
            if record.external_id == "10.1234/w7":
                raise ValueError("cannot be stored")
            return real(record, original)

        with mock.patch("openshelf.metadata.store._encode", broken):
            job = self.load("crossref", self.write("w.jsonl", works(25)))
        self.assertEqual((job["status"], job["imported"], job["errors"]), (jobs.COMPLETED, 24, 1))
        self.assertEqual([r[0] for r in self.conn.execute("SELECT record_number FROM import_errors")], [8])

    def test_duplicates_within_one_batch_still_join(self):
        records = works(4)
        records.append(dict(records[0], DOI="10.1234/other"))  # same title, author and year
        self.load("crossref", self.write("w.jsonl", records))
        self.assertEqual((self.count("documents"), self.count("duplicate_candidates")), (5, 1))

    def test_file_changed_after_registration(self):
        path = self.write("w.jsonl", works(3))
        dataset = inspector.register_file(self.conn, self.config, "crossref", path)
        self.write("w.jsonl", works(4))
        job = engine.run_import(self.conn, self.config, engine.create_import(self.conn, dataset))
        self.assertEqual(job["status"], jobs.FAILED)

    def test_killed_process_resumes_without_loss(self):
        path = self.write("w.jsonl", works(20000))
        dataset = inspector.register_file(self.conn, self.config, "crossref", path)
        command = [sys.executable, "-m", "openshelf", "--config", str(self.dir / "config.yaml"),
                   "catalog", "import", "crossref"]
        child = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(child.kill)
        deadline = time.monotonic() + 30
        while self.count("source_records") < 100 and time.monotonic() < deadline:
            time.sleep(0.02)
        os.kill(child.pid, signal.SIGKILL)
        child.wait()
        done = self.count("source_records")
        self.assertTrue(100 <= done < 20000, done)
        self.assertEqual(jobs.recover_interrupted(self.conn, self.config), 1)
        job = engine.run_import(self.conn, self.config, engine.create_import(self.conn, dataset))
        self.assertEqual((job["status"], job["imported"], job["skipped"]), (jobs.COMPLETED, 20000, 0))
        self.assertEqual(self.count("source_records"), 20000)
        self.assertEqual(database.check(self.conn), [])


class FormatTests(EngineCase):
    def test_csv_and_tsv(self):
        header = "Title,Author,ISBN,Extension,Filesize,MD5\n"
        row = f'"A, Book",Jane Roe,0306406152,pdf,100,{"a" * 32}\n'
        self.assertEqual(self.load("libgen", self.write("l.csv", [header, row]))["imported"], 1)
        tsv = self.write("c.tsv", ["title\tauthors\n", 'A "quoted" title\tRoe, Jane\n'])
        self.assertEqual(self.load("custom", tsv)["imported"], 1)
        self.assertEqual(self.count("files", "format = 'pdf' AND size_bytes = 100"), 1)

    def test_json_array_and_items_wrapper(self):
        import json

        for name, text in (("a.json", json.dumps(works(3000))),
                           ("b.json", json.dumps({"items": works(3, 5000)}))):
            self.assertEqual(self.load("crossref", self.write(name, [text]))["status"], jobs.COMPLETED)
        self.assertEqual(self.count("source_records"), 3003)
        cut = self.write("c.json", [json.dumps(works(5))[:-20]])
        self.assertEqual(self.load("crossref", cut)["status"], jobs.FAILED)

    def test_oai_xml(self):
        xml = """<?xml version="1.0"?>
<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><ListRecords>
<record><header><identifier>oai:arXiv.org:2101.00001</identifier></header><metadata>
<arXiv xmlns="http://arxiv.org/OAI/arXiv/"><id>2101.00001</id><created>2021-01-01</created>
<authors><author><keyname>Lovelace</keyname><forenames>Ada</forenames></author></authors>
<title>Streaming  engines</title><doi>10.5555/se.1</doi></arXiv></metadata></record>
<record><header status="deleted"><identifier>oai:arXiv.org:2101.00002</identifier></header></record>
</ListRecords></OAI-PMH>"""
        job = self.load("arxiv", self.write("a.xml", [xml]))
        self.assertEqual((job["imported"], job["skipped"], job["errors"]), (1, 1, 0))
        self.assertEqual(self.count("documents", "authors_text = 'Ada Lovelace' AND year = 2021"), 1)
        broken = self.load("arxiv", self.write("b.xml", [xml[:-40]]))
        self.assertEqual(broken["status"], jobs.FAILED)

    def test_xml_entities_rejected(self):
        xml = '<!DOCTYPE r [<!ENTITY a "aaaa">]><r><record><title>&a;</title></record></r>'
        job = self.load("custom", self.write("e.xml", [xml]))
        self.assertEqual(job["status"], jobs.FAILED)
        self.assertEqual(self.count("documents"), 0)


if __name__ == "__main__":
    unittest.main()
