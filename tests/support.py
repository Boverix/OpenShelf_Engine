import gzip
import json
import os
import tempfile
import uuid
import unittest
from pathlib import Path

from openshelf import database, engine
from openshelf.catalog import inspector, registry
from openshelf.config import load_config

TEST_DATABASE = os.environ.get("OPENSHELF_TEST_DATABASE_URL", "dbname=openshelf_test")


class EngineCase(unittest.TestCase):
    settings = "storage:\n  reserve_gb: 0\nimports:\n  batch_size: 10\n  error_check_min_records: 20\n"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)
        schema = "test_" + uuid.uuid4().hex[:20]  # each test gets its own tables
        self.database_settings = f"database:\n  url: {TEST_DATABASE}\n  schema: {schema}\n"
        (self.dir / "config.yaml").write_text(self.settings + self.database_settings)
        self.config = load_config(self.dir / "config.yaml")
        self.conn = database.initialize(self.config)
        self.addCleanup(self.conn.close)
        self.addCleanup(self.conn.execute, f'DROP SCHEMA "{schema}" CASCADE')
        registry.sync_sources(self.conn)

    def write(self, name, records):
        path = self.dir / name
        lines = "".join(r if isinstance(r, str) else json.dumps(r) + "\n" for r in records)
        opener = gzip.open if name.endswith(".gz") else open
        with opener(path, "wt", encoding="utf-8") as handle:
            handle.write(lines)
        return path

    def load(self, source, path, should_stop=None, **register):
        dataset = inspector.register_file(self.conn, self.config, source, path, **register)
        return engine.run_import(self.conn, self.config, engine.create_import(self.conn, dataset),
                                 should_stop=should_stop)

    def count(self, table, where="TRUE"):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]


def works(n, start=0):
    return [{"DOI": f"10.1234/w{i}", "title": [f"Synthetic study number {i}"], "type": "journal-article",
             "author": [{"given": "Ada", "family": f"Writer{i % 7}"}],
             "issued": {"date-parts": [[2000 + i % 20]]}} for i in range(start, start + n)]
