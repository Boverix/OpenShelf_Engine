"""REST API on the standard library HTTP server.

Every endpoint except /health needs a bearer token. Jobs run in separate
processes, so requests never wait for them and they outlive the server.
"""

import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from .. import __version__, database, jobs, maintenance, service
from ..adapters import get_adapter
from ..catalog import fetch, inspector, registry
from ..errors import NotFoundError, OpenShelfError
from ..metadata import deduplicate
from ..p2p import jobs as p2p_jobs
from ..p2p import keys, peers
from ..search import Query, document, search

log = logging.getLogger("openshelf.api")

MAX_BODY = 64 * 1024
MAX_LIMIT = 100
WEB = Path(__file__).resolve().parent.parent / "web"
# The interface holds no data; it asks for the token and calls the API with it.
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}
CONTENT_POLICY = "default-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def load_token(config):
    """$OPENSHELF_API_TOKEN, else the token file, created readable only by its owner."""
    token = os.environ.get("OPENSHELF_API_TOKEN")
    if token is None:
        path = config.path("api", "token_file")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            token = path.read_text().strip()
        else:
            token = secrets.token_urlsafe(32)
            with os.fdopen(descriptor, "w") as handle:
                handle.write(token + "\n")
    if len(token) < 16 or not token.isascii():
        raise OpenShelfError("the API token must be at least 16 ASCII characters")
    return token


def fields(body, **types):
    """Validate a JSON object body: unknown keys and wrong types are refused."""
    for key, value in body.items():
        if key not in types:
            raise ApiError(400, f"unknown field: {key}")
        if value is not None and type(value) is not types[key]:
            raise ApiError(400, f"field {key} must be of type {types[key].__name__}")
    return body


class Api:
    def __init__(self, config, token):
        self.config = config
        self.token = token
        self.children = []
        self.children_lock = threading.Lock()
        self.routes = [(method, re.compile(pattern + "$"), handler) for method, pattern, handler in (
            ("GET", r"/status", self.status),
            ("GET", r"/catalogs", self.catalogs),
            ("GET", r"/catalogs/([a-z0-9-]+)", self.catalog),
            ("POST", r"/catalogs", self.register),
            ("POST", r"/catalogs/([a-z0-9-]+)/fetch", self.fetch),
            ("POST", r"/catalogs/([a-z0-9-]+)/import", self.start_import),
            ("GET", r"/jobs", self.job_list),
            ("GET", r"/jobs/(\d{1,12})", self.job),
            ("GET", r"/jobs/(\d{1,12})/errors", self.job_errors),
            ("POST", r"/jobs/(\d{1,12})/(pause|cancel|resume)", self.job_action),
            ("GET", r"/search", self.search),
            ("GET", r"/documents/(\d{1,12})", self.document),
            ("GET", r"/duplicates", self.duplicates),
            ("POST", r"/duplicates/(\d{1,12})/(merge|reject)", self.decide),
            ("POST", r"/database/(backup|check)", self.maintain),
            ("GET", r"/peers", self.peer_list),
            ("POST", r"/peers/(\d{1,12})/(sync|block|unblock)", self.peer_action),
            ("POST", r"/publish", self.publish),
            ("GET", r"/quarantine", self.quarantine),
            ("POST", r"/quarantine/(\d{1,12})/(accept|reject)", self.review),
            ("POST", r"/documents/(\d{1,12})/report", self.report),
        )]

    # --- processes ----------------------------------------------------

    def spawn(self, *arguments):
        """Run a CLI job command in its own process."""
        command = [sys.executable, "-m", "openshelf"]
        if self.config.file:
            command += ["--config", str(self.config.file)]
        package_parent = str(Path(__file__).resolve().parents[2])
        search_path = os.pathsep.join(filter(None, (package_parent, os.environ.get("PYTHONPATH"))))
        output = self.config.path("logging", "directory") / "jobs.log"
        with open(output, "ab") as handle:
            child = subprocess.Popen(
                command + list(arguments), cwd=self.config.base_dir, stdin=subprocess.DEVNULL,
                stdout=handle, stderr=handle, start_new_session=True,
                env={**os.environ, "PYTHONPATH": search_path})
        with self.children_lock:
            self.children.append(child)

    def reap(self):
        with self.children_lock:
            self.children = [c for c in self.children if c.poll() is None]

    # --- handlers: (conn, path groups, query, body) -> (status, data) -

    def status(self, conn, groups, query, body):
        return 200, service.status(conn, self.config)

    def catalogs(self, conn, groups, query, body):
        return 200, {"catalogs": registry.list_sources(conn)}

    def catalog(self, conn, groups, query, body):
        source = next((s for s in registry.list_sources(conn) if s["id"] == groups[0]), None)
        if source is None:
            raise ApiError(404, f"unknown source {groups[0]!r}")
        kind = get_adapter(source["id"]).fetch_kind
        # "url" is command line only, so a source that needs one has no fetch here.
        options = [o for o in fetch.OPTIONS.get(kind, ()) if o != "url"]
        fetchable = bool(kind) and (kind != "file" or bool(get_adapter(source["id"]).fetch_url))
        return 200, {**source, "dataset_list": registry.datasets(conn, source["id"]),
                     "fetch_options": options if fetchable else None}

    def register(self, conn, groups, query, body):
        body = fields(body, source=str, file=str, name=str, version=str, format=str, sha256=str)
        if not body.get("source") or not body.get("file"):
            raise ApiError(400, "source and file are required")
        archive = self.config.path("storage", "archive_dir").resolve()
        path = (archive / body["file"]).resolve()
        # The API must not read arbitrary files on the server.
        if not path.is_relative_to(archive):
            raise ApiError(403, "file must be inside the archive directory")
        if body.get("format") and body["format"] not in ("jsonl", "json", "csv", "tsv", "xml"):
            raise ApiError(400, "unsupported format")
        dataset_id = inspector.register_file(
            conn, self.config, body["source"], path, body.get("name"), body.get("version") or "",
            body.get("format"), body.get("sha256"))
        return 201, registry.get_dataset(conn, dataset_id)

    def fetch(self, conn, groups, query, body):
        # No "url" field: a remote caller must not choose what the server downloads.
        body = fields(body, since=str, until=str, set=str, filter=str, max_files=int, **{"import": bool})
        if body.get("max_files") is not None and body["max_files"] < 1:
            raise ApiError(400, "max_files must be positive")
        then_import = body.pop("import", False)
        job_id = fetch.create_fetch(conn, groups[0], then_import=then_import, **body)
        self.start(conn, job_id)
        return 202, {"job_id": job_id}

    def start_import(self, conn, groups, query, body):
        dataset = fields(body, dataset=int).get("dataset")
        job_ids = service.prepare_import(conn, groups[0], dataset)
        arguments = ["catalog", "import", groups[0]]
        self.spawn(*arguments, *(["--dataset", str(dataset)] if dataset else []))
        return 202, {"job_ids": job_ids}

    def start(self, conn, job_id):
        job = jobs.get(conn, job_id)
        if job["status"] not in jobs.RESUMABLE:
            raise ApiError(409, f"job {job_id} is {job['status']}")
        self.spawn("jobs", "run", str(job_id))

    def maintain(self, conn, groups, query, body):
        fields(body)
        job_id = maintenance.create(conn, groups[0])
        self.start(conn, job_id)
        return 202, {"job_id": job_id}

    def duplicates(self, conn, groups, query, body):
        return 200, {"candidates": deduplicate.pending(conn, _integer(query, "limit", 50, 1, MAX_LIMIT))}

    def decide(self, conn, groups, query, body):
        candidate, choice = int(groups[0]), groups[1]
        fields(body)
        (deduplicate.merge if choice == "merge" else deduplicate.reject)(conn, candidate)
        return 200, {"id": candidate, "result": choice}

    # Friends are added and removed on the command line only.
    def peer_list(self, conn, groups, query, body):
        return 200, {"peers": peers.listing(conn), "public_key": keys.public_key(self.config)}

    def peer_action(self, conn, groups, query, body):
        peer_id, action = int(groups[0]), groups[1]
        fields(body)
        if action == "sync":
            job_id = p2p_jobs.create(conn, "sync", peers.get(conn, peer_id)["id"])
            self.start(conn, job_id)
            return 202, {"job_id": job_id}
        getattr(peers, action)(conn, peer_id)
        return 200, {"id": peer_id, "result": action}

    def publish(self, conn, groups, query, body):
        fields(body)
        job_id = p2p_jobs.create(conn, "publish")
        self.start(conn, job_id)
        return 202, {"job_id": job_id}

    def quarantine(self, conn, groups, query, body):
        return 200, {"held": peers.quarantine(conn, _integer(query, "limit", 50, 1, MAX_LIMIT))}

    def review(self, conn, groups, query, body):
        fields(body)
        peers.decide(conn, int(groups[0]), groups[1] == "accept")
        return 200, {"id": int(groups[0]), "result": groups[1]}

    def report(self, conn, groups, query, body):
        fields(body)
        return 200, {"removed": peers.report(conn, int(groups[0]))}

    def job_list(self, conn, groups, query, body):
        return 200, {"jobs": jobs.list_jobs(conn, _integer(query, "limit", 20, 1, MAX_LIMIT))}

    def job(self, conn, groups, query, body):
        job = jobs.get(conn, int(groups[0]))
        percent = 100.0 * job["done"] / job["total"] if job["total"] else None
        return 200, {**job, "percent": None if percent is None else round(min(percent, 100.0), 1)}

    def job_errors(self, conn, groups, query, body):
        jobs.get(conn, int(groups[0]))
        rows = conn.execute(
            "SELECT record_number, category, description, created_at FROM import_errors "
            "WHERE job_id = ? ORDER BY id LIMIT ? OFFSET ?",
            (int(groups[0]), _integer(query, "limit", 50, 1, MAX_LIMIT),
             _integer(query, "offset", 0, 0, 10 ** 9)))
        return 200, {"errors": [dict(r) for r in rows]}

    def job_action(self, conn, groups, query, body):
        job_id, action = int(groups[0]), groups[1]
        if action == "resume":
            self.start(conn, job_id)
            return 202, {"job_id": job_id}
        jobs.get(conn, job_id)
        try:
            return 200, {"message": jobs.request(conn, job_id, action)}
        except OpenShelfError as exc:
            raise ApiError(409, str(exc)) from exc

    def search(self, conn, groups, query, body):
        names = {"q": "text", "title": "title", "author": "author", "publisher": "publisher", "doi": "doi",
                 "isbn": "isbn", "arxiv": "arxiv", "language": "language", "type": "doc_type",
                 "source": "source"}
        unknown = set(query) - set(names) - {"year", "year_from", "year_to", "limit", "offset"}
        if unknown:
            raise ApiError(400, f"unknown parameter: {', '.join(sorted(unknown))}")
        year = _integer(query, "year", None, 0, 3000)
        request = Query(**{field: query.get(name) for name, field in names.items()},
                        year_from=_integer(query, "year_from", year, 0, 3000),
                        year_to=_integer(query, "year_to", year, 0, 3000))
        return 200, search(conn, request, _integer(query, "limit", 20, 1, MAX_LIMIT),
                           _integer(query, "offset", 0, 0, 10 ** 9))

    def document(self, conn, groups, query, body):
        return 200, document(conn, int(groups[0]))


def _integer(query, name, default, low, high):
    value = query.get(name)
    if value is None:
        return default
    if not (value.isascii() and value.isdigit() and len(value) <= 10 and low <= int(value) <= high):
        raise ApiError(400, f"{name} must be a number from {low} to {high}")
    return int(value)


class Handler(BaseHTTPRequestHandler):
    server_version = f"OpenShelf/{__version__}"
    sys_version = ""
    timeout = 30

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def dispatch(self, method):
        api = self.server.api
        try:
            api.reap()
            parts = urlsplit(self.path)
            if method == "GET" and parts.path == "/health":
                return self.reply(200, {"status": "ok", "version": __version__})
            if method == "GET" and parts.path in STATIC:
                name, kind = STATIC[parts.path]
                return self.send(200, (WEB / name).read_bytes(), f"{kind}; charset=utf-8",
                                 {"Content-Security-Policy": CONTENT_POLICY, "Referrer-Policy": "no-referrer"})
            supplied = self.headers.get("Authorization", "").encode("latin-1", "replace")
            if not hmac.compare_digest(supplied, f"Bearer {api.token}".encode()):
                return self.reply(401, {"error": "missing or wrong bearer token"},
                                  {"WWW-Authenticate": "Bearer"})
            matches = [(m, handler, pattern.match(parts.path)) for m, pattern, handler in api.routes]
            matches = [(m, handler, found) for m, handler, found in matches if found]
            if not matches:
                raise ApiError(404, "no such endpoint")
            chosen = next(((h, f) for m, h, f in matches if m == method), None)
            if chosen is None:
                raise ApiError(405, "method not allowed")
            handler, found = chosen
            body = self.read_body() if method == "POST" else {}
            conn = database.connect(api.config)
            try:
                jobs.recover_interrupted(conn, api.config)
                status, data = handler(conn, found.groups(), dict(parse_qsl(parts.query)), body)
            finally:
                conn.close()
            self.reply(status, data)
        except ApiError as exc:
            self.reply(exc.status, {"error": str(exc)})
        except NotFoundError as exc:
            self.reply(404, {"error": str(exc)})
        except OpenShelfError as exc:
            self.reply(400, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except (OSError, database.Error, ValueError) as exc:
            log.error("%s %s failed: %s", method, self.path, exc)
            self.reply(500, {"error": "internal error; see the server log"})
        except Exception:
            log.exception("%s %s failed", method, self.path)
            self.reply(500, {"error": "internal error; see the server log"})

    def read_body(self):
        length = self.headers.get("Content-Length", "0")
        if not (length.isascii() and length.isdigit()) or int(length) > MAX_BODY:
            raise ApiError(413, "request body too large or length missing")
        data = self.rfile.read(int(length))
        if not data:
            return {}
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            raise ApiError(415, "send application/json")
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            raise ApiError(400, "body is not valid JSON") from None
        if not isinstance(body, dict):
            raise ApiError(400, "body must be a JSON object")
        return body

    def reply(self, status, data, headers=()):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8", "replace")
        self.send(status, payload, "application/json; charset=utf-8", headers)

    def send(self, status, payload, content_type, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for name, value in dict(headers).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        log.info("%s %s", self.address_string(), format % args)


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def create_server(config, host=None, port=None, allow_remote=False):
    host = host or config.get("api", "host")
    port = config.get("api", "port") if port is None else port
    if not is_loopback(host) and not allow_remote:
        raise OpenShelfError(
            f"refusing to listen on {host}: the API speaks plain HTTP, so the token would cross the "
            "network unencrypted. Use a TLS reverse proxy or SSH tunnel, or pass --allow-remote")
    server = ThreadingHTTPServer((host, port), Handler)
    server.api = Api(config, load_token(config))
    return server


def serve(config, host=None, port=None, allow_remote=False):
    server = create_server(config, host, port, allow_remote)

    def stop(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    address, bound = server.server_address[:2]
    log.info("listening on %s:%s", address, bound)
    print(f"listening on http://{address}:{bound}", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
