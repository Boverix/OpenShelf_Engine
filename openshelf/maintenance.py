"""Database backup and integrity check as jobs, so they report progress."""

import json
import logging
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from . import database, jobs, resources
from .database import transaction
from .errors import OpenShelfError, ResourceError

log = logging.getLogger("openshelf.maintenance")

TYPES = ("backup", "check")
PREFIX = "openshelf-"


class _Stopped(Exception):
    pass


def create(conn, job_type, destination=None, keep=None):
    job_id = jobs.create(conn, job_type, stage="queued")
    with transaction(conn):
        jobs.update(conn, job_id, params=json.dumps({"destination": destination, "keep": keep}))
    return job_id


def rotate(directory, keep):
    """Delete all but the newest `keep` automatically named backups."""
    backups = sorted(directory.glob(PREFIX + "????????-??????*.db"), reverse=True)
    for old in backups[keep:]:
        old.unlink()
    return len(backups[keep:])


def run(conn, config, job_id, on_progress=None, should_stop=None):
    job = jobs.get(conn, job_id)
    if job["type"] not in TYPES:
        raise OpenShelfError(f"job {job_id} is not a maintenance job")
    jobs.claim(conn, job_id)
    params = json.loads(job["params"])
    on_progress = on_progress or (lambda j: None)
    should_stop = should_stop or (lambda: False)
    throttle = jobs.Throttle(config.get("progress", "update_interval_seconds"))
    started = time.monotonic()

    def write(**fields):
        with transaction(conn):
            jobs.update(conn, job_id, elapsed_seconds=time.monotonic() - started, **fields)

    def finish(status, message, **fields):
        write(status=status, message=message, requested_action=None, **fields)
        log.info("%s job %s %s %s", job["type"], job_id, status, message or "")
        on_progress(jobs.get(conn, job_id))
        return jobs.get(conn, job_id)

    def stopping():
        if should_stop() or jobs.get(conn, job_id)["requested_action"]:
            raise _Stopped

    locks = [jobs.ImportLock(config, f"{job['type']}.lock")]
    if job["type"] == "check":
        # The search index check takes the write lock for a long time, which
        # would make a running import fail. Wait for imports instead.
        locks.append(jobs.ImportLock(config))
    try:
        for lock in locks:
            while not lock.acquire():
                stopping()
                time.sleep(1)
        if job["type"] == "check":
            write(status=jobs.RUNNING, stage="checking integrity")
            on_progress(jobs.get(conn, job_id))
            problems = database.check(conn)
            if problems:
                return finish(jobs.FAILED, "; ".join(problems[:5]), stage="problems found")
            return finish(jobs.COMPLETED, "database OK", stage="complete")

        automatic = params["destination"] is None
        directory = config.path("storage", "backup_dir")
        directory.mkdir(parents=True, exist_ok=True)
        destination = (directory / f"{PREFIX}{datetime.now():%Y%m%d-%H%M%S}.db" if automatic
                       else config.base_dir / params["destination"])
        if destination.exists():
            raise OpenShelfError(f"refusing to overwrite {destination}")
        resources.require_space(config, destination.parent, resources.database_bytes(config))
        write(status=jobs.RUNNING, stage="copying")

        def copied(status, remaining, total):
            if throttle.ready():
                write(done=total - remaining, total=total)
                on_progress(jobs.get(conn, job_id))
                stopping()

        # A separate connection: progress is written while the copy holds its snapshot.
        source = database.connect(config)
        try:
            database.backup(source, destination, copied)
        finally:
            source.close()
        removed = rotate(directory, params["keep"]) if automatic and params["keep"] else 0
        message = f"backup written to {destination}" + (f"; removed {removed} old" if removed else "")
        return finish(jobs.COMPLETED, message, stage="complete", done=1, total=1)
    except _Stopped:
        cancelled = jobs.get(conn, job_id)["requested_action"] == "cancel"
        return finish(jobs.CANCELLED if cancelled else jobs.PAUSED, None)
    except ResourceError as exc:
        return finish(jobs.WAITING, str(exc))
    except (OpenShelfError, OSError, sqlite3.Error) as exc:
        return finish(jobs.FAILED, str(exc))
    finally:
        for lock in locks:
            lock.release()
