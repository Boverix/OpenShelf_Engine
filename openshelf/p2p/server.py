"""Serves this node's signed feed, and mirrored ones, to friends. Read only."""

import http.server
import logging
import re
import signal

from .. import __version__, database
from ..errors import OpenShelfError
from . import keys, peers

log = logging.getLogger("openshelf.feed")
PATHS = re.compile(r"/(?:mirrors/([0-9a-f]{32})/)?(?:feed\.json|segments/\d{6,9}\.jsonl\.gz)")


def create_server(config, host, port):
    keys.private_key(config)
    root = config.path("p2p", "dir") / "feed"

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = f"OpenShelfFeed/{__version__}"
        sys_version = ""
        timeout = 60

        def still_shared(self, fingerprint):
            try:
                conn = database.connect(config)
                try:
                    return peers.mirrored(conn, fingerprint)
                finally:
                    conn.close()
            except (OpenShelfError, database.Error) as exc:
                log.warning("cannot check the mirrored friend: %s", exc)
                return False

        def do_GET(self):
            path = root / self.path.lstrip("/")
            found = PATHS.fullmatch(self.path)
            if not found or not path.is_file() or (found[1] and not self.still_shared(found[1])):
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(path.stat().st_size))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            with open(path, "rb") as handle:
                while chunk := handle.read(1 << 16):
                    self.wfile.write(chunk)

        def log_message(self, template, *args):
            log.info("%s %s", self.address_string(), template % args)

    return http.server.ThreadingHTTPServer((host, port), Handler)


def serve(config, host, port, announce):
    server = create_server(config, host, port)

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    announce(f"serving the feed on http://{host}:{server.server_address[1]}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
