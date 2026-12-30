"""HTTPS retrieval of catalog datasets: redirect checks, retries, resume, limits."""

import http.client
import ipaddress
import json
import logging
import os
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from .. import __version__
from ..errors import OpenShelfError

log = logging.getLogger("openshelf.fetch")

ALLOWED_SCHEMES = ("https",)
BLOCK = 1 << 16


class FetchError(OpenShelfError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class Stopped(Exception):
    """The operator asked the job to pause or cancel."""


def check_url(url, hosts):
    """Refuse a URL outside the source's hosts; hosts=None means any public host."""
    parts = urlsplit(url)
    if parts.scheme not in ALLOWED_SCHEMES or not parts.hostname or parts.username:
        raise FetchError(f"refusing URL (HTTPS without credentials required): {url}")
    if hosts is not None:
        if parts.hostname not in hosts:
            raise FetchError(f"refusing host {parts.hostname}: not one of {', '.join(sorted(hosts))}")
        return
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(parts.hostname, None)}
    except OSError:
        return  # a proxy may be doing the name resolution
    if not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addresses):
        raise FetchError(f"refusing non-public address for {parts.hostname}")


class _Redirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts):
        self.hosts = hosts

    def redirect_request(self, request, fp, code, message, headers, new_url):
        check_url(new_url, self.hosts)
        return super().redirect_request(request, fp, code, message, headers, new_url)


class Client:
    """One source's HTTP access. wait(seconds) must raise Stopped when asked to."""

    def __init__(self, config, hosts, wait):
        self.hosts = None if hosts is None else set(hosts)
        self.wait = wait
        self.timeout = config.get("fetch", "timeout_seconds")
        self.retries = config.get("fetch", "retries")
        contact = config.get("fetch", "contact")
        self.agent = f"OpenShelf/{__version__}" + (f" (mailto:{contact})" if contact else "")
        self.opener = urllib.request.build_opener(_Redirects(self.hosts))

    def open(self, url, headers=None):
        check_url(url, self.hosts)
        request = urllib.request.Request(url, headers={"User-Agent": self.agent, **(headers or {})})
        return self.opener.open(request, timeout=self.timeout)

    def retrying(self, url, action):
        """Call action(), retrying transient network failures with backoff."""
        for attempt in range(self.retries + 1):
            try:
                return action()
            except urllib.error.HTTPError as exc:
                delay = exc.headers.get("Retry-After", "") if exc.headers else ""
                if exc.code != 429 and exc.code < 500:
                    raise FetchError(f"HTTP {exc.code} from {url}", exc.code) from exc
                error, pause = f"HTTP {exc.code}", int(delay) if delay.isdigit() else 2 ** attempt
            except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError) as exc:
                if "Tunnel connection failed: 403" in str(exc):
                    raise FetchError(f"the network proxy does not allow {urlsplit(url).hostname}") from exc
                error, pause = str(exc), 2 ** attempt
            if attempt == self.retries:
                raise FetchError(f"giving up on {url} after {attempt + 1} attempts: {error}")
            log.warning("retrying %s: %s", url, error)
            self.wait(min(pause, 600))

    def get(self, url, limit=64 * 1024 * 1024):
        """Read a small document (an API page or manifest) into memory."""
        def action():
            with self.open(url) as response:
                data = response.read(limit + 1)
            if len(data) > limit:
                raise FetchError(f"response from {url} exceeds {limit} bytes")
            return data

        return self.retrying(url, action)

    def download(self, url, destination, max_bytes, on_bytes, check_space):
        """Download to destination through destination.part, resuming if possible.

        A partial file is only extended when the server confirms, through
        If-Range, that it still has the same content.
        """
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        part = destination.with_name(destination.name + ".part")
        meta = destination.with_name(destination.name + ".part.json")

        def action():
            headers, have = {}, 0
            if part.exists() and meta.exists():
                saved = json.loads(meta.read_text())
                if saved["url"] == url and saved["validator"]:
                    have = part.stat().st_size
                    headers = {"Range": f"bytes={have}-", "If-Range": saved["validator"]}
            with self.open(url, headers) as response:
                resumed = bool(have) and response.status == 206 and response.headers.get(
                    "Content-Range", "").startswith(f"bytes {have}-")
                if response.status == 206 and not resumed:
                    part.unlink(missing_ok=True)
                    raise ConnectionError("server returned an unexpected range")
                if not resumed:
                    have = 0
                length = response.headers.get("Content-Length", "")
                total = have + int(length) if length.isdigit() else None
                if total and total > max_bytes:
                    raise FetchError(f"file is {total:,} bytes, above the {max_bytes:,} byte limit")
                check_space((total or have) - have)
                etag = response.headers.get("ETag", "")
                validator = etag if etag and not etag.startswith("W/") else response.headers.get("Last-Modified")
                meta.write_text(json.dumps({"url": url, "validator": validator}))
                checked = have
                with open(part, "ab" if resumed else "wb") as handle:
                    # read1 returns what has arrived, so a dropped connection keeps it.
                    while block := response.read1(BLOCK):
                        handle.write(block)
                        have += len(block)
                        if have > max_bytes:
                            raise FetchError(f"file exceeds the {max_bytes:,} byte limit")
                        if have - checked >= 64 * 1024 * 1024:
                            check_space(0)
                            checked = have
                        on_bytes(have, total)
                    handle.flush()
                    os.fsync(handle.fileno())
            if total is not None and have != total:
                raise ConnectionError(f"connection closed after {have:,} of {total:,} bytes")
            part.replace(destination)
            meta.unlink(missing_ok=True)

        self.retrying(url, action)


def discard_partial(destination):
    for suffix in (".part", ".part.json"):
        Path(str(destination) + suffix).unlink(missing_ok=True)
