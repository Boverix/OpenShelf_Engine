"""The import engine. Interfaces call this; it knows nothing about them.

Each batch commits its records, errors, job counters and checkpoint in one
transaction, so a crash at any point loses at most the uncommitted batch, which
is read again on resume.
"""

import logging
import time
from pathlib import Path

from . import database, jobs, resources
from .adapters import get_adapter
from .catalog import inspector, registry
from .database import now, transaction
from .errors import OpenShelfError, ResourceError
from .importers import FatalImportError, RecordError, open_reader
from .metadata.store import upsert_many, withdraw
from .models import Deleted

log = logging.getLogger("openshelf.import")
COUNTERS = ("imported", "updated", "skipped", "errors")


def create_import(conn, dataset_id):
    dataset = registry.get_dataset(conn, dataset_id)
    if not dataset["path"]:
        raise OpenShelfError(f"dataset {dataset_id} has no local file; register one first")
    open_job = conn.execute(
        "SELECT id FROM jobs WHERE type = 'import' AND dataset_id = ? AND status NOT IN (?,?) "
        "ORDER BY id DESC LIMIT 1", (dataset_id, jobs.COMPLETED, jobs.CANCELLED)).fetchone()
    if open_job:
        return open_job["id"]
    return jobs.create(conn, "import", dataset["source_id"], dataset_id, "queued")


class ImportRun:
    def __init__(self, conn, config, job_id, on_progress=None, should_stop=None):
        self.conn, self.config, self.job_id = conn, config, job_id
        self.on_progress = on_progress or (lambda job: None)
        self.should_stop = should_stop or (lambda: False)
        self.throttle = jobs.Throttle(config.get("progress", "update_interval_seconds"))

    def run(self):
        """Run or resume the job and return its final state."""
        job = jobs.get(self.conn, self.job_id)
        if job["type"] != "import":
            raise OpenShelfError(f"job {self.job_id} is not an import")
        jobs.claim(self.conn, self.job_id)
        lock = jobs.ImportLock(self.config)
        try:
            while not lock.acquire():
                if self._stop_requested():
                    return self._stop()
                self._notify()
                time.sleep(1)
            return self._run_locked()
        finally:
            lock.release()

    def _notify(self, force=False):
        if self.throttle.ready() or force:
            self.on_progress(jobs.get(self.conn, self.job_id))

    def _stop_requested(self):
        action = jobs.get(self.conn, self.job_id)["requested_action"]
        return action or ("pause" if self.should_stop() else None)

    def _stop(self):
        state = jobs.CANCELLED if self._stop_requested() == "cancel" else jobs.PAUSED
        return self._finish(state, None)

    def _finish(self, status, message, dataset_status=None):
        with transaction(self.conn):
            job = jobs.get(self.conn, self.job_id)
            jobs.update(self.conn, self.job_id, status=status, message=message,
                        requested_action=None, eta_seconds=None)
            self.conn.execute("UPDATE checkpoints SET status = ? WHERE dataset_id = ?",
                              (status, job["dataset_id"]))
            if dataset_status:
                registry.set_dataset(self.conn, job["dataset_id"], status=dataset_status)
        log.info("job %s %s %s", self.job_id, status, message or "")
        self._notify(force=True)
        return jobs.get(self.conn, self.job_id)

    def _run_locked(self):
        try:
            return self._import()
        except ResourceError as exc:
            return self._finish(jobs.WAITING, str(exc))
        except (FatalImportError, OpenShelfError, OSError, database.Error) as exc:
            log.error("job %s failed: %s", self.job_id, exc)
            return self._finish(jobs.FAILED, str(exc))
        except BaseException as exc:
            self._finish(jobs.FAILED, f"unexpected {type(exc).__name__}: {exc}")
            raise

    def _import(self):
        conn, config = self.conn, self.config
        job = jobs.get(conn, self.job_id)
        dataset = registry.get_dataset(conn, job["dataset_id"])
        if dataset["source_id"] == "annas-archive":
            raise OpenShelfError("Anna's Archive torrent feeds must use 'catalog fetch annas-archive'; "
                                 "they are not bibliographic import files")
        adapter = get_adapter(dataset["source_id"])
        path = Path(dataset["path"])

        with transaction(conn):
            jobs.update(conn, self.job_id, status=jobs.VERIFYING, stage="verifying checksum")
        self._notify(force=True)

        def hashing(done, total):
            if self.throttle.ready():
                with transaction(conn):
                    jobs.update(conn, self.job_id, done=done, total=total)
                self.on_progress(jobs.get(conn, self.job_id))

        if inspector.file_sha256(path, hashing) != dataset["sha256"]:
            raise OpenShelfError("file changed since it was registered; register it again")
        resources.require_import_capacity(config, conn)

        counts = dict.fromkeys(COUNTERS, 0)
        start_record = 0
        checkpoint = conn.execute("SELECT * FROM checkpoints WHERE dataset_id = ?", (dataset["id"],)).fetchone()
        if (checkpoint and checkpoint["sha256"] == dataset["sha256"]
                and checkpoint["status"] != jobs.COMPLETED and config.get("imports", "resume_enabled")):
            start_record = checkpoint["last_record"]
            counts = {name: checkpoint[name] for name in COUNTERS}

        reader = open_reader(path, dataset["format"], config.get("imports", "max_record_mb") * 1024 * 1024,
                             adapter.record_tags)
        batch_size = min(config.get("imports", "batch_size"), config.get("imports", "checkpoint_interval"))
        base_elapsed, began = job["elapsed_seconds"], time.monotonic()
        errors_at_start = counts["errors"]
        with transaction(conn):
            jobs.update(conn, self.job_id, status=jobs.RUNNING,
                        stage="skipping to checkpoint" if start_record else "importing",
                        current_record=start_record, done=0, total=reader.total_bytes, **counts)
            registry.set_dataset(conn, dataset["id"], status=registry.PARTIAL)
        self._notify(force=True)

        number, batch, resumed_bytes = 0, [], None
        for item in reader:
            number += 1
            if number <= start_record:
                if number % batch_size == 0:
                    if self._stop_requested():
                        return self._stop()
                    if self.throttle.ready():
                        with transaction(conn):
                            jobs.update(conn, self.job_id, done=reader.position)
                        self.on_progress(jobs.get(conn, self.job_id))
                continue
            if resumed_bytes is None:
                resumed_bytes, began_import = reader.position if start_record else 0, time.monotonic()
            batch.append((number, item))
            if len(batch) < batch_size:
                continue
            state = self._commit(dataset, adapter, batch, counts, reader, start_record,
                                 base_elapsed, began, began_import, resumed_bytes)
            batch = []
            self._notify()
            processed = state - start_record
            new_errors = counts["errors"] - errors_at_start
            if (processed >= config.get("imports", "error_check_min_records")
                    and new_errors > processed * config.get("imports", "max_error_ratio")):
                return self._finish(jobs.PAUSED, f"error threshold: {new_errors} of {processed} records failed; "
                                                 "check the source and format before resuming")
            if self._stop_requested():
                return self._stop()
            resources.require_import_capacity(config, conn)

        if number < start_record:
            raise OpenShelfError("file has fewer records than the checkpoint")
        if batch:
            self._commit(dataset, adapter, batch, counts, reader, start_record,
                         base_elapsed, began, began_import, resumed_bytes)
        if number and counts["errors"] == number:
            with transaction(conn):  # a retry must read the records again
                conn.execute("DELETE FROM checkpoints WHERE dataset_id = ?", (dataset["id"],))
            return self._finish(jobs.FAILED, "every record failed; wrong source or format?")
        if dataset["source_id"] in {"libgen", "zlibrary", "custom"}:
            # Manifests may have been imported before the bibliographic export.
            from .catalog.torrent_manifests import refresh_candidate_links
            refresh_candidate_links(conn)
        with transaction(conn):
            jobs.update(conn, self.job_id, stage="complete", done=reader.total_bytes)
            registry.set_dataset(conn, dataset["id"], record_count=number)
            conn.execute("UPDATE datasets SET status = ? WHERE source_id = ? AND name = ? AND id != ? "
                         "AND status = ?", (registry.OUTDATED, dataset["source_id"], dataset["name"],
                                            dataset["id"], registry.IMPORTED))
            conn.execute("UPDATE sources SET last_sync = ? WHERE id = ?", (now(), dataset["source_id"]))
        return self._finish(jobs.COMPLETED, None, registry.IMPORTED)

    def _commit(self, dataset, adapter, batch, counts, reader, start_record,
                base_elapsed, began, began_import, resumed_bytes):
        conn = self.conn
        max_logged = self.config.get("imports", "max_logged_errors")
        updated = dict(counts)
        with transaction(conn, exclusive=True):
            failures, ready = [], []

            def store():
                """Write the records gathered so far, so that deletions keep file order."""
                outcomes = upsert_many(conn, dataset["source_id"], dataset["id"], [(r, i) for _, r, i in ready])
                for (number, _, _), outcome in zip(ready, outcomes):
                    if isinstance(outcome, Exception):
                        failures.append((number, RecordError(type(outcome).__name__, str(outcome))))
                    else:
                        updated[outcome] += 1
                ready.clear()

            for number, item in batch:
                if isinstance(item, RecordError):
                    failures.append((number, item))
                    continue
                try:
                    record = adapter.normalize(item)
                except MemoryError:
                    raise
                except Exception as exc:
                    failures.append((number, RecordError(type(exc).__name__, str(exc))))
                    continue
                if record is None:
                    updated["skipped"] += 1
                elif isinstance(record, Deleted):
                    store()
                    removed = withdraw(conn, dataset["source_id"], record.external_id)
                    updated["updated" if removed else "skipped"] += 1
                else:
                    ready.append((number, record, item))
            store()
            for number, error in sorted(failures, key=lambda f: f[0]):
                updated["errors"] += 1
                if updated["errors"] <= max_logged:
                    conn.execute(
                        "INSERT INTO import_errors (job_id, source_id, dataset, record_number, category, "
                        "description, created_at) VALUES (?,?,?,?,?,?,?)",
                        (self.job_id, dataset["source_id"], dataset["name"], number,
                         error.category, error.description.replace("\x00", ""), now()))
            last = batch[-1][0]
            position = reader.position
            seconds = max(time.monotonic() - began_import, 0.001)
            speed = (last - start_record) / seconds
            read = position - resumed_bytes
            eta = seconds * (reader.total_bytes - position) / read if read > 0 else None
            jobs.update(conn, self.job_id, stage="importing", current_record=last, done=position,
                        speed=speed, eta_seconds=eta,
                        elapsed_seconds=base_elapsed + time.monotonic() - began, **updated)
            conn.execute(
                "INSERT INTO checkpoints (dataset_id, job_id, source_id, path, sha256, last_record, "
                "imported, updated, skipped, errors, status, saved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT (dataset_id) DO UPDATE SET job_id = excluded.job_id, path = excluded.path, "
                "sha256 = excluded.sha256, last_record = excluded.last_record, imported = excluded.imported, "
                "updated = excluded.updated, skipped = excluded.skipped, errors = excluded.errors, "
                "status = excluded.status, saved_at = excluded.saved_at",
                (dataset["id"], self.job_id, dataset["source_id"], dataset["path"], dataset["sha256"], last,
                 *(updated[n] for n in COUNTERS), jobs.RUNNING, now()))
        counts.update(updated)
        return last


def run_import(conn, config, job_id, on_progress=None, should_stop=None):
    return ImportRun(conn, config, job_id, on_progress, should_stop).run()
