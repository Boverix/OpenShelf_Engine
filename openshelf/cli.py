"""Command-line interface."""

import argparse
import json
import logging
import signal
import sqlite3
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler

from . import __version__, database, engine, jobs, progress, resources
from .catalog import fetch, inspector, manifest, registry
from .config import load_config
from .errors import OpenShelfError
from .metadata import deduplicate
from .search import Query, document, search


def say(text):
    print(text, file=sys.stderr, flush=True)


def safe(value):
    """Catalog text is untrusted: keep control sequences off the terminal."""
    return "".join(c if c.isprintable() else " " for c in str(value))


class Live:
    """Progress on stderr: rewritten in place on a terminal, one line each otherwise."""

    def __init__(self):
        self.tty = sys.stderr.isatty()
        self.open = False

    def __call__(self, text):
        if self.tty:
            sys.stderr.write("\r\x1b[K" + text)
            sys.stderr.flush()
            self.open = True
        else:
            say(text)

    def end(self):
        if self.open:
            sys.stderr.write("\n")
            self.open = False


def byte_progress(label, interval):
    live, throttle = Live(), jobs.Throttle(interval)

    def update(done, total):
        if throttle.ready() or done >= total:
            live(f"{label}: {100 * done / max(total, 1):.0f}%")
            if done >= total:
                live.end()

    return update


def build_parser():
    parser = argparse.ArgumentParser(prog="openshelf", description="OpenShelf catalog engine")
    parser.add_argument("--config", help="path to config.yaml")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    commands.add_parser("init", help="create directories and the database")
    commands.add_parser("status", help="show engine, disk and job status")

    catalog = commands.add_parser("catalog", help="inventory and imports").add_subparsers(
        dest="action", required=True)
    catalog.add_parser("list", help="list sources and datasets")
    catalog.add_parser("manifest", help="print the inventory as JSON")
    p = catalog.add_parser("discover", help="record a dataset that is not downloaded yet")
    p.add_argument("source")
    p.add_argument("name")
    p.add_argument("--version", default="")
    p.add_argument("--url")
    p.add_argument("--estimated-bytes", type=int)
    p.add_argument("--status", choices=("discovered", "available", "unavailable"), default="discovered")
    p = catalog.add_parser("inspect", help="describe a source, or sample a file")
    p.add_argument("source")
    p.add_argument("file", nargs="?")
    p.add_argument("--format", choices=("jsonl", "json", "csv", "tsv", "xml"))
    p = catalog.add_parser("register", help="add a local dataset file")
    p.add_argument("source")
    p.add_argument("file")
    p.add_argument("--name")
    p.add_argument("--version", default="")
    p.add_argument("--format", choices=("jsonl", "json", "csv", "tsv", "xml"))
    p.add_argument("--sha256", help="expected checksum")
    p = catalog.add_parser("import", help="import registered datasets of a source")
    p.add_argument("source")
    p.add_argument("--dataset", type=int)
    p = catalog.add_parser("fetch", help="download or harvest from the source's official endpoint")
    p.add_argument("source")
    p.add_argument("--since", help="YYYY-MM-DD, or 'last' to continue the previous fetch")
    p.add_argument("--until", help="YYYY-MM-DD")
    p.add_argument("--set", help="OAI-PMH set")
    p.add_argument("--filter", help="Crossref filter expression")
    p.add_argument("--max-files", type=int, help="OpenAlex parts to download")
    p.add_argument("--url", help="file to download (custom source)")
    p.add_argument("--import", dest="then_import", action="store_true", help="import what was fetched")
    for name, text in (("pause", "pause a job"), ("resume", "resume a job"), ("cancel", "cancel a job")):
        catalog.add_parser(name, help=text).add_argument("job_id", type=int)
    catalog.add_parser("verify", help="re-check dataset checksums").add_argument("source")

    p = commands.add_parser("search", help="search the local catalog")
    p.add_argument("text", nargs="?")
    for flag in ("title", "author", "publisher", "doi", "isbn", "arxiv", "language", "source"):
        p.add_argument(f"--{flag}")
    p.add_argument("--type", dest="doc_type")
    p.add_argument("--year-from", type=int)
    p.add_argument("--year-to", type=int)
    p.add_argument("--year", type=int)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--json", action="store_true")

    commands.add_parser("show", help="show one document").add_argument("document_id", type=int)

    job = commands.add_parser("jobs", help="job progress").add_subparsers(dest="action", required=True)
    job.add_parser("list")
    job.add_parser("status").add_argument("job_id", type=int)
    job.add_parser("errors").add_argument("job_id", type=int)

    dup = commands.add_parser("duplicates", help="review possible duplicates").add_subparsers(
        dest="action", required=True)
    dup.add_parser("list")
    dup.add_parser("merge").add_argument("candidate_id", type=int)
    dup.add_parser("reject").add_argument("candidate_id", type=int)

    db = commands.add_parser("database", help="maintenance").add_subparsers(dest="action", required=True)
    db.add_parser("check")
    p = db.add_parser("backup")
    p.add_argument("destination", nargs="?")
    return parser


def setup_logging(config):
    handler = RotatingFileHandler(config.path("logging", "directory") / "openshelf.log",
                                  maxBytes=10 * 1024 * 1024, backupCount=5)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger = logging.getLogger("openshelf")
    logger.handlers[:] = [handler]
    logger.setLevel(config.get("logging", "level").upper())


def run_jobs(conn, config, job_ids, then_import=False):
    """Run jobs in the foreground. Ctrl-C or SIGTERM pauses cleanly."""
    stop = []

    def request_stop(signum, frame):
        stop.append(signum)
        say("\nstopping after the current batch...")

    previous = {s: signal.signal(s, request_stop) for s in (signal.SIGINT, signal.SIGTERM)}
    live, code = Live(), 0
    try:
        queue = list(job_ids)
        while queue:
            job_id = queue.pop(0)
            fetching = jobs.get(conn, job_id)["type"] == "fetch"
            runner = fetch.run_fetch if fetching else engine.run_import
            job = runner(conn, config, job_id, lambda j: live(progress.line(j)), lambda: bool(stop))
            live.end()
            say(f"job {job_id}: {job['status']}" + (f" - {safe(job['message'])}" if job["message"] else ""))
            if job["status"] != jobs.COMPLETED:
                code = 1
            elif fetching and then_import:
                queue += [engine.create_import(conn, d) for d in json.loads(job["params"])["datasets"]]
            if stop:
                break
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    return code


def cmd_status(conn, config, args):
    gb = resources.GB
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("documents", "source_records", "files")}
    pending = conn.execute("SELECT COUNT(*) FROM duplicate_candidates WHERE status = 'pending'").fetchone()[0]
    free = resources.free_bytes(config.db_path.parent)
    reserve = config.get("storage", "reserve_gb")
    print(f"Documents:          {counts['documents']:,}")
    print(f"Source records:     {counts['source_records']:,}")
    print(f"File records:       {counts['files']:,}")
    print(f"Pending duplicates: {pending:,}")
    print(f"Database size:      {resources.database_bytes(config) / gb:.3f} of "
          f"{config.get('storage', 'max_database_gb')} GB")
    for label, key, limit in (("Archives", "archive_dir", "max_archives_gb"), ("Documents dir", "document_dir", None)):
        used = resources.directory_bytes(config.path("storage", key)) / gb
        print(f"{label + ':':<20}{used:.3f} GB" + (f" of {config.get('storage', limit)} GB" if limit else ""))
    print(f"Free disk:          {free / gb:.1f} GB (reserve {reserve} GB)"
          + ("  WARNING: below reserve" if free < reserve * gb else ""))
    active = [j for j in jobs.list_jobs(conn, 100) if j["status"] not in jobs.FINISHED]
    for job in active:
        print(progress.line(job))


def cmd_catalog(conn, config, args):
    if args.action == "list":
        for source in registry.list_sources(conn):
            print(f"{source['id']:<15}{source['records']:>12,} records  "
                  f"{source['status'] or 'no datasets':<20}{source['display_name']}")
            for d in registry.datasets(conn, source["id"]):
                size = f"{d['size_bytes']:,} bytes" if d["size_bytes"] is not None else "not downloaded"
                print(f"    dataset {d['id']}: {safe(d['name'])} {safe(d['version'])} [{d['status']}] {size}")
    elif args.action == "manifest":
        print(json.dumps(manifest.build(conn), indent=2))
    elif args.action == "discover":
        dataset_id = registry.save_dataset(
            conn, args.source, args.name, args.version, url=args.url,
            estimated_bytes=args.estimated_bytes, status=args.status)
        print(f"dataset {dataset_id} recorded as {args.status}")
    elif args.action == "inspect":
        if args.file:
            result = inspector.inspect_file(config, args.source, args.file, args.format)
            result["titles"] = [safe(t) for t in result["titles"][:5]]
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0 if result["usable"] else 1
        source = next((s for s in registry.list_sources(conn) if s["id"] == args.source), None)
        if not source:
            raise OpenShelfError(f"unknown source {args.source!r}")
        for key, value in source.items():
            if value not in (None, ""):
                print(f"{key + ':':<18}{value}")
    elif args.action == "register":
        dataset_id = inspector.register_file(
            conn, config, args.source, args.file, args.name, args.version, args.format, args.sha256,
            byte_progress("checksum", config.get("progress", "update_interval_seconds")))
        print(f"dataset {dataset_id} registered; import with: openshelf catalog import {args.source}")
    elif args.action == "import":
        if args.dataset:
            chosen = [registry.get_dataset(conn, args.dataset)]
            if chosen[0]["source_id"] != args.source:
                raise OpenShelfError(f"dataset {args.dataset} does not belong to {args.source}")
        else:
            chosen = [d for d in registry.datasets(conn, args.source) if d["path"] and d["status"] in
                      (registry.DOWNLOADED, registry.VERIFIED, registry.PARTIAL)]
        if not chosen:
            raise OpenShelfError(f"nothing to import for {args.source!r}; register a file first, "
                                 "or name one with --dataset to import it again")
        return run_jobs(conn, config, [engine.create_import(conn, d["id"]) for d in chosen])
    elif args.action == "fetch":
        job_id = fetch.create_fetch(
            conn, args.source, since=args.since, until=args.until, set=args.set, filter=args.filter,
            max_files=args.max_files, url=args.url)
        say(f"fetch job {job_id}")
        return run_jobs(conn, config, [job_id], args.then_import)
    elif args.action in ("pause", "cancel"):
        print(jobs.request(conn, args.job_id, args.action))
    elif args.action == "resume":
        return run_jobs(conn, config, [args.job_id])
    elif args.action == "verify":
        chosen = [d for d in registry.datasets(conn, args.source) if d["path"]]
        if not chosen:
            raise OpenShelfError(f"no local datasets for {args.source!r}")
        code = 0
        for d in chosen:
            ok, message = inspector.verify(
                conn, d, byte_progress(f"dataset {d['id']}", config.get("progress", "update_interval_seconds")))
            print(f"dataset {d['id']}: {'OK' if ok else 'FAILED'} - {message}")
            code |= not ok
        return code
    return 0


def cmd_search(conn, config, args):
    query = Query(args.text, args.title, args.author, args.publisher, args.doi, args.isbn, args.arxiv,
                  args.year_from or args.year, args.year_to or args.year, args.language, args.doc_type, args.source)
    live, throttle = Live(), jobs.Throttle(config.get("progress", "update_interval_seconds"))
    throttle.ready()
    started = datetime.now()

    def tick():
        if throttle.ready():
            live(f"searching local catalog... {(datetime.now() - started).seconds}s")

    say(f"search started (scope: {args.source or 'all local sources'})")
    found = search(conn, query, args.limit, args.offset, tick)
    live.end()
    say(f"search complete: {found['total']:,} results, showing {len(found['results'])}")
    if args.json:
        print(json.dumps(found, indent=2, ensure_ascii=False))
        return
    for r in found["results"]:
        print(safe(f"[{r['id']}] {r['title']}"))
        details = [r["authors_text"], r["year"], r["language"], r["doc_type"],
                   r["doi"] and f"doi:{r['doi']}", r["isbn"] and f"isbn:{r['isbn']}"]
        print(safe("    " + " | ".join(str(d) for d in details if d)))
        print(f"    sources: {', '.join(r['sources'])}")


def cmd_jobs(conn, config, args):
    if args.action == "list":
        for job in jobs.list_jobs(conn):
            print(progress.line(job))
        return
    job = jobs.get(conn, args.job_id)
    if args.action == "status":
        dataset = registry.get_dataset(conn, job["dataset_id"])["name"] if job["dataset_id"] else None
        print(safe_block(progress.report(job, job["source_id"], dataset)))
    else:
        for row in conn.execute("SELECT * FROM import_errors WHERE job_id = ? ORDER BY id LIMIT 100",
                                (args.job_id,)):
            print(safe(f"record {row['record_number']}: {row['category']}: {row['description']}"))


def safe_block(text):
    return "\n".join(safe(line) for line in text.split("\n"))


def cmd_duplicates(conn, config, args):
    if args.action == "list":
        for c in deduplicate.pending(conn):
            print(safe(f"{c['id']}: [{c['document_a']}] {c['title_a']}  ~  [{c['document_b']}] "
                       f"{c['title_b']}  ({c['reason']})"))
    elif args.action == "merge":
        keep, gone = deduplicate.merge(conn, args.candidate_id)
        print(f"merged document {gone} into {keep}")
    else:
        deduplicate.reject(conn, args.candidate_id)
        print("rejected")


def cmd_database(conn, config, args):
    if args.action == "check":
        say("checking database integrity (this can take several minutes)...")
        problems = database.check(conn)
        print("\n".join(problems) if problems else "database OK")
        return 1 if problems else 0
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    destination = (config.base_dir / args.destination if args.destination
                   else config.path("storage", "backup_dir") / f"openshelf-{stamp}.db")
    if destination.exists():
        raise OpenShelfError(f"refusing to overwrite {destination}")
    resources.require_space(config, destination.parent, resources.database_bytes(config))
    update = byte_progress("backup", config.get("progress", "update_interval_seconds"))
    database.backup(conn, destination, lambda status, remaining, total: update(total - remaining, total))
    print(f"backup written to {destination}")


def main(argv=None):
    args = build_parser().parse_args(argv)
    conn = None
    try:
        config = load_config(args.config)
        if args.command == "init":
            conn = database.initialize(config)
            registry.sync_sources(conn)
            print(f"initialized {config.db_path}")
            return 0
        conn = database.connect(config)
        setup_logging(config)
        jobs.recover_interrupted(conn, config)
        if args.command == "show":
            print(json.dumps(document(conn, args.document_id), indent=2, ensure_ascii=False))
            return 0
        handler = {"status": cmd_status, "catalog": cmd_catalog, "search": cmd_search, "jobs": cmd_jobs,
                   "duplicates": cmd_duplicates, "database": cmd_database}[args.command]
        return handler(conn, config, args) or 0
    except (OpenShelfError, OSError, sqlite3.Error) as exc:
        say(f"error: {exc}")
        return 2
    except KeyboardInterrupt:
        say("interrupted")
        return 130
    finally:
        if conn is not None:
            conn.close()
