"""Persistent jobs: states, progress, pause/cancel requests, single-importer lock."""

import fcntl
import time

from .database import now, transaction
from .errors import NotFoundError, OpenShelfError

PENDING, QUEUED, RUNNING, PAUSED = "PENDING", "QUEUED", "RUNNING", "PAUSED"
COMPLETED, FAILED, CANCELLED = "COMPLETED", "FAILED", "CANCELLED"
WAITING, VERIFYING = "WAITING_FOR_RESOURCE", "VERIFYING"

ACTIVE = (QUEUED, RUNNING, VERIFYING)
RESUMABLE = (PENDING, PAUSED, FAILED, WAITING)
FINISHED = (COMPLETED, FAILED, CANCELLED)

# Message of a job stopped by a crash or shutdown rather than by a person.
INTERRUPTED = "interrupted; resume to continue"


def create(conn, job_type, source_id=None, dataset_id=None, stage=None):
    stamp = now()
    with transaction(conn):
        return conn.execute(
            "INSERT INTO jobs (type, source_id, dataset_id, status, stage, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?) RETURNING id",
            (job_type, source_id, dataset_id, PENDING, stage, stamp, stamp),
        ).fetchone()[0]


def get(conn, job_id, for_update=False):
    lock = " FOR UPDATE" if for_update else ""
    row = conn.execute("SELECT * FROM jobs WHERE id = ?" + lock, (job_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"no such job: {job_id}")
    return dict(row)


def list_jobs(conn, limit=20):
    return [dict(r) for r in conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]


def unfinished(conn, limit=100):
    marks = ",".join("?" * len(FINISHED))
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM jobs WHERE status NOT IN ({marks}) ORDER BY id DESC LIMIT ?", (*FINISHED, limit))]


def update(conn, job_id, **fields):
    """Write job fields. The caller owns the transaction, if one is open."""
    fields["updated_at"] = now()
    if fields.get("status") == RUNNING:
        conn.execute("UPDATE jobs SET started_at = COALESCE(started_at, ?) WHERE id = ?", (now(), job_id))
    if fields.get("status") in FINISHED:
        fields["finished_at"] = now()
    columns = ", ".join(f"{name} = ?" for name in fields)
    conn.execute(f"UPDATE jobs SET {columns} WHERE id = ?", (*fields.values(), job_id))


def claim(conn, job_id):
    """Atomically move a resumable job to QUEUED, so only one process runs it."""
    with transaction(conn):
        job = get(conn, job_id, for_update=True)
        if job["status"] not in RESUMABLE:
            raise OpenShelfError(f"job {job_id} is {job['status']} and cannot be started")
        update(conn, job_id, status=QUEUED, requested_action=None, message=None, eta_seconds=None)


def interrupted(conn):
    """Ids of jobs to restart after a reboot, oldest first."""
    return [r[0] for r in conn.execute(
        "SELECT id FROM jobs WHERE status = ? AND message = ? ORDER BY id", (PAUSED, INTERRUPTED))]


def request(conn, job_id, action):
    """Ask a job to 'pause' or 'cancel'. Idle jobs change state immediately."""
    with transaction(conn):
        job = get(conn, job_id, for_update=True)
        if job["status"] in (COMPLETED, CANCELLED):
            raise OpenShelfError(f"job {job_id} is already {job['status']}")
        if job["status"] in ACTIVE:
            update(conn, job_id, requested_action=action)
            return f"{action} requested; job {job_id} stops after its current batch"
        state = PAUSED if action == "pause" else CANCELLED
        update(conn, job_id, status=state, requested_action=None, message=None)
        return f"job {job_id} is {state}"


class ImportLock:
    """Exclusive lock so only one heavy import runs at a time.

    The kernel releases it when the process dies, which is how jobs left RUNNING
    by a crash or reboot are detected.
    """

    def __init__(self, config, name="import.lock"):
        self.path = config.db_path.with_name(name)
        self.handle = None

    def acquire(self):
        handle = open(self.path, "a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return False
        self.handle = handle
        return True

    def release(self):
        if self.handle:
            self.handle.close()
            self.handle = None


def recover_interrupted(conn, config):
    """Mark jobs orphaned by a dead process as PAUSED."""
    recovered = 0
    for job_type in ("import", "fetch", "backup", "check", "publish", "sync"):
        lock = ImportLock(config, f"{job_type}.lock")
        if not lock.acquire():
            continue
        try:
            with transaction(conn):
                recovered += conn.execute(
                    "UPDATE jobs SET status = ?, requested_action = NULL, "
                    "message = ?, updated_at = ? "
                    "WHERE type = ? AND status IN (?,?,?)",
                    (PAUSED, INTERRUPTED, now(), job_type, *ACTIVE),
                ).rowcount
        finally:
            lock.release()
    return recovered


class Throttle:
    def __init__(self, seconds):
        self.seconds = seconds
        self.last = 0.0

    def ready(self):
        if time.monotonic() - self.last < self.seconds:
            return False
        self.last = time.monotonic()
        return True
