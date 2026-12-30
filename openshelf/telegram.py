"""Telegram bot: search and status from a phone, for chats you allow.

Read only. It sends text about catalog records and the legitimate links of
"where to find it"; it never sends or fetches documents. What you type and what
the bot answers passes through Telegram's servers.
"""

import json
import logging
import os
import re
import signal
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import database, jobs, progress, service
from .errors import OpenShelfError
from .search import Query, document, search

log = logging.getLogger("openshelf.telegram")

PAGE = 5
MAX_MESSAGE = 4000
# Telegram turns anything that looks like an address into a link. Addresses
# inside catalog text are untrusted, so they are cut out; only where_to_find
# links are ever sent as addresses.
ADDRESS = re.compile(r"(?:[a-z][a-z0-9+.-]*://|www\.)\S+|\b(?:[\w-]+\.)+[a-z]{2,}(?:/\S*)?"
                     r"|\b(?:\d{1,3}\.){3}\d{1,3}\b(?::\d+)?(?:/\S*)?", re.IGNORECASE)
HELP = """OpenShelf
Send words to search the catalog.
/author NAME, /title WORDS, /isbn N, /doi N
/more - next results
/show ID - one document
/status, /jobs"""


def safe(value):
    text = "".join(c if c.isprintable() else " " for c in str(value))
    return ADDRESS.sub("[address removed]", text)


class Bot:
    def __init__(self, config, token):
        self.config, self.token = config, token
        base = config.get("telegram", "api_url").rstrip("/")
        parts = urlsplit(base)
        if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
            raise OpenShelfError("config telegram.api_url must use https")
        self.url = f"{base}/bot{token}/"
        try:
            self.allowed = {int(c) for c in config.get("telegram", "allowed_chats").split(",") if c.strip()}
        except ValueError:
            raise OpenShelfError("config telegram.allowed_chats: comma separated chat numbers") from None
        self.last = {}  # chat -> (Query, offset of the next page)
        self.offset = 0

    def call(self, method, socket_timeout=30, /, **parameters):
        request = urllib.request.Request(self.url + method, json.dumps(parameters).encode(),
                                         {"Content-Type": "application/json"})
        # Errors are reworded so that the URL, which holds the token, is never logged.
        try:
            with urllib.request.urlopen(request, timeout=socket_timeout) as response:
                data = json.loads(response.read(8 * 1024 * 1024))
        except urllib.error.HTTPError as exc:
            exc.close()
            raise OpenShelfError(f"Telegram {method} failed: HTTP {exc.code}") from None
        except (OSError, ValueError) as exc:
            raise OpenShelfError(f"Telegram {method} failed: {type(exc).__name__}") from None
        if not isinstance(data, dict) or not data.get("ok"):
            raise OpenShelfError(f"Telegram {method} was refused")
        return data["result"]

    def send(self, chat, text):
        self.call("sendMessage", chat_id=chat, text=text[:MAX_MESSAGE],
                  link_preview_options={"is_disabled": True})

    # --- answers -------------------------------------------------------

    def answer(self, conn, chat, text):
        """The reply to one message from an allowed chat."""
        command, _, argument = text.strip().partition(" ")
        command, argument = command.split("@")[0].lower(), argument.strip()
        if not command.startswith("/"):
            return self.results(conn, chat, Query(text=text), 0)
        if command in ("/author", "/title", "/isbn", "/doi", "/search"):
            if not argument:
                return f"Add what to look for, for example: {command} shelley"
            field = "text" if command == "/search" else command[1:]
            return self.results(conn, chat, Query(**{field: argument}), 0)
        if command == "/more":
            if chat not in self.last:
                return "Search for something first."
            return self.results(conn, chat, *self.last[chat])
        if command == "/show":
            if not (argument.isascii() and argument.isdigit() and len(argument) <= 12):
                return "Use /show followed by the number of a result."
            return self.show(conn, int(argument))
        if command == "/status":
            s = service.status(conn, self.config)
            return (f"Documents: {s['documents']:,}\nDatabase: {s['database_gb']} of {s['max_database_gb']} GB\n"
                    f"Free disk: {s['free_disk_gb']} GB\nUnfinished jobs: {len(s['active_jobs'])}"
                    + ("\nWARNING: below the disk reserve" if s["below_reserve"] else ""))
        if command == "/jobs":
            return "\n".join(safe(progress.line(j)) for j in jobs.list_jobs(conn, 8)) or "No jobs."
        return HELP

    def results(self, conn, chat, query, offset):
        found = search(conn, query, PAGE, offset)
        if not found["results"]:
            self.last.pop(chat, None)
            return "Nothing found." if not offset else "No more results."
        self.last[chat] = (query, offset + PAGE)
        blocks = []
        for r in found["results"]:
            details = " | ".join(safe(v) for v in (r["authors_text"], r["year"]) if v)
            lines = [safe(r["title"])[:300], details[:200], f"/show {r['id']}"]
            lines += [f"{link['access']}: {link['url']}" for link in r["links"][:1]]
            blocks.append("\n".join(x for x in lines if x))
        more = "\n\n/more for the next results" if offset + PAGE < found["total"] else ""
        return f"{found['total']:,} results\n\n" + "\n\n".join(blocks) + more

    def show(self, conn, document_id):
        d = document(conn, document_id)
        fields = (("Authors", "authors_text"), ("Year", "year"), ("Language", "language"),
                  ("Type", "doc_type"), ("Publisher", "publisher"), ("Journal", "journal"))
        lines = [safe(d["title"])[:500]]
        lines += [f"{label}: {safe(d[key])[:300]}" for label, key in fields if d[key]]
        links = [f"{link['access']}: {link['url']}" for link in d["links"]]
        lines += ["", "Where to find it:", *(links or ["No known legitimate source."])]
        if d["abstract"]:
            lines += ["", safe(d["abstract"])[:1200]]
        return "\n".join(lines)

    # --- loop ----------------------------------------------------------

    def handle(self, update):
        message = update.get("message") or {}
        chat, text = (message.get("chat") or {}).get("id"), message.get("text")
        if not isinstance(chat, int) or not isinstance(text, str):
            return
        if chat not in self.allowed:
            # No reply: strangers learn nothing. The number is logged for setup.
            log.warning("ignored a message from chat %s, which is not in telegram.allowed_chats", chat)
            return
        conn = None
        try:
            conn = database.connect(self.config)
            reply = self.answer(conn, chat, text[:500])
        except OpenShelfError as exc:
            reply = safe(exc)
        except Exception:
            log.exception("could not answer a message")
            reply = "Something went wrong; see the server log."
        finally:
            if conn is not None:
                conn.close()
        self.send(chat, reply)

    def poll(self, wait=50):
        """Fetch and answer one batch of updates."""
        updates = self.call("getUpdates", wait + 15, offset=self.offset, timeout=wait,
                            allowed_updates=["message"])
        for update in updates:
            self.offset = update["update_id"] + 1  # a failing message is not retried forever
            try:
                self.handle(update)
            except OpenShelfError as exc:
                log.warning("%s", exc)


def load_token(config):
    """$OPENSHELF_TELEGRAM_TOKEN, else the token file. BotFather issues the token."""
    token = os.environ.get("OPENSHELF_TELEGRAM_TOKEN")
    if token is None:
        path = config.path("telegram", "token_file")
        if not path.is_file():
            raise OpenShelfError(f"put your bot token in {path} (see TELEGRAM.md)")
        token = path.read_text().strip()
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", token):
        raise OpenShelfError("that does not look like a bot token")
    return token


def run(config, announce):
    bot = Bot(config, load_token(config))

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    announce(f"bot running for {len(bot.allowed)} allowed chat(s)")
    delay = 1
    try:
        while True:
            try:
                bot.poll()
                delay = 1
            except OpenShelfError as exc:
                log.warning("%s; retrying in %s s", exc, delay)
                time.sleep(delay)
                delay = min(delay * 2, 300)
    except KeyboardInterrupt:
        pass
