"""Command-line interface."""

import argparse
import json
import logging
import re
import signal
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler

from . import __version__, database, engine, jobs, maintenance, migrate, progress, service, telegram
from .api import server as api_server
from .catalog import fetch, inspector, manifest, registry, torrent_manifests
from .config import load_config
from .errors import OpenShelfError
from .metadata import deduplicate
from .p2p import jobs as p2p_jobs
from .p2p import keys, peers
from .p2p import server as feed_server
from .search import Query, document, search


def say(text):
    print(text, file=sys.stderr, flush=True)


def safe(value):
    """Catalog text is untrusted: keep control sequences off the terminal."""
    return "".join(c if c.isprintable() else " " for c in str(value))


# JSON escapes C0 controls itself; these would still act on a terminal.
TERMINAL_CONTROLS = re.compile("[\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")


def json_text(value):
    """Indented JSON that is safe to print: the same data, with controls escaped."""
    text = json.dumps(value, indent=2, ensure_ascii=False)
    return TERMINAL_CONTROLS.sub(lambda m: f"\\u{ord(m[0]):04x}", text)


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
    p = commands.add_parser("status", help="show engine, disk and job status")
    p.add_argument("--check", action="store_true", help="fail when disk or database limits are close")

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
    p.add_argument("--filter", help="Crossref filter expression, or Open Library search query")
    p.add_argument("--max-files", type=int, help="OpenAlex parts to download")
    p.add_argument("--url", help="file to download (custom source)")
    p.add_argument("--import", dest="then_import", action="store_true", help="import what was fetched")
    for name, text in (("pause", "pause a job"), ("resume", "resume a job"), ("cancel", "cancel a job")):
        catalog.add_parser(name, help=text).add_argument("job_id", type=int)
    catalog.add_parser("verify", help="re-check dataset checksums").add_argument("source")
    tq = catalog.add_parser("torrent", help="search torrent releases and manifest candidates")
    tq_actions = tq.add_subparsers(dest="torrent_action", required=True)
    p = tq_actions.add_parser("search", help="search by BTIH, MD5 candidate or document ID")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--btih", help="canonical 40-character hexadecimal BTIH")
    group.add_argument("--md5", help="32-character MD5 value")
    group.add_argument("--document-id", type=int, help="bibliographic document ID")
    p.add_argument("--limit", type=int, default=50)
    tm = catalog.add_parser("torrent-manifest", help="import and index a .torrent metadata manifest")
    tm_actions = tm.add_subparsers(dest="manifest_action", required=True)
    p = tm_actions.add_parser("import", help="verify and cache a .torrent manifest; never fetch payload files")
    p.add_argument("file")
    p.add_argument("--btih", help="expected BTIH, checked against the manifest info dictionary")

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
    job.add_parser("run", help="run or resume any job").add_argument("job_id", type=int)
    job.add_parser("resume-interrupted", help="restart jobs stopped by a crash or shutdown")

    dup = commands.add_parser("duplicates", help="review possible duplicates").add_subparsers(
        dest="action", required=True)
    dup.add_parser("list")
    dup.add_parser("merge").add_argument("candidate_id", type=int)
    dup.add_parser("reject").add_argument("candidate_id", type=int)

    api = commands.add_parser("api", help="REST API").add_subparsers(dest="action", required=True)
    p = api.add_parser("serve", help="run the API server")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.add_argument("--allow-remote", action="store_true", help="permit a non-loopback address")
    api.add_parser("token", help="print the access token")

    db = commands.add_parser("database", help="maintenance").add_subparsers(dest="action", required=True)
    db.add_parser("check")
    p = db.add_parser("backup")
    p.add_argument("destination", nargs="?")
    p.add_argument("--keep", type=int, help="keep only this many automatic backups")
    db.add_parser("import-sqlite", help="copy an old SQLite database into PostgreSQL").add_argument("path")

    commands.add_parser("telegram", help="run the Telegram bot")

    peer = commands.add_parser("peer", help="share records with trusted friends").add_subparsers(
        dest="action", required=True)
    peer.add_parser("key", help="print this node's public key, to give to friends")
    p = peer.add_parser("add", help="trust a friend")
    p.add_argument("name")
    p.add_argument("url", help="address of the friend's feed")
    p.add_argument("key", help="the friend's public key, received from them directly")
    p.add_argument("--priority", type=int, default=0, help="wins over friends with a lower number")
    peer.add_parser("list")
    peer.add_parser("publish", help="add your new records to your signed feed")
    peer.add_parser("sync", help="pull from friends").add_argument("name", nargs="?")
    p = peer.add_parser("serve", help="serve your feed to friends")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    peer.add_parser("block").add_argument("name")
    peer.add_parser("unblock", help="lift a block and reset the score").add_argument("name")
    peer.add_parser("remove", help="forget a friend and delete their records").add_argument("name")
    peer.add_parser("report", help="mark friends' records of a document as spam").add_argument(
        "document_id", type=int)
    held = peer.add_parser("quarantine", help="records held for review").add_subparsers(dest="decision")
    held.add_parser("accept").add_argument("held_id", type=int)
    held.add_parser("reject").add_argument("held_id", type=int)
    return parser


def setup_logging(config):
    handler = RotatingFileHandler(config.path("logging", "directory") / "openshelf.log",
                                  maxBytes=10 * 1024 * 1024, backupCount=5)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger = logging.getLogger("openshelf")
    for old in logger.handlers:
        old.close()
    logger.handlers[:] = [handler]
    logger.setLevel(config.get("logging", "level").upper())


def run_jobs(conn, config, job_ids):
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
            kind = jobs.get(conn, job_id)["type"]
            fetching = kind == "fetch"
            runner = {"fetch": fetch.run_fetch, "import": engine.run_import, "publish": p2p_jobs.run,
                      "sync": p2p_jobs.run}.get(kind, maintenance.run)
            job = runner(conn, config, job_id, lambda j: live(progress.line(j)), lambda: bool(stop))
            if signal.SIGTERM in stop and job["status"] == jobs.PAUSED:
                # A service stop or shutdown, not a person: restart it at boot.
                with database.transaction(conn):
                    jobs.update(conn, job_id, message=jobs.INTERRUPTED)
            live.end()
            say(f"job {job_id}: {job['status']}" + (f" - {safe(job['message'])}" if job["message"] else ""))
            if job["status"] != jobs.COMPLETED:
                code = 1
            elif fetching:
                params = json.loads(job["params"])
                if params.get("then_import"):
                    queue += [engine.create_import(conn, d) for d in params["datasets"]]
            if stop:
                break
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    return code


def cmd_status(conn, config, args):
    s = service.status(conn, config)
    print(f"Documents:          {s['documents']:,}")
    print(f"Source records:     {s['source_records']:,}")
    print(f"File records:       {s['files']:,}")
    print(f"Pending duplicates: {s['pending_duplicates']:,}")
    print(f"Database size:      {s['database_gb']:.3f} of {s['max_database_gb']} GB")
    print(f"Archives:           {s['archives_gb']:.3f} of {s['max_archives_gb']} GB")
    print(f"Documents dir:      {s['documents_dir_gb']:.3f} GB")
    print(f"Free disk:          {s['free_disk_gb']:.1f} GB (reserve {s['reserve_gb']} GB)"
          + ("  WARNING: below reserve" if s["below_reserve"] else ""))
    for job in s["active_jobs"]:
        print(progress.line(job))
    if args.check:
        problems = []
        if s["below_reserve"]:
            problems.append("free disk is below the reserve")
        if s["database_gb"] > 0.9 * s["max_database_gb"]:
            problems.append("database is above 90% of its limit")
        if problems:
            say("warning: " + "; ".join(problems))
            return 1


def cmd_catalog(conn, config, args):
    if args.action == "list":
        for source in registry.list_sources(conn):
            print(f"{source['id']:<15}{source['records']:>12,} records  "
                  f"{source['status'] or 'no datasets':<20}{source['display_name']}")
            for d in registry.datasets(conn, source["id"]):
                size = f"{d['size_bytes']:,} bytes" if d["size_bytes"] is not None else "not downloaded"
                print(f"    dataset {d['id']}: {safe(d['name'])} {safe(d['version'])} [{d['status']}] {size}")
    elif args.action == "manifest":
        print(json_text(manifest.build(conn)))
    elif args.action == "discover":
        dataset_id = registry.save_dataset(
            conn, args.source, args.name, args.version, url=args.url,
            estimated_bytes=args.estimated_bytes, status=args.status)
        print(f"dataset {dataset_id} recorded as {args.status}")
    elif args.action == "inspect":
        if args.file:
            result = inspector.inspect_file(config, args.source, args.file, args.format)
            result["titles"] = [safe(t) for t in result["titles"][:5]]
            print(json_text(result))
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
        return run_jobs(conn, config, service.prepare_import(conn, args.source, args.dataset))
    elif args.action == "fetch":
        job_id = fetch.create_fetch(
            conn, args.source, since=args.since, until=args.until, set=args.set, filter=args.filter,
            max_files=args.max_files, url=args.url, then_import=args.then_import)
        say(f"fetch job {job_id}")
        return run_jobs(conn, config, [job_id])
    elif args.action in ("pause", "cancel"):
        print(jobs.request(conn, args.job_id, args.action))
    elif args.action == "resume":
        return run_jobs(conn, config, [args.job_id])
    elif args.action == "torrent":
        if not 1 <= args.limit <= 1000:
            raise OpenShelfError("--limit must be between 1 and 1000")
        if args.btih:
            btih = args.btih.lower().removeprefix("urn:btih:")
            if len(btih) != 40 or any(ch not in "0123456789abcdef" for ch in btih):
                raise OpenShelfError("--btih must be a canonical 40-character hexadecimal hash")
            sql = ("SELECT r.btih, r.display_name, r.magnet_link, tf.file_index, tf.path, "
                   "tf.size_bytes, tf.md5_candidate, l.document_id, l.match_method, "
                   "l.confidence, l.verification FROM torrent_releases r "
                   "LEFT JOIN torrent_files tf ON tf.torrent_release_id = r.id "
                   "LEFT JOIN document_torrent_links l ON l.torrent_file_id = tf.id "
                   "WHERE r.btih = ? ORDER BY tf.file_index LIMIT ?")
            params = (btih, args.limit)
        elif args.md5:
            md5 = args.md5.lower()
            if len(md5) != 32 or any(ch not in "0123456789abcdef" for ch in md5):
                raise OpenShelfError("--md5 must be a 32-character hexadecimal hash")
            sql = ("SELECT r.btih, r.display_name, r.magnet_link, tf.file_index, tf.path, "
                   "tf.size_bytes, tf.md5_candidate, l.document_id, l.match_method, "
                   "l.confidence, l.verification FROM torrent_files tf "
                   "JOIN torrent_releases r ON r.id = tf.torrent_release_id "
                   "LEFT JOIN document_torrent_links l ON l.torrent_file_id = tf.id "
                   "WHERE tf.md5_candidate = ? ORDER BY r.btih, tf.file_index LIMIT ?")
            params = (md5, args.limit)
        else:
            sql = ("SELECT r.btih, r.display_name, r.magnet_link, tf.file_index, tf.path, "
                   "tf.size_bytes, tf.md5_candidate, l.document_id, l.match_method, "
                   "l.confidence, l.verification FROM document_torrent_links l "
                   "JOIN torrent_files tf ON tf.id = l.torrent_file_id "
                   "JOIN torrent_releases r ON r.id = tf.torrent_release_id "
                   "WHERE l.document_id = ? ORDER BY r.btih, tf.file_index LIMIT ?")
            params = (args.document_id, args.limit)
        rows = conn.execute(sql, params).fetchall()
        print(json.dumps([dict(zip(row.keys(), row)) for row in rows], indent=2, ensure_ascii=False))
    elif args.action == "torrent-manifest":
        result = torrent_manifests.import_manifest(conn, args.file, args.btih)
        print(json.dumps(result, indent=2))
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
        print(json_text(found))
        return
    for r in found["results"]:
        print(safe(f"[{r['id']}] {r['title']}"))
        details = [r["authors_text"], r["year"], r["language"], r["doc_type"],
                   r["doi"] and f"doi:{r['doi']}", r["isbn"] and f"isbn:{r['isbn']}"]
        print(safe("    " + " | ".join(str(d) for d in details if d)))
        print(f"    sources: {', '.join(r['sources'])}")
        for link in r["links"]:
            print(safe(f"    find ({link['access']}): {link['url']}"))


def cmd_jobs(conn, config, args):
    if args.action == "run":
        return run_jobs(conn, config, [args.job_id])
    if args.action == "resume-interrupted":
        return run_jobs(conn, config, jobs.interrupted(conn))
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


def cmd_api(conn, config, args):
    if args.action == "token":
        print(api_server.load_token(config))
    else:
        api_server.serve(config, args.host, args.port, args.allow_remote)


def cmd_peer(conn, config, args):
    action = args.action
    if action == "key":
        print(keys.public_key(config))
    elif action == "add":
        peers.add(conn, args.name, args.url, args.key, args.priority)
        print(f"added {args.name}, fingerprint {keys.fingerprint(args.key)}; pull with: openshelf peer sync")
    elif action == "list":
        for p in peers.listing(conn):
            print(safe(f"{p['name']}: {p['level']} (score {p['score']}), {p['records']:,} records, "
                       f"{p['held']:,} held, last sync {p['last_sync'] or 'never'}, {p['url']}"))
    elif action == "publish":
        return run_jobs(conn, config, [p2p_jobs.create(conn, "publish")])
    elif action == "sync":
        chosen = ([p2p_jobs.create(conn, "sync", peers.get(conn, args.name)["id"])] if args.name
                  else p2p_jobs.create_syncs(conn))
        return run_jobs_all(conn, config, chosen)
    elif action == "serve":
        feed_server.serve(config, args.host or config.get("p2p", "host"),
                          config.get("p2p", "port") if args.port is None else args.port, say)
    elif action in ("block", "unblock", "remove"):
        arguments = (conn, config) if action == "remove" else (conn,)
        getattr(peers, action)(*arguments, peers.get(conn, args.name)["id"])
        print(f"{action}: {args.name}")
    elif action == "report":
        print(f"removed {peers.report(conn, args.document_id)} records and reported the sender")
    elif args.decision:
        peers.decide(conn, args.held_id, args.decision == "accept")
        print(f"{args.decision}ed")
    else:
        for held in peers.quarantine(conn):
            print(safe(f"{held['id']}: from {held['peer']}: {held['record']['title']}  ({held['reason']})"))


def run_jobs_all(conn, config, job_ids):
    """Like run_jobs, but one friend being offline does not stop the others."""
    code = 0
    for job_id in job_ids:
        code |= run_jobs(conn, config, [job_id])
        if jobs.get(conn, job_id)["status"] == jobs.PAUSED:
            break  # stopped by the operator or a shutdown
    return code


def cmd_database(conn, config, args):
    if args.action == "import-sqlite":
        live, throttle = Live(), jobs.Throttle(config.get("progress", "update_interval_seconds"))
        counts = migrate.import_sqlite(
            conn, args.path, lambda n: throttle.ready() and live(f"copied {n:,} records"))
        live.end()
        print(", ".join(f"{v:,} {k}" for k, v in counts.items()))
        return
    if args.action == "check":
        return run_jobs(conn, config, [maintenance.create(conn, "check")])
    if args.keep is not None and args.keep < 1:
        raise OpenShelfError("--keep must be at least 1")
    return run_jobs(conn, config, [maintenance.create(conn, "backup", args.destination, args.keep)])


def main(argv=None):
    args = build_parser().parse_args(argv)
    conn = None
    try:
        config = load_config(args.config)
        if args.command == "init":
            conn = database.initialize(config)
            registry.sync_sources(conn)
            url, schema = database.settings(config)
            print(f"initialized database {database.redacted(url)}, schema {schema}")
            return 0
        conn = database.connect(config)
        setup_logging(config)
        jobs.recover_interrupted(conn, config)
        if args.command == "telegram":
            conn.close()
            conn = None
            telegram.run(config, say)
            return 0
        if args.command == "show":
            print(json_text(document(conn, args.document_id)))
            return 0
        handler = {"status": cmd_status, "catalog": cmd_catalog, "search": cmd_search, "jobs": cmd_jobs,
                   "duplicates": cmd_duplicates, "database": cmd_database, "api": cmd_api, "peer": cmd_peer}[args.command]
        return handler(conn, config, args) or 0
    except (OpenShelfError, OSError, database.Error) as exc:
        say(f"error: {exc}")
        return 2
    except KeyboardInterrupt:
        say("interrupted")
        return 130
    finally:
        if conn is not None:
            conn.close()
