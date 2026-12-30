import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from openshelf import jobs
from openshelf.api import server as api_server
from openshelf.errors import OpenShelfError

from .support import EngineCase, works


class ApiTests(EngineCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1"})
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("OPENSHELF_API_TOKEN", None)
        self.server = api_server.create_server(self.config, port=0)
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(lambda: [c.wait(30) for c in self.server.api.children])
        self.token = self.server.api.token
        (self.dir / "archives").mkdir(exist_ok=True)

    def call(self, method, path, body=None, token=None, raw=None, headers=()):
        data = raw if raw is not None else None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.server.server_address[1]}{path}", data=data, method=method,
            headers={"Authorization": f"Bearer {token or self.token}", "Content-Type": "application/json",
                     **dict(headers)})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def wait_for(self, job_id, state=jobs.COMPLETED):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            job = self.call("GET", f"/jobs/{job_id}")[1]
            if job["status"] == state:
                return job
            time.sleep(0.05)
        self.fail(f"job {job_id} did not reach {state}: {job}")

    def test_register_import_poll_search(self):
        (self.dir / "archives" / "w.jsonl").write_text(
            "".join(json.dumps(w) + "\n" for w in works(30)) + "broken\n")
        status, dataset = self.call("POST", "/catalogs", {"source": "crossref", "file": "w.jsonl"})
        self.assertEqual(status, 201, dataset)
        status, started = self.call("POST", "/catalogs/crossref/import")
        self.assertEqual(status, 202, started)
        job = self.wait_for(started["job_ids"][0])
        self.assertEqual((job["imported"], job["errors"], job["percent"]), (30, 1, 100.0))
        self.assertEqual(len(self.call("GET", f"/jobs/{job['id']}/errors")[1]["errors"]), 1)
        found = self.call("GET", "/search?q=synthetic&limit=5&year_from=2000")[1]
        self.assertEqual((found["total"], len(found["results"])), (30, 5))
        self.assertEqual(self.call("GET", "/documents/1")[1]["records"][0]["source"], "crossref")
        self.assertEqual(self.call("GET", "/status")[1]["documents"], 30)
        self.assertEqual(self.call("GET", "/catalogs/crossref")[1]["records"], 30)
        self.assertEqual(self.call("POST", f"/jobs/{job['id']}/resume")[0], 409)
        self.assertEqual(self.call("POST", f"/jobs/{job['id']}/pause")[0], 409)

    def test_resume_runs_a_paused_job(self):
        (self.dir / "archives" / "w.jsonl").write_text("".join(json.dumps(w) + "\n" for w in works(5)))
        self.call("POST", "/catalogs", {"source": "crossref", "file": "w.jsonl"})
        from openshelf import engine

        job_id = engine.create_import(self.conn, 1)
        self.assertEqual(self.call("POST", f"/jobs/{job_id}/pause")[0], 200)
        self.assertEqual(self.call("POST", f"/jobs/{job_id}/resume")[0], 202)
        self.assertEqual(self.wait_for(job_id)["imported"], 5)

    def test_interface_duplicates_and_maintenance(self):
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        for path, kind in (("/", "text/html"), ("/app.js", "text/javascript"), ("/style.css", "text/css")):
            with urllib.request.urlopen(base + path) as response:
                self.assertTrue(response.headers["Content-Type"].startswith(kind))
                self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])
        for name in ("a", "b"):
            path = self.write(f"{name}.jsonl", [{"id": name, "title": "Twin", "author": "A B", "year": 1900}])
            self.load("custom", path)
        candidate = self.call("GET", "/duplicates")[1]["candidates"][0]
        self.assertEqual(self.call("POST", f"/duplicates/{candidate['id']}/merge", {})[0], 200)
        self.assertEqual(self.call("GET", "/duplicates")[1]["candidates"], [])
        for name in ("backup", "check"):
            status, started = self.call("POST", f"/database/{name}", {})
            self.assertEqual(status, 202, started)
            self.wait_for(started["job_id"])
        self.assertEqual(self.call("GET", "/catalogs/openlibrary")[1]["fetch_options"], ["filter"])
        self.assertIsNone(self.call("GET", "/catalogs/zlibrary")[1]["fetch_options"])

    def test_authentication(self):
        self.assertEqual(self.call("GET", "/health", token="wrong")[0], 200)
        for token in ("wrong", self.token + "x", "é"):
            self.assertEqual(self.call("GET", "/status", token=token)[0], 401)
        self.assertEqual(self.call("GET", "/nothing", token="wrong")[0], 401)
        self.assertEqual((self.dir / "data" / "api.token").stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(OpenShelfError, "allow-remote"):
            api_server.create_server(self.config, host="0.0.0.0", port=0)

    def test_bad_requests(self):
        outside = self.dir / "secret.jsonl"
        outside.write_text("{}\n")
        (self.dir / "archives" / "link.jsonl").symlink_to(outside)
        for name in ("../secret.jsonl", str(outside), "link.jsonl", "/etc/passwd"):
            self.assertEqual(self.call("POST", "/catalogs", {"source": "custom", "file": name})[0], 403, name)
        cases = [
            (404, "GET", "/nothing", {}), (404, "GET", "/jobs/99", {}), (404, "GET", "/documents/99", {}),
            (404, "GET", "/catalogs/nope", {}), (404, "POST", "/catalogs/nope/import", {}),
            (404, "POST", "/jobs/99/pause", {}), (405, "POST", "/status", {}),
            (400, "GET", "/search", {}), (400, "GET", "/search?q=x&bogus=1", {}),
            (400, "GET", "/search?q=x&limit=100000", {}), (400, "POST", "/catalogs", {"raw": b"[1]"}),
            (400, "POST", "/catalogs", {"raw": b"{"}), (413, "POST", "/catalogs", {"raw": b" " * 70000}),
            (415, "POST", "/catalogs", {"raw": b"{}", "headers": {"Content-Type": "text/plain"}}),
            (400, "POST", "/catalogs/gutenberg/fetch", {"body": {"url": "https://example.org/x.csv"}}),
            (400, "POST", "/catalogs/openalex/fetch", {"body": {"max_files": "3"}}),
            (400, "POST", "/catalogs/zlibrary/fetch", {"body": {}}),
        ]
        for expected, method, path, extra in cases:
            status, data = self.call(method, path, **extra)
            self.assertEqual(status, expected, f"{method} {path}: {data}")
        self.assertEqual(jobs.list_jobs(self.conn), [])


if __name__ == "__main__":
    unittest.main()
