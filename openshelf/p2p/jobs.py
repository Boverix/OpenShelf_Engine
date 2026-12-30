"""Publishing and syncing as jobs, so they report progress and can be stopped."""

import json
import logging
import time

from .. import database, jobs
from ..database import transaction
from ..errors import OpenShelfError, ResourceError
from . import peers, publish, sync

log = logging.getLogger("openshelf.p2p")
TYPES = ("publish", "sync")


class _Stopped(Exception):
    pass


def create(conn, job_type, peer_id=None):
    job_id = jobs.create(conn, job_type, stage="queued")
    with transaction(conn):
        jobs.update(conn, job_id, params=json.dumps({"peer": peer_id}))
    return job_id


def create_syncs(conn):
    """One sync job for every friend who is not blocked."""
    return [create(conn, "sync", p["id"]) for p in peers.listing(conn) if p["level"] != "blocked"]


def run(conn, config, job_id, on_progress=None, should_stop=None):
    job = jobs.get(conn, job_id)
    if job["type"] not in TYPES:
        raise OpenShelfError(f"job {job_id} is not a sharing job")
    jobs.claim(conn, job_id)
    params = json.loads(job["params"])
    on_progress = on_progress or (lambda j: None)
    should_stop = should_stop or (lambda: False)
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
        return bool(should_stop() or jobs.get(conn, job_id)["requested_action"])

    def stopped():
        cancelled = jobs.get(conn, job_id)["requested_action"] == "cancel"
        return finish(jobs.CANCELLED if cancelled else jobs.PAUSED, None)

    lock = jobs.ImportLock(config, f"{job['type']}.lock")
    try:
        while not lock.acquire():
            if stopping():
                return stopped()
            time.sleep(1)
        write(status=jobs.RUNNING, stage="publishing" if job["type"] == "publish" else "syncing")
        on_progress(jobs.get(conn, job_id))
        if job["type"] == "publish":
            def tick(total):
                write(current_record=total)
                on_progress(jobs.get(conn, job_id))
                if stopping():
                    raise _Stopped

            total, segments = publish.publish(conn, config, tick)
            return finish(jobs.COMPLETED, f"published {total} changes in {segments} segments",
                          stage="complete", current_record=total)

        def progress(done, total, counts):
            write(done=done, total=total, current_record=sum(counts.values()), **counts)
            on_progress(jobs.get(conn, job_id))

        counts, message = sync.sync(conn, config, params["peer"], progress, stopping)
        if message is None:
            return stopped()
        return finish(jobs.COMPLETED, message, stage="complete", **counts)
    except _Stopped:
        return stopped()
    except ResourceError as exc:
        return finish(jobs.WAITING, str(exc))
    except (OpenShelfError, OSError, EOFError, database.Error) as exc:
        return finish(jobs.FAILED, str(exc))
    except Exception as exc:  # a friend's data must never leave a job stuck
        log.exception("job %s", job_id)
        return finish(jobs.FAILED, f"unexpected {type(exc).__name__}: {exc}")
    finally:
        lock.release()
