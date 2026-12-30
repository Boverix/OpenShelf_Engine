import gzip
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from openshelf import database, engine, jobs
from openshelf.adapters import REGISTRY
from openshelf.catalog import downloader, fetch, registry
from openshelf.errors import OpenShelfError

from .support import EngineCase, works


class Server(BaseHTTPRequestHandler):
    routes = {}  # path -> bytes, or callable(handler, query) -> (status, headers, body)
    seen = []

    def do_GET(self):
        parts = urlsplit(self.path)
        type(self).seen.append((parts.path, parse_qs(parts.query), dict(self.headers)))
        route = self.routes.get(parts.path)
        if route is None:
            status, headers, body = 404, {}, b""
        elif callable(route):
            status, headers, body = route(self, parse_qs(parts.query))
        else:
            status, headers, body = 200, {}, route
        self.send_response(status)
        headers.setdefault("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class FetchCase(EngineCase):
    settings = EngineCase.settings + "fetch:\n  request_delay_seconds: 0\n  retries: 2\n"

    def setUp(self):
        super().setUp()
        Server.routes, Server.seen = {}, []
        server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"
        for patch in (mock.patch.object(downloader, "ALLOWED_SCHEMES", ("http",)),
                      mock.patch.dict("os.environ", {"no_proxy": "127.0.0.1"})):
            patch.start()
            self.addCleanup(patch.stop)

    def point(self, source, path):
        for name, value in (("fetch_url", self.base + path), ("fetch_hosts", ("127.0.0.1",))):
            patch = mock.patch.object(REGISTRY[source], name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def fetch(self, source, should_stop=None, **options):
        job_id = fetch.create_fetch(self.conn, source, **options)
        return fetch.run_fetch(self.conn, self.config, job_id, should_stop=should_stop)

    def archived(self, source):
        return sorted(p.name for p in (self.dir / "archives" / source).iterdir())


class FileFetchTests(FetchCase):
    CSV = b"Text#,Type,Title,Language,Authors\n1,Text,A Title,en,Someone\n"

    def test_download_registers_once(self):
        self.point("gutenberg", "/pg_catalog.csv.gz")
        Server.routes["/pg_catalog.csv.gz"] = gzip.compress(self.CSV, mtime=0)
        job = self.fetch("gutenberg")
        self.assertEqual(job["status"], jobs.COMPLETED, job["message"])
        self.assertEqual(registry.datasets(self.conn)[0]["status"], registry.DOWNLOADED)
        again = self.fetch("gutenberg")
        self.assertIn("unchanged: 1", again["message"])
        self.assertEqual(len(registry.datasets(self.conn)), 1)

    def test_broken_connection_resumes_with_range(self):
        body = json.dumps({"id": "a", "title": "x" * 200000}).encode() + b"\n"

        def flaky(handler, query):
            wanted = handler.headers.get("Range")
            if not wanted:  # promise everything, send half
                return 200, {"Content-Length": str(len(body)), "ETag": '"v1"'}, body[:100000]
            start = int(wanted[6:-1])
            return 206, {"Content-Range": f"bytes {start}-{len(body) - 1}/{len(body)}"}, body[start:]

        Server.routes["/d.jsonl"] = flaky
        with mock.patch.object(fetch.FetchRun, "wait", lambda self, seconds: None):
            job = self._custom("/d.jsonl")
        self.assertEqual(job["status"], jobs.COMPLETED, job["message"])
        self.assertEqual(Server.seen[-1][2]["If-Range"], '"v1"')
        self.assertEqual(Server.seen[-1][2]["Range"], "bytes=100000-")
        self.assertEqual((self.dir / "archives" / "custom" / self.archived("custom")[0]).read_bytes(), body)

    def _custom(self, path):
        with mock.patch.object(downloader, "check_url", lambda url, hosts: None):
            return self.fetch("custom", url=self.base + path)

    def test_limits_and_refusals(self):
        Server.routes["/d.jsonl"] = b"x" * 100
        with mock.patch.dict(self.config.data["fetch"], {"max_file_gb": 1e-8}):
            self.assertIn("limit", self._custom("/d.jsonl")["message"])
        with mock.patch.dict(self.config.data["storage"], {"max_archives_gb": 0}):
            self.assertEqual(self._custom("/d.jsonl")["status"], jobs.WAITING)
        self.assertEqual(self.fetch("custom", url=self.base + "/d.jsonl")["status"], jobs.FAILED)  # private
        with self.assertRaisesRegex(OpenShelfError, "no built-in fetching"):
            fetch.create_fetch(self.conn, "zlibrary", url="https://example.org/x.jsonl")
        with self.assertRaises(OpenShelfError):
            fetch.create_fetch(self.conn, "openalex")

    def test_documents_are_never_downloaded(self):
        for name in ("/book.pdf", "/book.epub", "/book.epub.gz"):
            self.assertEqual(self._custom(name)["status"], jobs.FAILED, name)
        self.assertEqual(Server.seen, [])

    def test_redirect_to_another_host_is_refused(self):
        self.point("gutenberg", "/pg_catalog.csv.gz")
        Server.routes["/pg_catalog.csv.gz"] = lambda h, q: (302, {"Location": "http://evil.invalid/x"}, b"")
        job = self.fetch("gutenberg")
        self.assertEqual(job["status"], jobs.FAILED)
        self.assertIn("refusing host", job["message"])


OAI = """<?xml version="1.0"?><OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><ListRecords>
<record><header><identifier>oai:arXiv.org:2101.0000{n}</identifier></header><metadata>
<arXiv xmlns="http://arxiv.org/OAI/arXiv/"><id>2101.0000{n}</id><title>Paper {n}</title></arXiv>
</metadata></record>{token}</ListRecords></OAI-PMH>"""


def oai(handler, query):
    n = int(query.get("resumptionToken", ["1"])[0])
    token = f'<resumptionToken completeListSize="3">{n + 1}</resumptionToken>' if n < 3 else ""
    return 200, {}, OAI.format(n=n, token=token).encode()


class HarvestTests(FetchCase):
    def test_oai_pause_resume_and_import(self):
        self.point("arxiv", "/oai")
        Server.routes["/oai"] = oai
        job = self.fetch("arxiv", should_stop=lambda: len(Server.seen) >= 2)
        self.assertEqual(job["status"], jobs.PAUSED)
        self.assertEqual(registry.datasets(self.conn), [])
        job = fetch.run_fetch(self.conn, self.config, job["id"])
        self.assertEqual(job["status"], jobs.COMPLETED, job["message"])
        tokens = [q.get("resumptionToken", [None])[0] for _, q, _ in Server.seen]
        self.assertEqual(tokens, [None, "2", "3"])
        dataset = registry.datasets(self.conn)[0]
        done = engine.run_import(self.conn, self.config, engine.create_import(self.conn, dataset["id"]))
        self.assertEqual((done["status"], done["imported"], done["errors"]), (jobs.COMPLETED, 3, 0))
        self.fetch("arxiv", since="last")
        self.assertEqual(Server.seen[-3][1]["from"], [fetch.today()])

    def test_server_busy_is_retried_and_empty_harvest_completes(self):
        self.point("iacr", "/oai")
        replies = [(503, {"Retry-After": "0"}, b""),
                   (200, {}, b'<OAI-PMH><error code="noRecordsMatch">none</error></OAI-PMH>')]
        Server.routes["/oai"] = lambda h, q: replies.pop(0)
        job = self.fetch("iacr", since="2030-01-01")
        self.assertEqual(job["status"], jobs.COMPLETED, job["message"])
        self.assertEqual((registry.datasets(self.conn), self.archived("iacr")), ([], []))

    def test_crossref_cursor(self):
        self.point("crossref", "/works")

        def pages(handler, query):
            start = 0 if query["cursor"] == ["*"] else 1000
            items = works(1000 if start == 0 else 5, start)
            return 200, {}, json.dumps({"message": {"items": items, "next-cursor": "n",
                                                    "total-results": 1005}}).encode()

        Server.routes["/works"] = pages
        job = self.fetch("crossref", since="2026-01-01")
        self.assertEqual((job["status"], job["current_record"]), (jobs.COMPLETED, 1005), job["message"])
        dataset = registry.datasets(self.conn)[0]
        with gzip.open(dataset["path"], "rt") as handle:
            self.assertEqual(sum(1 for _ in handle), 1005)

    def test_openlibrary_search_pages(self):
        self.point("openlibrary", "/search.json")

        def pages(handler, query):
            n = int(query["offset"][0])
            docs = [{"key": f"/works/OL{n}W", "title": f"Book {n}", "ebook_access": "borrowable"}]
            return 200, {}, json.dumps({"numFound": 2, "docs": docs}).encode()

        Server.routes["/search.json"] = pages
        job = self.fetch("openlibrary", filter="subject:x")
        self.assertEqual((job["status"], job["current_record"]), (jobs.COMPLETED, 2), job["message"])
        with mock.patch.object(fetch, "OPENLIBRARY_MAX", 1):
            self.assertIn("narrow it", self.fetch("openlibrary", filter="subject:y")["message"])
        with self.assertRaises(OpenShelfError):
            fetch.create_fetch(self.conn, "openlibrary")

    def test_openalex_selects_new_parts(self):
        self.point("openalex", "/works/")
        files = []
        for day in ("2026-01-01", "2026-02-01", "2026-03-01"):
            body = gzip.compress(json.dumps({"id": f"W{day}", "title": day}).encode() + b"\n")
            Server.routes[f"/works/updated_date={day}/part_0000.gz"] = body
            files.append({"url": f"s3://openalex/data/jsonl/works/updated_date={day}/part_0000.gz",
                          "meta": {"content_length": len(body), "record_count": 1}})
        Server.routes["/works/manifest.json"] = json.dumps({"files": files}).encode()
        job = self.fetch("openalex", since="2026-02-01", max_files=1)
        self.assertEqual(job["status"], jobs.COMPLETED, job["message"])
        job = self.fetch("openalex", since="last")
        self.assertIn("unchanged: 1", job["message"])
        self.assertEqual([d["name"] for d in registry.datasets(self.conn)],
                         ["works/2026-02-01/part_0000", "works/2026-03-01/part_0000"])


class MigrationTests(EngineCase):
    def test_version_1_database_is_upgraded(self):
        self.conn.executescript("ALTER TABLE jobs DROP COLUMN params; PRAGMA user_version = 1;")
        with self.assertRaisesRegex(OpenShelfError, "openshelf init"):
            database.connect(self.config)
        database.initialize(self.config).close()
        self.assertEqual(self.conn.execute("SELECT COUNT(params) FROM jobs").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
