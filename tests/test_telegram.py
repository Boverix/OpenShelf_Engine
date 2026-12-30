import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from openshelf import telegram
from openshelf.errors import OpenShelfError

from .support import EngineCase, works

TOKEN = "123456:" + "A" * 35


class FakeTelegram(BaseHTTPRequestHandler):
    def do_POST(self):
        method = self.path.rsplit("/", 1)[1]
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((method, body))
        result = self.server.updates if method == "getUpdates" else {}
        data = json.dumps({"ok": True, "result": result}).encode()
        self.send_response(self.server.status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class TelegramTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeTelegram)
        self.server.calls, self.server.updates, self.server.status = [], [], 200
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.config.data["telegram"].update(
            api_url=f"http://127.0.0.1:{self.server.server_address[1]}", allowed_chats="42")
        self.bot = telegram.Bot(self.config, TOKEN)

    def say(self, text, chat=42):
        self.server.calls.clear()
        self.server.updates = [{"update_id": 7, "message": {"chat": {"id": chat}, "text": text}}]
        self.bot.poll(wait=0)
        return [body["text"] for method, body in self.server.calls if method == "sendMessage"]

    def test_search_paging_and_details(self):
        self.load("crossref", self.write("w.jsonl", works(12)))
        first = self.say("synthetic study")[0]
        self.assertIn("12 results", first)
        self.assertIn("https://doi.org/10.1234/", first)
        self.assertEqual(self.say("/more")[0].count("/show"), 5)
        self.assertEqual(self.say("/more")[0].count("/show"), 2)
        self.assertEqual(self.say("/more")[0], "No more results.")
        number = first.split("/show ")[1].split()[0]
        self.assertIn("Where to find it:", self.say(f"/show {number}")[0])
        self.assertIn("Documents: 12", self.say("/status")[0])
        self.assertIn("COMPLETED", self.say("/jobs")[0])
        self.assertIn("no such document", self.say("/show 999999")[0])
        self.assertIn("/more", self.say("/help")[0])
        self.assertEqual(self.bot.offset, 8)

    def test_strangers_get_no_answer(self):
        with self.assertLogs("openshelf.telegram", "WARNING") as logs:
            self.assertEqual(self.say("/status", chat=99), [])
        self.assertIn("chat 99", logs.output[0])

    def test_addresses_in_catalog_text_are_not_sent(self):
        self.load("custom", self.write("c.jsonl", [{
            "id": "1", "title": "Pirate copy at http://files.example/x", "author": "mirror.example.org",
            "abstract": "get it at www.shady.example or t.me/x", "url": "https://files.example/book.pdf"}]))
        found = self.say("pirate")[0]
        shown = self.say("/show " + found.split("/show ")[1].split()[0])[0]
        for text in (found, shown):
            for address in ("files.example", "mirror.example", "shady", "t.me", "http"):
                self.assertNotIn(address, text)

    def test_token_never_appears_in_errors(self):
        self.server.status = 401
        with self.assertRaises(OpenShelfError) as caught:
            self.bot.poll(wait=0)
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)

    def test_configuration_is_checked(self):
        self.config.data["telegram"]["api_url"] = "http://elsewhere.example"
        with self.assertRaises(OpenShelfError):
            telegram.Bot(self.config, TOKEN)
        with mock.patch.dict(os.environ, {"OPENSHELF_TELEGRAM_TOKEN": "nonsense"}):
            with self.assertRaises(OpenShelfError):
                telegram.load_token(self.config)


if __name__ == "__main__":
    unittest.main()
