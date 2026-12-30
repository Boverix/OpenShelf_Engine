"""Fetch jobs: get datasets from a source's official endpoint and register them.

An unfinished download or harvest stays in '.part' files and is never registered.
"""

import gzip
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree

from .. import jobs, resources
from ..adapters import get_adapter
from .. import database
from ..database import transaction
from ..errors import OpenShelfError, ResourceError
from ..importers import detect_format, FatalImportError, RecordError
from ..importers.jsonfile import records as json_records
from ..metadata.store import upsert_many
from ..importers.xml import EntityGuard
from . import inspector, registry
from .downloader import Client, FetchError, Stopped, discard_partial

log = logging.getLogger("openshelf.fetch")

OPTIONS = {"file": ("url",), "annas_archive": ("url",), "openalex": ("since", "max_files"), "oai": ("since", "until", "set"),
           "crossref": ("since", "until", "filter"), "openlibrary": ("filter",)}
OPENLIBRARY_PAGE, OPENLIBRARY_MAX = 500, 50000


def slug(text):
    return re.sub(r"[^A-Za-z0-9._=-]+", "_", text).strip("._")[:100] or "dataset"


def today():
    return datetime.now(timezone.utc).date().isoformat()


def _last_watermark(conn, source_id):
    rows = conn.execute("SELECT params FROM jobs WHERE type = 'fetch' AND source_id = ? AND status = ? "
                        "ORDER BY id DESC", (source_id, jobs.COMPLETED))
    for row in rows:
        mark = json.loads(row["params"]).get("watermark")
        if mark:
            return mark
    raise OpenShelfError(f"no completed fetch of {source_id} to continue from; give a date")


def create_fetch(conn, source_id, then_import=False, **options):
    """Validate the request and create a fetch job, or return the unfinished identical one."""
    adapter = get_adapter(source_id)
    kind = adapter.fetch_kind
    if not kind:
        raise OpenShelfError(f"{source_id} has no built-in fetching; download the file yourself "
                             "from a source you are authorized to use and register it")
    params = {k: v for k, v in options.items() if v not in (None, "")}
    unsupported = set(params) - set(OPTIONS[kind])
    if unsupported:
        raise OpenShelfError(f"{source_id} does not take: {', '.join(sorted(unsupported))}")
    if params.get("since") == "last":
        params["since"] = _last_watermark(conn, source_id)
    for name in ("since", "until"):
        if name in params:
            try:
                datetime.strptime(params[name], "%Y-%m-%d")
            except ValueError:
                raise OpenShelfError(f"{name} must be YYYY-MM-DD") from None
    if kind == "annas_archive" and then_import:
        raise OpenShelfError("Anna's Archive feed is imported while it is streamed; omit --import")
    if kind in ("file", "annas_archive") and not (params.get("url") or adapter.fetch_url):
        raise OpenShelfError(f"{source_id} needs a URL")
    if kind == "openalex" and not ({"since", "max_files"} & set(params)):
        raise OpenShelfError("the full OpenAlex works snapshot is hundreds of GB; limit it with a "
                             "start date or a number of files")
    if kind == "crossref" and not ({"since", "filter"} & set(params)):
        raise OpenShelfError("the Crossref API is not for full crawls; give a start date or a filter")

    if kind == "openlibrary" and "filter" not in params:
        raise OpenShelfError("give an Open Library search query, for example 'subject:astronomy'")

    for row in conn.execute("SELECT id, params FROM jobs WHERE type = 'fetch' AND source_id = ? "
                            "AND status NOT IN (?,?)", (source_id, jobs.COMPLETED, jobs.CANCELLED)).fetchall():
        saved = json.loads(row["params"])
        if saved["options"] == params:
            if then_import and not saved.get("then_import"):
                with transaction(conn):
                    jobs.update(conn, row["id"], params=json.dumps({**saved, "then_import": True}))
            return row["id"]
    job_id = jobs.create(conn, "fetch", source_id, stage="queued")
    with transaction(conn):
        jobs.update(conn, job_id, params=json.dumps(
            {"options": params, "started": today(), "then_import": then_import}))
    return job_id


class FetchRun:
    def __init__(self, conn, config, job_id, on_progress=None, should_stop=None):
        self.conn, self.config, self.job_id = conn, config, job_id
        self.on_progress = on_progress or (lambda job: None)
        self.should_stop = should_stop or (lambda: False)
        self.save = jobs.Throttle(1)
        self.show = jobs.Throttle(config.get("progress", "update_interval_seconds"))
        self.datasets = []
        self.unchanged = 0
        self.partials = []

    # --- job plumbing -------------------------------------------------

    def _write(self, **fields):
        with transaction(self.conn):
            jobs.update(self.conn, self.job_id, **fields)

    def tick(self, force=False, **fields):
        """Persist progress (at most once a second) and honour pause/cancel."""
        if not (self.save.ready() or force):
            return
        fields["elapsed_seconds"] = self.base_elapsed + time.monotonic() - self.began
        self._write(**fields)
        job = jobs.get(self.conn, self.job_id)
        if self.show.ready() or force:
            self.on_progress(job)
        if job["requested_action"] or self.should_stop():
            raise Stopped

    def wait(self, seconds):
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            self.tick()
            time.sleep(min(left, 0.5))

    def check_space(self, needed):
        resources.require_space(self.config, self.archive, needed)
        limit = self.config.get("storage", "max_archives_gb") * resources.GB
        used = resources.directory_bytes(self.config.path("storage", "archive_dir"))
        if used + needed > limit:
            raise ResourceError(f"archive limit of {limit / resources.GB:.0f} GB would be exceeded")

    def run(self):
        job = jobs.get(self.conn, self.job_id)
        if job["type"] != "fetch":
            raise OpenShelfError(f"job {self.job_id} is not a fetch")
        self.source_id = job["source_id"]
        self.adapter = get_adapter(self.source_id)
        self.params = json.loads(job["params"])
        self.options = self.params["options"]
        self.archive = self.config.path("storage", "archive_dir") / self.source_id
        self.client = Client(self.config, self._hosts(), self.wait)
        self.base_elapsed, self.began = job["elapsed_seconds"], time.monotonic()
        lock = jobs.ImportLock(self.config, "fetch.lock")
        jobs.claim(self.conn, self.job_id)
        try:
            while not lock.acquire():
                self.wait(1)
            self.archive.mkdir(parents=True, exist_ok=True)
            self._write(status=jobs.RUNNING, stage="connecting")
            watermark = getattr(self, f"_{self.adapter.fetch_kind}")()
            self.params.update(watermark=watermark, datasets=self.datasets)
            message = (f"datasets registered: {', '.join(map(str, self.datasets)) or 'none'}"
                       + (f"; unchanged: {self.unchanged}" if self.unchanged else ""))
            return self._finish(jobs.COMPLETED, message, stage="complete", params=json.dumps(self.params))
        except Stopped:
            cancelled = jobs.get(self.conn, self.job_id)["requested_action"] == "cancel"
            if cancelled:
                for destination in self.partials:
                    discard_partial(destination)
                    Path(f"{destination}.state").unlink(missing_ok=True)
            return self._finish(jobs.CANCELLED if cancelled else jobs.PAUSED, None)
        except ResourceError as exc:
            return self._finish(jobs.WAITING, str(exc))
        except (OpenShelfError, OSError, database.Error, ValueError, ElementTree.ParseError) as exc:
            log.error("fetch job %s failed: %s", self.job_id, exc)
            return self._finish(jobs.FAILED, str(exc))
        except BaseException as exc:
            self._finish(jobs.FAILED, f"unexpected {type(exc).__name__}: {exc}")
            raise
        finally:
            lock.release()

    def _finish(self, status, message, **fields):
        self._write(status=status, message=message, requested_action=None, eta_seconds=None,
                    elapsed_seconds=self.base_elapsed + time.monotonic() - self.began, **fields)
        job = jobs.get(self.conn, self.job_id)
        log.info("fetch job %s %s %s", self.job_id, status, message or "")
        self.on_progress(job)
        return job

    def _hosts(self):
        url = self.options.get("url")
        if url and not self.adapter.fetch_hosts:
            return None  # operator-chosen location: any public host
        return self.adapter.fetch_hosts

    def _register(self, path, name, version, fmt):
        latest = self.conn.execute(
            "SELECT * FROM datasets WHERE source_id = ? AND name = ? ORDER BY updated_at DESC, id DESC LIMIT 1",
            (self.source_id, name)).fetchone()
        self.tick(force=True, stage="verifying checksum")
        checksum_tick = lambda done, total: self.tick()
        if latest and latest["sha256"] == inspector.file_sha256(path, checksum_tick):
            if latest["path"] != str(path.resolve()):
                path.unlink()
            self.unchanged += 1
            return
        self.datasets.append(inspector.register_file(
            self.conn, self.config, self.source_id, path, name, version, fmt, progress=checksum_tick,
            fetched=True))

    def _download(self, url, destination, offset=0, grand_total=None):
        self.partials.append(destination)
        started, first = time.monotonic(), []

        def on_bytes(have, total):
            first.append(have) if not first else None
            done, whole = offset + have, grand_total or total
            rate = (have - first[0]) / max(time.monotonic() - started, 0.001)
            self.tick(stage="downloading", done=done, total=whole,
                      eta_seconds=(whole - done) / rate if whole and rate > 0 else None)

        limit = int(self.config.get("fetch", "max_file_gb") * resources.GB)
        self.client.download(url, destination, limit, on_bytes, self.check_space)

    # --- one method per fetch kind; each returns the watermark ---------

    def _annas_archive(self):
        """Stream the torrent JSON array directly into PostgreSQL; never spool it to disk."""
        url = self.options.get("url") or self.adapter.fetch_url
        version = self.params["started"]
        dataset_id = registry.save_dataset(
            self.conn, self.source_id, "torrents.json", version,
            url=url, path=None, format="json", status=registry.AVAILABLE)
        self.datasets.append(dataset_id)
        def consume():
            # Refresh after every retry: batches committed before a dropped connection
            # are already checkpointed and must not be counted/imported twice.
            checkpoint = self.conn.execute(
                "SELECT * FROM checkpoints WHERE dataset_id = ?", (dataset_id,)).fetchone()
            start_record = checkpoint["last_record"] if checkpoint else 0
            counts = ({name: checkpoint[name] for name in ("imported", "updated", "skipped", "errors")}
                      if checkpoint else dict.fromkeys(("imported", "updated", "skipped", "errors"), 0))
            with self.client.open(url) as response:
                etag = response.headers.get("ETag", "")
                modified = response.headers.get("Last-Modified", "")
                validator = etag if etag and not etag.startswith("W/") else modified
                if not validator:
                    raise FetchError("Anna's Archive feed must provide a stable ETag or Last-Modified header "
                                     "to support safe checkpoint/resume")
                validator = ("etag:" if validator == etag else "last-modified:") + validator
                if checkpoint and checkpoint["sha256"] != validator:
                    raise FetchError("the feed changed since the last checkpoint; start a new fetch job "
                                     "instead of resuming a different snapshot")
                reader = SimpleNamespace(max_record_bytes=self.config.get("imports", "max_record_mb") * 1024 * 1024)
                number, batch = 0, []

                def commit(items):
                    nonlocal counts
                    resources.require_import_capacity(self.config, self.conn)
                    ready, failures = [], []
                    for record_number, item in items:
                        if isinstance(item, RecordError):
                            failures.append((record_number, item))
                            continue
                        try:
                            record = self.adapter.normalize(item)
                            if record is not None:
                                ready.append((record_number, record, item))
                            else:
                                counts["skipped"] += 1
                        except Exception as exc:
                            failures.append((record_number, RecordError(type(exc).__name__, str(exc))))
                    with transaction(self.conn, exclusive=True):
                        outcomes = upsert_many(self.conn, self.source_id, dataset_id,
                                               [(record, raw) for _, record, raw in ready])
                        for (record_number, _, _), outcome in zip(ready, outcomes):
                            if isinstance(outcome, Exception):
                                failures.append((record_number, RecordError(type(outcome).__name__, str(outcome))))
                            else:
                                counts[outcome] += 1
                        for record_number, error in failures:
                            counts["errors"] += 1
                            if counts["errors"] <= self.config.get("imports", "max_logged_errors"):
                                self.conn.execute(
                                    "INSERT INTO import_errors (job_id, source_id, dataset, record_number, "
                                    "category, description, created_at) VALUES (?,?,?,?,?,?,?)",
                                    (self.job_id, self.source_id, "torrents.json", record_number,
                                     error.category, error.description.replace("\\x00", ""), database.now()))
                        last = items[-1][0]
                        self.conn.execute(
                            "INSERT INTO checkpoints (dataset_id, job_id, source_id, path, sha256, last_record, "
                            "imported, updated, skipped, errors, status, saved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
                            "ON CONFLICT (dataset_id) DO UPDATE SET job_id=excluded.job_id, path=excluded.path, "
                            "sha256=excluded.sha256, last_record=excluded.last_record, imported=excluded.imported, "
                            "updated=excluded.updated, skipped=excluded.skipped, errors=excluded.errors, "
                            "status=excluded.status, saved_at=excluded.saved_at",
                            (dataset_id, self.job_id, self.source_id, url, validator, last,
                             counts["imported"], counts["updated"], counts["skipped"], counts["errors"],
                             jobs.RUNNING, database.now()))
                        registry.set_dataset(self.conn, dataset_id, status=registry.PARTIAL)
                        jobs.update(self.conn, self.job_id, stage="streaming and importing",
                                    current_record=last, done=last,
                                    imported=counts["imported"], updated=counts["updated"],
                                    skipped=counts["skipped"], errors=counts["errors"])
                    self.tick(force=True, current_record=last, done=last,
                              imported=counts["imported"], updated=counts["updated"],
                              skipped=counts["skipped"], errors=counts["errors"])

                try:
                    for item in json_records(response, reader):
                        number += 1
                        if number <= start_record:
                            continue
                        batch.append((number, item))
                        if len(batch) >= self.config.get("imports", "batch_size"):
                            commit(batch)
                            batch = []
                    if batch:
                        commit(batch)
                except FatalImportError as exc:
                    if "ends unexpectedly" in str(exc):
                        raise ConnectionError(str(exc)) from exc
                    raise
                if number < start_record:
                    raise FetchError("feed has fewer records than the saved checkpoint")
                with transaction(self.conn):
                    registry.set_dataset(self.conn, dataset_id, status=registry.IMPORTED, record_count=number)
                    self.conn.execute("UPDATE checkpoints SET status = ?, saved_at = ? WHERE dataset_id = ?",
                                      (jobs.COMPLETED, database.now(), dataset_id))
                    self.conn.execute("UPDATE sources SET last_sync = ? WHERE id = ?",
                                      (database.now(), self.source_id))
                return version

        return self.client.retrying(url, consume)

    def _file(self):
        url = self.options.get("url") or self.adapter.fetch_url
        filename = slug(urlsplit(url).path.rsplit("/", 1)[-1])
        fmt = detect_format(filename)[0]
        stem, dot, suffix = filename.partition(".")
        version = self.params["started"]
        destination = self.archive / f"{stem}-{version}{dot}{suffix}"
        self._download(url, destination)
        self._register(destination, filename, version, fmt)
        return version

    def _openalex(self):
        base = self.adapter.fetch_url
        manifest = json.loads(self.client.get(base + "manifest.json"))
        since, chosen = self.options.get("since", ""), []
        for entry in manifest["files"]:
            match = re.search(r"/works/updated_date=(\d{4}-\d\d-\d\d)/(part_\d+)\.gz$", entry["url"])
            if not match:
                raise FetchError(f"unexpected entry in manifest: {entry['url']}")
            day, part = match.groups()
            if day >= since:
                chosen.append((day, part, int(entry["meta"]["content_length"])))
        chosen.sort()

        def registered(day, part, size):
            row = self.conn.execute(
                "SELECT path, size_bytes FROM datasets WHERE source_id = ? AND name = ? AND version = ''",
                (self.source_id, f"works/{day}/{part}")).fetchone()
            return bool(row) and row["size_bytes"] == size and Path(row["path"]).is_file()

        pending = [c for c in chosen if not registered(*c)]
        self.unchanged = len(chosen) - len(pending)
        pending = pending[:self.options.get("max_files") or None]
        whole = sum(size for *_, size in pending)
        self.check_space(whole)
        done = 0
        for day, part, size in pending:
            destination = self.archive / f"works-{day}-{part}.jsonl.gz"
            self._download(f"{base}updated_date={day}/{part}.gz", destination, done, whole)
            if destination.stat().st_size != size:
                destination.unlink()
                raise FetchError(f"{day}/{part} does not match the manifest size")
            self._register(destination, f"works/{day}/{part}", "", "jsonl")
            done += size
        return max((day for day, *_ in pending), default=since or None)

    def _paged(self, name, suffix, fmt, header, footer, page):
        """Collect API pages into one gzip file, one member per page.

        page(token) returns (bytes, next_token, records, total). The state file
        records the committed length, so a resume truncates any half page.
        """
        version = self.params["started"]
        destination = self.archive / f"{slug(name)}-{version}.{suffix}.gz"
        part = Path(f"{destination}.part")
        state_path = Path(f"{destination}.state")
        self.partials.append(destination)
        state = json.loads(state_path.read_text()) if state_path.exists() and part.exists() else None
        if state is None:
            part.write_bytes(gzip.compress(header) if header else b"")
            state = {"token": None, "size": part.stat().st_size, "records": 0, "done": False}
        os.truncate(part, state["size"])
        while not state["done"]:
            self.tick(stage="harvesting", current_record=state["records"])
            data, token, count, total = page(state["token"])
            self.check_space(len(data))
            with open(part, "ab") as handle:
                if count:
                    handle.write(gzip.compress(data))
                handle.flush()
                os.fsync(handle.fileno())
            state = {"token": token, "size": part.stat().st_size, "records": state["records"] + count,
                     "done": token is None}
            temporary = Path(f"{state_path}.tmp")
            temporary.write_text(json.dumps(state))
            temporary.replace(state_path)
            self.tick(force=True, current_record=state["records"], done=state["records"], total=total)
            if not state["done"]:
                self.wait(self.config.get("fetch", "request_delay_seconds"))
        if footer:
            with open(part, "ab") as handle:
                handle.write(gzip.compress(footer))
        part.replace(destination)
        state_path.unlink()
        if state["records"]:
            self._register(destination, name, version, fmt)
        else:
            destination.unlink()

    def _oai(self):
        since, until, group = (self.options.get(k) for k in ("since", "until", "set"))
        name = "-".join(filter(None, ("oai", group, since and f"since-{since}", until and f"until-{until}")))

        def page(token):
            if token:
                query = {"verb": "ListRecords", "resumptionToken": token}
            else:
                query = {"verb": "ListRecords", "metadataPrefix": self.adapter.oai_prefix,
                         "from": since, "until": until, "set": group}
            data = self.client.get(self.adapter.fetch_url + "?" + urlencode(
                {k: v for k, v in query.items() if v}))
            EntityGuard().feed(data)
            root = ElementTree.fromstring(data)
            ns = root.tag.partition("}")[0] + "}" if root.tag.startswith("{") else ""
            error = root.find(f"{ns}error")
            if error is not None:
                code = error.get("code")
                if code == "noRecordsMatch":
                    return b"", None, 0, None
                if code == "badResumptionToken":
                    self._restart(name)
                raise FetchError(f"OAI-PMH error {code}: {error.text}")
            listing = root.find(f"{ns}ListRecords")
            if listing is None:
                raise FetchError("response is not an OAI-PMH record list")
            records = listing.findall(f"{ns}record")
            next_token = listing.find(f"{ns}resumptionToken")
            size = next_token.get("completeListSize", "") if next_token is not None else ""
            return (b"".join(ElementTree.tostring(r) for r in records),
                    (next_token.text or "").strip() or None if next_token is not None else None,
                    len(records), int(size) if size.isdigit() else None)

        self._paged(name, "xml", "xml", b"<harvest>\n", b"</harvest>\n", page)
        return until or self.params["started"]

    def _crossref(self):
        since, until, extra = (self.options.get(k) for k in ("since", "until", "filter"))
        filters = ",".join(filter(None, (since and f"from-index-date:{since}",
                                         until and f"until-index-date:{until}", extra)))
        name = f"works:{filters}"

        def page(token):
            url = self.adapter.fetch_url + "?" + urlencode(
                {"filter": filters, "rows": 1000, "cursor": token or "*"})
            try:
                message = json.loads(self.client.get(url))["message"]
            except FetchError as exc:
                if token and exc.status in (400, 404):  # cursors expire
                    self._restart(name)
                raise
            items = message["items"]
            body = "".join(json.dumps(item) + "\n" for item in items).encode()
            more = len(items) == 1000 and message.get("next-cursor")
            return body, message["next-cursor"] if more else None, len(items), message.get("total-results")

        self._paged(name, "jsonl", "jsonl", b"", b"", page)
        return until or self.params["started"]

    def _openlibrary(self):
        query = self.options["filter"]
        fields = "key,title,subtitle,author_name,first_publish_year,isbn,language,publisher,ebook_access"

        def page(token):
            offset = token or 0
            data = json.loads(self.client.get(self.adapter.fetch_url + "?" + urlencode(
                {"q": query, "fields": fields, "limit": OPENLIBRARY_PAGE, "offset": offset})))
            items, total = data["docs"], data["numFound"]
            if total > OPENLIBRARY_MAX:
                raise FetchError(f"query matches {total:,} works, above {OPENLIBRARY_MAX:,}; narrow it")
            body = "".join(json.dumps(item) + "\n" for item in items).encode()
            reached = offset + len(items)
            return body, reached if items and reached < total else None, len(items), total

        self._paged(f"search:{query}", "jsonl", "jsonl", b"", b"", page)
        return self.params["started"]

    def _restart(self, name):
        discard_partial(self.partials[-1])
        Path(f"{self.partials[-1]}.state").unlink(missing_ok=True)
        raise FetchError("the server expired the continuation token; resume the job to start this "
                         "harvest again")


def run_fetch(conn, config, job_id, on_progress=None, should_stop=None):
    return FetchRun(conn, config, job_id, on_progress, should_stop).run()
